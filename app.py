"""Creo Auditor - desktop GUI (CustomTkinter).

Fully offline: no network access, no AI. Audits a folder of Creo .inf / .prt files
against 15 CAD modeling rules and exports an Excel report.
"""

from __future__ import annotations

import os
import queue
import threading
import traceback
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk

from creo_auditor import APP_NAME, __version__
from creo_auditor.config import config_path, default_config, load_config, save_config
from creo_auditor.report import export_report
from creo_auditor.rules import RULES, FileResult, rule_setting
from creo_auditor.scanner import audit_files, find_creo_files

SEVERITIES = ["High", "Medium", "Low"]
SEV_COLORS = {"High": "#d9534f", "Medium": "#e0a030", "Low": "#5b8fd6"}


class AuditorApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("System")
        ctk.set_default_color_theme("blue")
        self.title(f"{APP_NAME} {__version__}")
        self.geometry("1280x800")
        self.minsize(980, 620)

        self.cfg, warn = load_config()
        self.results: list[FileResult] = []
        self.last_folder = ""
        self.q: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        self._build_top()
        self._build_progress()
        self._build_tabs()
        self._style_tree()
        self.log(f"{APP_NAME} {__version__} ready. Config: {config_path()}"
                 + ("" if config_path().exists() else " (not saved yet - using defaults)"))
        if warn:
            self.log("WARNING: " + warn)

    # ================================================================ layout
    def _build_top(self):
        top = ctk.CTkFrame(self)
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        top.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(top, text="Folder:", font=ctk.CTkFont(weight="bold")).grid(row=0, column=0, padx=(12, 6), pady=10)
        self.folder_var = ctk.StringVar()
        ctk.CTkEntry(top, textvariable=self.folder_var,
                     placeholder_text="Folder containing Creo .inf / .prt files").grid(row=0, column=1, sticky="ew", pady=10)
        ctk.CTkButton(top, text="Browse…", width=90, command=self.browse).grid(row=0, column=2, padx=6)
        self.run_btn = ctk.CTkButton(top, text="▶  Run Audit", width=130, command=self.run_audit)
        self.run_btn.grid(row=0, column=3, padx=6)
        self.export_btn = ctk.CTkButton(top, text="Export Excel", width=130, state="disabled",
                                        fg_color="#2e7d4f", hover_color="#256a42", command=self.export)
        self.export_btn.grid(row=0, column=4, padx=(6, 12))

        opts = ctk.CTkFrame(top, fg_color="transparent")
        opts.grid(row=1, column=0, columnspan=5, sticky="w", padx=12, pady=(0, 10))
        self.recursive_var = ctk.BooleanVar(value=True)
        self.latest_var = ctk.BooleanVar(value=True)
        self.prefer_inf_var = ctk.BooleanVar(value=True)
        self.open_after_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(opts, text="Include subfolders", variable=self.recursive_var).pack(side="left", padx=(0, 16))
        ctk.CTkCheckBox(opts, text="Latest Creo version only (.N)", variable=self.latest_var).pack(side="left", padx=(0, 16))
        ctk.CTkCheckBox(opts, text="Prefer .inf when .prt has same name", variable=self.prefer_inf_var).pack(side="left", padx=(0, 16))
        ctk.CTkCheckBox(opts, text="Open report after export", variable=self.open_after_var).pack(side="left", padx=(0, 16))
        ctk.CTkLabel(opts, text="Theme:").pack(side="left", padx=(16, 4))
        ctk.CTkOptionMenu(opts, values=["System", "Light", "Dark"], width=100,
                          command=self.set_theme).pack(side="left")

    def _build_progress(self):
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", padx=12)
        bar.grid_columnconfigure(0, weight=1)
        self.progress = ctk.CTkProgressBar(bar)
        self.progress.set(0)
        self.progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.status_var = ctk.StringVar(value="Select a folder and press Run Audit.")
        ctk.CTkLabel(bar, textvariable=self.status_var, anchor="e", width=420).grid(row=0, column=1, sticky="e")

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
        heads = ("File", "Source", "Features", "High", "Medium", "Low", "Score", "Result")
        widths = (360, 70, 80, 60, 70, 60, 70, 80)
        self.files_tree = self._make_tree(tab, cols, heads, widths, row=1)
        self.files_tree.bind("<<TreeviewSelect>>", self.on_file_select)

        ctk.CTkLabel(tab, text="Findings for selected file (double-click a row for details)", anchor="w"
                     ).grid(row=2, column=0, sticky="ew", padx=4, pady=(8, 2))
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
                        anchor="w" if c in ("file", "name", "type", "message") else "center")
        sb = ctk.CTkScrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        for sev, color in SEV_COLORS.items():
            tree.tag_configure(sev, foreground=color)
        tree.tag_configure("PASS", foreground="#2e9d5a")
        tree.tag_configure("FAIL", foreground="#d9534f")
        tree.tag_configure("ERROR", foreground="#9b59b6")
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

        side = ctk.CTkScrollableFrame(tab, label_text="Thresholds & lists")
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
            tb.insert("1.0", "\n".join(self.cfg.get(key, [])))
            self.text_lists[key] = tb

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

    # ============================================================== settings
    def collect_settings(self) -> dict | None:
        cfg = dict(self.cfg)
        try:
            th = dict(cfg["thresholds"])
            th["max_dims_per_feature"] = int(self.entries["max_dims_per_feature"].get())
            th["max_parents_per_feature"] = int(self.entries["max_parents_per_feature"].get())
            th["required_units"] = self.entries["required_units"].get().strip()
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
        self.log("Settings reset to defaults (not saved).")

    # ================================================================ actions
    def browse(self):
        d = filedialog.askdirectory(title="Select folder with Creo files",
                                    initialdir=self.folder_var.get() or os.getcwd())
        if d:
            self.folder_var.set(d)

    def run_audit(self):
        folder = self.folder_var.get().strip().strip('"')
        if not folder or not Path(folder).is_dir():
            messagebox.showwarning(APP_NAME, "Please select an existing folder.")
            return
        cfg = self.collect_settings()
        if cfg is None:
            return
        self.cfg = cfg
        self.run_btn.configure(state="disabled")
        self.export_btn.configure(state="disabled")
        self.progress.set(0)
        self.status_var.set("Scanning folder…")
        self.last_folder = folder
        self.worker = threading.Thread(target=self._worker, args=(Path(folder), cfg,
                                       self.recursive_var.get(), self.latest_var.get(),
                                       self.prefer_inf_var.get()), daemon=True)
        self.worker.start()
        self.after(100, self._poll)

    def _worker(self, folder, cfg, recursive, latest, prefer_inf):
        try:
            files = find_creo_files(folder, recursive=recursive, latest_only=latest, prefer_inf=prefer_inf)
            self.q.put(("log", f"Found {len(files)} Creo file(s) in {folder}"))
            results = audit_files(files, cfg, progress=lambda i, n, p: self.q.put(("progress", i, n, p)))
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
                    _, i, n, p = msg
                    self.progress.set(i / max(n, 1))
                    self.status_var.set(f"Auditing {i}/{n}: {p.name}")
                elif kind == "done":
                    self._on_done(msg[1])
                    return
                elif kind == "error":
                    self.log(msg[1])
                    messagebox.showerror(APP_NAME, "Audit failed - see Log tab.")
                    self.run_btn.configure(state="normal")
                    self.status_var.set("Audit failed.")
                    return
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _on_done(self, results: list[FileResult]):
        self.results = results
        self.run_btn.configure(state="normal")
        self.export_btn.configure(state="normal" if results else "disabled")
        self.progress.set(1 if results else 0)
        self.files_tree.delete(*self.files_tree.get_children())
        self.find_tree.delete(*self.find_tree.get_children())
        for idx, r in enumerate(results):
            result = "ERROR" if r.error else ("PASS" if r.passed else "FAIL")
            self.files_tree.insert("", "end", iid=str(idx), tags=(result,), values=(
                str(r.model.path.relative_to(self.last_folder)) if self._is_under(r.model.path) else r.model.path.name,
                r.model.source_kind.upper(), len(r.model.features),
                r.count("High"), r.count("Medium"), r.count("Low"), r.score, result))
            for w in r.model.parse_warnings:
                self.log(f"  {r.model.path.name}: {w}")
            if r.error:
                self.log(f"  ERROR {r.model.path.name}: {r.error}")
        n = len(results)
        passed = sum(1 for r in results if r.passed and not r.error)
        total_f = sum(len(r.findings) for r in results)
        self.summary_var.set(f"{n} file(s) audited  •  {passed} passed  •  {n - passed} failed  •  "
                             f"{total_f} finding(s)" if n else "No .inf / .prt files found in that folder.")
        self.status_var.set("Audit complete." if n else "No Creo files found.")
        self.log(f"Audit complete: {n} files, {passed} passed, {total_f} findings.")
        if results:
            self.files_tree.selection_set("0")
            self.files_tree.focus("0")
        self.tabs.set("Results")

    def _is_under(self, p: Path) -> bool:
        try:
            p.relative_to(self.last_folder)
            return True
        except ValueError:
            return False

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

    def on_finding_details(self, _event=None):
        sel = self.find_tree.selection()
        if not sel:
            return
        vals = self.find_tree.item(sel[0], "values")
        rule = next((x for x in RULES if x.id == vals[0]), None)
        text = (f"{vals[0]} - {rule.title if rule else ''}\nSeverity: {vals[1]}\n"
                f"Feature: #{vals[2]} {vals[3]} ({vals[4]})\n\n{vals[5]}\n\n"
                f"How to fix:\n{rule.recommendation if rule else ''}")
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
            out = export_report(self.results, Path(path), self.cfg, source_folder=self.last_folder)
        except PermissionError:
            messagebox.showerror(APP_NAME, "Cannot write the file - is it open in Excel?")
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
                pass
        else:
            messagebox.showinfo(APP_NAME, f"Report saved:\n{out}")

    def log(self, text: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{datetime.now():%H:%M:%S}] {text}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")


def main():
    app = AuditorApp()
    app.mainloop()


if __name__ == "__main__":
    main()
