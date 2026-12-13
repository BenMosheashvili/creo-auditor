"""Creo Auditor - desktop GUI (CustomTkinter).

Fully offline: no network access, no AI. Audits a folder (or a single file) of Creo
.inf / .prt files against 15 CAD modeling rules and exports an Excel report. When Creo
Parametric is installed, .prt files are converted to .inf in the background with Creo's
batch mode so every rule can run.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk

from creo_auditor import APP_NAME, __version__
from creo_auditor.config import config_path, default_config, load_config, save_config
from creo_auditor.creo_batch import CreoInstall, find_creo
from creo_auditor.parser import file_kind
from creo_auditor.report import export_report, source_label
from creo_auditor.rules import RULES, FileResult, rule_setting
from creo_auditor.scanner import audit_files, collect_targets

SEVERITIES = ["High", "Medium", "Low"]
SEV_COLORS = {"High": "#d9534f", "Medium": "#e0a030", "Low": "#5b8fd6"}
CREO_FILETYPES = [("Creo files (.prt, .inf)", "*.prt *.prt.* *.inf *.inf.*"),
                  ("Creo parts (.prt)", "*.prt *.prt.*"),
                  ("Creo model info (.inf)", "*.inf *.inf.*"),
                  ("All files", "*.*")]


def _work_area(root) -> tuple[int, int, int, int]:
    """(left, top, width, height) of the desktop minus the taskbar, in real screen pixels.

    Tk's winfo_screenwidth() can report DPI-scaled sizes on high-DPI Windows displays,
    which would put a "centered" window off-center, so ask Windows directly."""
    try:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):  # SPI_GETWORKAREA
            return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:
        pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


APP_USER_MODEL_ID = "CreoAuditor.App"      # the desktop shortcut uses the same id
ICON_PATH = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "assets" / "icon.ico"


class AuditorApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("System")
        ctk.set_default_color_theme("blue")
        if ICON_PATH.is_file() and sys.platform == "win32":
            self.iconbitmap(default=str(ICON_PATH))
        self.title(f"{APP_NAME} {__version__}")
        self.minsize(980, 620)
        self._place_window(1280, 800)

        self.cfg, warn = load_config()
        self.results: list[FileResult] = []
        self.last_target = ""
        self.last_folder = ""
        self.q: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.cancel = threading.Event()
        self._converted = False
        self.creo: CreoInstall | None = None

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        self._build_top()
        self._build_progress()
        self._build_tabs()
        self._style_tree()
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.log(f"{APP_NAME} {__version__} ready. Config: {config_path()}"
                 + ("" if config_path().exists() else " (not saved yet - using defaults)"))
        if warn:
            self.log("WARNING: " + warn)
        self.detect_creo()

    # ================================================================ window
    def _place_window(self, width: int, height: int):
        """Center a normal-size window (used when restored), then open maximized."""
        try:
            scale = self._get_window_scaling()
        except Exception:
            scale = 1.0
        left, top, sw, sh = _work_area(self)
        w = min(width, int(sw / scale * 0.9))
        h = min(height, int(sh / scale * 0.88))
        # the title bar (~32 px) and frame (~7 px) are drawn outside the requested size
        x = left + max(0, (sw - int(w * scale)) // 2 - int(7 * scale))
        y = top + max(0, (sh - int(h * scale)) // 2 - int(16 * scale))
        self.geometry(f"{w}x{h}+{x}+{y}")
        # CustomTkinter re-shows the window once after creating it, so maximize afterwards
        self.after(150, self._maximize)

    def _maximize(self):
        # Always open maximized and in front, even if the launcher (shortcut set to "Minimized",
        # a script, a hidden console) asked Windows to start the window minimized.
        try:
            self.deiconify()
            self.state("zoomed")
            self.lift()
            self.attributes("-topmost", True)
            self.after(300, lambda: self.attributes("-topmost", False))
            self.focus_force()
        except Exception:
            pass

    # ================================================================ layout
    def _build_top(self):
        top = ctk.CTkFrame(self)
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        top.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(top, text="Folder / file:", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, padx=(12, 6), pady=10)
        self.target_var = ctk.StringVar()
        ctk.CTkEntry(top, textvariable=self.target_var).grid(row=0, column=1, sticky="ew", pady=10)
        ctk.CTkButton(top, text="Browse Folder…", width=120, command=self.browse_folder).grid(row=0, column=2, padx=(6, 3))
        ctk.CTkButton(top, text="Browse File…", width=110, command=self.browse_file).grid(row=0, column=3, padx=(3, 6))
        self.run_btn = ctk.CTkButton(top, text="▶  Run Audit", width=130, command=self.run_or_stop)
        self.run_btn.grid(row=0, column=4, padx=6)
        self.export_btn = ctk.CTkButton(top, text="Export Excel", width=130, state="disabled",
                                        fg_color="#2e7d4f", hover_color="#256a42", command=self.export)
        self.export_btn.grid(row=0, column=5, padx=(6, 12))

        opts = ctk.CTkFrame(top, fg_color="transparent")
        opts.grid(row=1, column=0, columnspan=6, sticky="w", padx=12, pady=(0, 4))
        self.recursive_var = ctk.BooleanVar(value=True)
        self.latest_var = ctk.BooleanVar(value=True)
        self.prefer_inf_var = ctk.BooleanVar(value=True)
        self.open_after_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(opts, text="Include subfolders", variable=self.recursive_var).pack(side="left", padx=(0, 16))
        ctk.CTkCheckBox(opts, text="Latest Creo version only (.N)", variable=self.latest_var).pack(side="left", padx=(0, 16))
        ctk.CTkCheckBox(opts, text="One file per model (.inf or .prt)", variable=self.prefer_inf_var).pack(side="left", padx=(0, 16))
        ctk.CTkCheckBox(opts, text="Open report after export", variable=self.open_after_var).pack(side="left", padx=(0, 16))
        ctk.CTkLabel(opts, text="Theme:").pack(side="left", padx=(16, 4))
        ctk.CTkOptionMenu(opts, values=["System", "Light", "Dark"], width=100,
                          command=self.set_theme).pack(side="left")

        creo_row = ctk.CTkFrame(top, fg_color="transparent")
        creo_row.grid(row=2, column=0, columnspan=6, sticky="w", padx=12, pady=(0, 10))
        self.use_creo_var = ctk.BooleanVar(value=bool(self.cfg.get("creo", {}).get("enabled", True)))
        self.use_creo_cb = ctk.CTkCheckBox(creo_row, text="Convert .prt files with Creo (background, no window)",
                                           variable=self.use_creo_var)
        self.use_creo_cb.pack(side="left", padx=(0, 12))
        self.creo_status_var = ctk.StringVar(value="Looking for Creo…")
        self.creo_status_lbl = ctk.CTkLabel(creo_row, textvariable=self.creo_status_var,
                                            text_color=("gray35", "gray70"))
        self.creo_status_lbl.pack(side="left")

    def _build_progress(self):
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", padx=12)
        bar.grid_columnconfigure(0, weight=1)
        self.progress = ctk.CTkProgressBar(bar)
        self.progress.set(0)
        self.progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.status_var = ctk.StringVar(value="Choose a folder or a single file, then press Run Audit.")
        ctk.CTkLabel(bar, textvariable=self.status_var, anchor="e", width=460).grid(row=0, column=1, sticky="e")

    def _build_tabs(self):
        self.tabs = ctk.CTkTabview(self)
        self.tabs.grid(row=2, column=0, sticky="nsew", padx=12, pady=(6, 12))
        self._build_results_tab(self.tabs.add("Results"))
        self._build_rules_tab(self.tabs.add("Rules & Settings"))
        self._build_log_tab(self.tabs.add("Log"))

    # ---------------------------------------------------------------- results
    def _build_results_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=2)
        tab.grid_rowconfigure(3, weight=3)

        self.summary_var = ctk.StringVar(value="No audit run yet.")
        ctk.CTkLabel(tab, textvariable=self.summary_var, anchor="w",
                     font=ctk.CTkFont(size=14, weight="bold")).grid(row=0, column=0, sticky="ew", padx=4, pady=(0, 6))

        cols = ("file", "source", "features", "high", "medium", "low", "score", "result")
        heads = ("File", "Read as", "Features", "High", "Medium", "Low", "Score", "Result")
        widths = (380, 130, 80, 60, 70, 60, 70, 80)
        self.files_tree = self._make_tree(tab, cols, heads, widths, row=1)
        self.files_tree.bind("<<TreeviewSelect>>", self.on_file_select)

        ctk.CTkLabel(tab, text="Findings for the selected file (double-click a row for details and how to fix)",
                     anchor="w").grid(row=2, column=0, sticky="ew", padx=4, pady=(8, 2))
        cols = ("rule", "severity", "feat", "name", "type", "message")
        heads = ("Rule", "Severity", "Feat #", "Feature name", "Feature type", "Finding")
        widths = (60, 80, 60, 180, 160, 640)
        self.find_tree = self._make_tree(tab, cols, heads, widths, row=3)
        self.find_tree.bind("<Double-1>", self.on_finding_details)

    def _make_tree(self, parent, cols, heads, widths, row):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.grid(row=row, column=0, sticky="nsew")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)
        tree = ttk.Treeview(frame, columns=cols, show="headings", style="Audit.Treeview")
        for c, h, w in zip(cols, heads, widths):
            tree.heading(c, text=h, command=lambda c=c, t=tree: self.sort_tree(t, c, False))
            tree.column(c, width=w, minwidth=40, stretch=(c in ("file", "message")),
                        anchor="w" if c in ("file", "source", "name", "type", "message") else "center")
        sb = ctk.CTkScrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        for sev, color in SEV_COLORS.items():
            tree.tag_configure(sev, foreground=color)
        tree.tag_configure("PASS", foreground="#2e9d5a")
        tree.tag_configure("FAIL", foreground="#d9534f")
        tree.tag_configure("ERROR", foreground="#9b59b6")
        tree.tag_configure("LIMITED", foreground="#d98c1f")
        return tree

    def _style_tree(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        dark = ctk.get_appearance_mode() == "Dark"
        bg, fg, head_bg, sel = (("#2b2b2b", "#e6e6e6", "#3a3a3a", "#1f538d") if dark
                                else ("#ffffff", "#1a1a1a", "#e4e8ee", "#cfe0f5"))
        style.configure("Audit.Treeview", background=bg, fieldbackground=bg, foreground=fg,
                        rowheight=26, borderwidth=0, font=("Segoe UI", 10))
        style.configure("Audit.Treeview.Heading", background=head_bg, foreground=fg,
                        font=("Segoe UI", 10, "bold"), relief="flat")
        style.map("Audit.Treeview", background=[("selected", sel)],
                  foreground=[("selected", "#ffffff" if dark else "#000000")])

    def set_theme(self, mode):
        ctk.set_appearance_mode(mode)
        self.after(50, self._style_tree)

    # ------------------------------------------------------------------ rules
    def _build_rules_tab(self, tab):
        tab.grid_columnconfigure(0, weight=3)
        tab.grid_columnconfigure(1, weight=2)
        tab.grid_rowconfigure(0, weight=1)

        rules_frame = ctk.CTkScrollableFrame(tab, label_text="Rules (enable / severity)")
        rules_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        rules_frame.grid_columnconfigure(1, weight=1)
        self.rule_vars: dict[str, tuple[ctk.BooleanVar, ctk.StringVar]] = {}
        for i, rule in enumerate(RULES):
            enabled, sev = rule_setting(self.cfg, rule)
            ev, sv = ctk.BooleanVar(value=enabled), ctk.StringVar(value=sev)
            self.rule_vars[rule.id] = (ev, sv)
            ctk.CTkCheckBox(rules_frame, text=f"{rule.id}", variable=ev, width=70
                            ).grid(row=i * 2, column=0, sticky="w", padx=4, pady=(8, 0))
            ctk.CTkLabel(rules_frame, text=rule.title, anchor="w", font=ctk.CTkFont(weight="bold")
                         ).grid(row=i * 2, column=1, sticky="w", pady=(8, 0))
            ctk.CTkOptionMenu(rules_frame, values=SEVERITIES, variable=sv, width=100
                              ).grid(row=i * 2, column=2, padx=4, pady=(8, 0))
            ctk.CTkLabel(rules_frame, text=rule.description, anchor="w", justify="left", wraplength=560,
                         text_color=("gray35", "gray70")
                         ).grid(row=i * 2 + 1, column=1, columnspan=2, sticky="w")

        side = ctk.CTkScrollableFrame(tab, label_text="Thresholds, lists & Creo")
        side.grid(row=0, column=1, sticky="nsew")
        side.grid_columnconfigure(0, weight=1)
        th = self.cfg["thresholds"]
        self.entries: dict[str, ctk.StringVar] = {}

        def field(row, key, label, value):
            ctk.CTkLabel(side, text=label, anchor="w").grid(row=row, column=0, sticky="w", padx=6, pady=(6, 0))
            var = ctk.StringVar(value=str(value))
            ctk.CTkEntry(side, textvariable=var, width=110).grid(row=row, column=1, sticky="e", padx=6, pady=(6, 0))
            self.entries[key] = var

        field(0, "max_dims_per_feature", "Max dimensions per feature (R05)", th["max_dims_per_feature"])
        field(1, "max_parents_per_feature", "Max parents per feature (R14)", th["max_parents_per_feature"])
        field(2, "required_units", "Required unit system (R10)", th["required_units"])
        field(3, "pass_score", "Pass score (0-100)", self.cfg["pass_score"])
        self.fail_high_var = ctk.BooleanVar(value=self.cfg.get("fail_on_high", True))
        ctk.CTkCheckBox(side, text="Any High finding = FAIL", variable=self.fail_high_var
                        ).grid(row=4, column=0, columnspan=2, sticky="w", padx=6, pady=(10, 0))
        self.blind_prot_var = ctk.BooleanVar(value=self.cfg.get("blind_check_protrusions", False))
        ctk.CTkCheckBox(side, text="R03: also flag Blind protrusions", variable=self.blind_prot_var
                        ).grid(row=5, column=0, columnspan=2, sticky="w", padx=6, pady=(6, 0))

        self.text_lists = {}
        for row, key, label in ((6, "learned_features", "Learned feature types (R06) - one per line"),
                                (8, "blind_check_categories", "Blind-depth checked types (R03)"),
                                (10, "allowed_datum_names", "Allowed datum names (R07)"),
                                (12, "default_material_names", "Material names treated as 'none' (R11)")):
            ctk.CTkLabel(side, text=label, anchor="w").grid(row=row, column=0, columnspan=2, sticky="w", padx=6, pady=(12, 0))
            tb = ctk.CTkTextbox(side, height=110 if key == "learned_features" else 70)
            tb.grid(row=row + 1, column=0, columnspan=2, sticky="ew", padx=6)
            tb.insert("1.0", "\n".join(x for x in self.cfg.get(key, []) if x))
            self.text_lists[key] = tb

        ctk.CTkLabel(side, text="Creo parametric.exe (empty = detect automatically)", anchor="w"
                     ).grid(row=14, column=0, columnspan=2, sticky="w", padx=6, pady=(14, 0))
        self.creo_path_var = ctk.StringVar(value=self.cfg.get("creo", {}).get("exe_path", ""))
        ctk.CTkEntry(side, textvariable=self.creo_path_var).grid(row=15, column=0, columnspan=2, sticky="ew", padx=6)
        cb = ctk.CTkFrame(side, fg_color="transparent")
        cb.grid(row=16, column=0, columnspan=2, sticky="w", padx=6, pady=(4, 0))
        ctk.CTkButton(cb, text="Browse…", width=90, command=self.browse_creo).pack(side="left", padx=(0, 6))
        ctk.CTkButton(cb, text="Detect again", width=110, command=self.detect_creo).pack(side="left")

        btns = ctk.CTkFrame(side, fg_color="transparent")
        btns.grid(row=20, column=0, columnspan=2, sticky="ew", pady=14)
        ctk.CTkButton(btns, text="Save settings", command=self.save_settings, width=130).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Reset to defaults", command=self.reset_settings, width=130,
                      fg_color="gray45", hover_color="gray35").pack(side="left", padx=6)

    def _build_log_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)
        self.log_box = ctk.CTkTextbox(tab, font=ctk.CTkFont(family="Consolas", size=12))
        self.log_box.grid(row=0, column=0, sticky="nsew")
        self.log_box.configure(state="disabled")

    # ================================================================== Creo
    def detect_creo(self):
        path = self.creo_path_var.get().strip() if hasattr(self, "creo_path_var") else ""
        self.creo = find_creo(path)
        if self.creo:
            self.creo_status_var.set(f"✔ {self.creo.label} found - .prt files get the full 15-rule audit")
            self.use_creo_cb.configure(state="normal")
            self.log(f"Creo found: {self.creo.exe}")
        else:
            msg = ("✖ Creo not found at that path" if path else "Creo not installed")
            self.creo_status_var.set(f"{msg} - .prt files get the limited 4-rule scan "
                                     "(or use an .inf from Tools > Model Information)")
            self.use_creo_cb.configure(state="disabled")
            self.log(f"Creo not found{' at ' + path if path else ''}; .prt files will use the limited scan.")

    def browse_creo(self):
        p = filedialog.askopenfilename(title="Select Creo parametric.exe",
                                       filetypes=[("parametric.exe", "parametric.exe"), ("Programs", "*.exe")])
        if p:
            self.creo_path_var.set(p)
            self.detect_creo()

    # ============================================================== settings
    def collect_settings(self) -> dict | None:
        cfg = dict(self.cfg)
        try:
            th = dict(cfg["thresholds"])
            th["max_dims_per_feature"] = int(self.entries["max_dims_per_feature"].get())
            th["max_parents_per_feature"] = int(self.entries["max_parents_per_feature"].get())
            th["required_units"] = self.entries["required_units"].get().strip()
            if th["max_dims_per_feature"] < 0 or th["max_parents_per_feature"] < 0:
                raise ValueError("limits cannot be negative")
            cfg["thresholds"] = th
            ps = int(self.entries["pass_score"].get())
            if not 0 <= ps <= 100:
                raise ValueError("Pass score must be 0-100")
            cfg["pass_score"] = ps
        except ValueError as e:
            messagebox.showerror(APP_NAME, f"Invalid setting: {e}")
            return None
        cfg["fail_on_high"] = self.fail_high_var.get()
        cfg["blind_check_protrusions"] = self.blind_prot_var.get()
        for key, tb in self.text_lists.items():
            items = [x.strip() for x in tb.get("1.0", "end").replace(",", "\n").splitlines()]
            if key == "default_material_names":
                cfg[key] = [x for x in items if x] + [""]
            else:
                cfg[key] = [x.upper() for x in items if x]
        cfg["rules"] = {rid: {"enabled": ev.get(), "severity": sv.get()}
                        for rid, (ev, sv) in self.rule_vars.items()}
        creo_cfg = dict(cfg.get("creo", {}))
        creo_cfg["enabled"] = self.use_creo_var.get()
        creo_cfg["exe_path"] = self.creo_path_var.get().strip()
        cfg["creo"] = creo_cfg
        return cfg

    def save_settings(self):
        cfg = self.collect_settings()
        if cfg is None:
            return
        self.cfg = cfg
        try:
            p = save_config(cfg)
            self.log(f"Settings saved to {p}")
            messagebox.showinfo(APP_NAME, f"Settings saved to:\n{p}")
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Could not save settings:\n{e}")

    def reset_settings(self):
        if not messagebox.askyesno(APP_NAME, "Reset all rules and thresholds to defaults?"):
            return
        self.cfg = default_config()
        d = self.cfg
        for rule in RULES:
            ev, sv = self.rule_vars[rule.id]
            ev.set(True)
            sv.set(rule.severity)
        for k in ("max_dims_per_feature", "max_parents_per_feature", "required_units"):
            self.entries[k].set(str(d["thresholds"][k]))
        self.entries["pass_score"].set(str(d["pass_score"]))
        self.fail_high_var.set(d["fail_on_high"])
        self.blind_prot_var.set(d["blind_check_protrusions"])
        for key, tb in self.text_lists.items():
            tb.delete("1.0", "end")
            tb.insert("1.0", "\n".join(x for x in d[key] if x))
        self.use_creo_var.set(d["creo"]["enabled"])
        self.creo_path_var.set(d["creo"]["exe_path"])
        self.detect_creo()
        self.log("Settings reset to defaults (not saved).")

    # ================================================================ actions
    def _initial_dir(self) -> str:
        t = self.target_var.get().strip().strip('"')
        if t:
            p = Path(t)
            if p.is_dir():
                return str(p)
            if p.parent.is_dir():
                return str(p.parent)
        return os.getcwd()

    def browse_folder(self):
        d = filedialog.askdirectory(title="Select folder with Creo files", initialdir=self._initial_dir())
        if d:
            self.target_var.set(os.path.normpath(d))

    def browse_file(self):
        f = filedialog.askopenfilename(title="Select a Creo file to audit", initialdir=self._initial_dir(),
                                       filetypes=CREO_FILETYPES)
        if f:
            self.target_var.set(os.path.normpath(f))

    def run_or_stop(self):
        if self.worker is not None and self.worker.is_alive():
            self.cancel.set()
            self.run_btn.configure(state="disabled", text="Stopping…")
            self.status_var.set("Stopping - closing Creo…")
            return
        self.run_audit()

    def run_audit(self):
        target = self.target_var.get().strip().strip('"')
        p = Path(target) if target else None
        if p is None or not p.exists():
            messagebox.showwarning(APP_NAME, "Please choose an existing folder or file.")
            return
        if p.is_file() and not file_kind(p):
            messagebox.showwarning(APP_NAME, "Please choose a Creo .prt or .inf file\n"
                                             "(versioned names like part.prt.3 are fine).")
            return
        cfg = self.collect_settings()
        if cfg is None:
            return
        self.cfg = cfg
        creo = self.creo if (self.use_creo_var.get() and self.creo) else None
        self.cancel.clear()
        self._converted = False
        self.run_btn.configure(text="■  Stop", fg_color="#b03a2e", hover_color="#8e2f25")
        self.export_btn.configure(state="disabled")
        self.progress.set(0)
        self.status_var.set("Scanning…")
        self.last_target = str(p)
        self.last_folder = str(p if p.is_dir() else p.parent)
        self.worker = threading.Thread(target=self._worker, daemon=True, args=(
            p, cfg, creo, self.recursive_var.get(), self.latest_var.get(), self.prefer_inf_var.get()))
        self.worker.start()
        self.after(100, self._poll)

    def _worker(self, target, cfg, creo, recursive, latest, prefer_inf):
        try:
            files = collect_targets(target, recursive=recursive, latest_only=latest,
                                    prefer_inf=prefer_inf, prt_convertible=creo is not None)
            n_prt = sum(1 for f in files if file_kind(f) == "prt")
            self.q.put(("log", f"Found {len(files)} Creo file(s) ({n_prt} .prt) in {target}"))
            results = audit_files(files, cfg, creo=creo, cancel=self.cancel,
                                  progress=lambda st, i, n, m: self.q.put(("progress", st, i, n, m)),
                                  log=lambda m: self.q.put(("log", m)))
            self.q.put(("done", results))
        except Exception:
            self.q.put(("error", traceback.format_exc()))

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self.log(msg[1])
                elif kind == "progress":
                    _, stage, i, n, m = msg
                    if stage == "convert":          # Creo conversion fills the first 70 %
                        self._converted = True
                        self.progress.set(0.7 * i / max(n, 1))
                        self.status_var.set(f"Creo: {m}")
                    else:
                        start, span = (0.7, 0.3) if self._converted else (0.0, 1.0)
                        self.progress.set(start + span * i / max(n, 1))
                        self.status_var.set(f"Auditing {i}/{n}: {m}")
                elif kind == "done":
                    self._on_done(msg[1])
                    return
                elif kind == "error":
                    self.log(msg[1])
                    self._reset_run_button()
                    self.status_var.set("Audit failed - see the Log tab.")
                    messagebox.showerror(APP_NAME, "Audit failed - see the Log tab.")
                    return
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _reset_run_button(self):
        self.run_btn.configure(state="normal", text="▶  Run Audit",
                               fg_color=ctk.ThemeManager.theme["CTkButton"]["fg_color"],
                               hover_color=ctk.ThemeManager.theme["CTkButton"]["hover_color"])

    def _on_done(self, results: list[FileResult]):
        cancelled = self.cancel.is_set()
        self.results = results
        self._reset_run_button()
        self.export_btn.configure(state="normal" if results else "disabled")
        self.progress.set(1 if results and not cancelled else 0)
        self.files_tree.delete(*self.files_tree.get_children())
        self.find_tree.delete(*self.find_tree.get_children())
        for idx, r in enumerate(results):
            result = r.result
            self.files_tree.insert("", "end", iid=str(idx), tags=(result,), values=(
                self._display_path(r.model.path), source_label(r.model), len(r.model.features),
                r.count("High"), r.count("Medium"), r.count("Low"), r.score, result))
            for w in r.model.parse_warnings:
                self.log(f"  {r.model.path.name}: {w}")
            if r.error:
                self.log(f"  ERROR {r.model.path.name}: {r.error}")
        n = len(results)
        passed = sum(1 for r in results if r.result == "PASS")
        limited = sum(1 for r in results if r.result == "LIMITED")
        total_f = sum(len(r.findings) for r in results)
        if n:
            self.summary_var.set(f"{n} file(s) audited  •  {passed} passed  •  {n - passed - limited} failed  •  "
                                 + (f"{limited} limited (not fully checked)  •  " if limited else "")
                                 + f"{total_f} finding(s)" + ("  •  stopped early" if cancelled else ""))
        else:
            self.summary_var.set("Stopped." if cancelled else "No .inf / .prt files found there.")
        self.status_var.set("Stopped." if cancelled else ("Audit complete." if n else "No Creo files found."))
        self.log(f"Audit {'stopped' if cancelled else 'complete'}: {n} files, {passed} passed, {total_f} findings.")
        if results:
            self.files_tree.selection_set("0")
            self.files_tree.focus("0")
        self.tabs.set("Results")

    def _display_path(self, p: Path) -> str:
        try:
            rel = p.relative_to(self.last_folder)
            return str(rel)
        except ValueError:
            return p.name

    def on_file_select(self, _event=None):
        sel = self.files_tree.selection()
        self.find_tree.delete(*self.find_tree.get_children())
        if not sel:
            return
        r = self.results[int(sel[0])]
        order = {s: i for i, s in enumerate(SEVERITIES)}
        for j, f in enumerate(sorted(r.findings, key=lambda f: (order.get(f.severity, 9), f.rule_id,
                                                                f.feature_no or 0))):
            self.find_tree.insert("", "end", iid=f"{sel[0]}:{j}", tags=(f.severity,), values=(
                f.rule_id, f.severity, f.feature_no if f.feature_no is not None else "-",
                f.feature_name, f.feature_type, f.message))
        if r.error:
            self.find_tree.insert("", "end", tags=("ERROR",), values=("-", "ERROR", "-", "-", "-", r.error))
        elif not r.findings:
            self.find_tree.insert("", "end", tags=("PASS",), values=("-", "-", "-", "-", "-",
                                                                      "No findings - all enabled rules pass."))

    def on_finding_details(self, _event=None):
        sel = self.find_tree.selection()
        if not sel:
            return
        vals = self.find_tree.item(sel[0], "values")
        rule = next((x for x in RULES if x.id == vals[0]), None)
        if rule is None:
            messagebox.showinfo(APP_NAME, str(vals[5]))
            return
        text = (f"{vals[0]} - {rule.title}\nSeverity: {vals[1]}\n"
                f"Feature: #{vals[2]} {vals[3]} ({vals[4]})\n\n{vals[5]}\n\n"
                f"How to fix:\n{rule.recommendation}")
        messagebox.showinfo(APP_NAME, text)

    def sort_tree(self, tree, col, reverse):
        data = [(tree.set(k, col), k) for k in tree.get_children("")]

        def key(v):
            try:
                return (0, float(v[0]))
            except ValueError:
                return (1, v[0].lower())
        data.sort(key=key, reverse=reverse)
        for i, (_, k) in enumerate(data):
            tree.move(k, "", i)
        tree.heading(col, command=lambda: self.sort_tree(tree, col, not reverse))

    def export(self):
        if not self.results:
            return
        name = f"Creo_Audit_{datetime.now():%Y%m%d_%H%M}.xlsx"
        path = filedialog.asksaveasfilename(title="Save Excel report", defaultextension=".xlsx",
                                            initialdir=self.last_folder, initialfile=name,
                                            filetypes=[("Excel workbook", "*.xlsx")])
        if not path:
            return
        try:
            out = export_report(self.results, Path(path), self.cfg, source_folder=self.last_target)
        except PermissionError:
            messagebox.showerror(APP_NAME, "Cannot write the file - is it open in Excel?\n"
                                           "Close it and export again.")
            return
        except Exception as e:
            self.log(traceback.format_exc())
            messagebox.showerror(APP_NAME, f"Export failed: {e}")
            return
        self.log(f"Report saved: {out}")
        self.status_var.set(f"Report saved: {out.name}")
        if self.open_after_var.get():
            try:
                os.startfile(out)  # noqa: S606 - Windows only, opens in Excel
            except OSError:
                messagebox.showinfo(APP_NAME, f"Report saved:\n{out}")
        else:
            messagebox.showinfo(APP_NAME, f"Report saved:\n{out}")

    def on_close(self):
        if self.worker is not None and self.worker.is_alive():
            if not messagebox.askyesno(APP_NAME, "An audit is still running. Stop it and exit?"):
                return
            self.cancel.set()
            self.status_var.set("Stopping - closing Creo…")
            self._wait_then_close(0)
            return
        self.destroy()

    def _wait_then_close(self, waited_ms: int):
        # give the worker time to stop Creo and delete its temp files (max ~20 s)
        if self.worker is not None and self.worker.is_alive() and waited_ms < 20000:
            self.after(200, lambda: self._wait_then_close(waited_ms + 200))
            return
        self.destroy()

    def log(self, text: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{datetime.now():%H:%M:%S}] {text}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")


def main():
    if sys.platform == "win32":
        import ctypes      # own taskbar entry and icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    app = AuditorApp()
    app.mainloop()


if __name__ == "__main__":
    main()
