"""Convert native Creo .prt files to model-info .inf text using Creo in batch mode.

How it works (verified with Creo Parametric 12.4):

* Each part is copied into a private temp folder under an ASCII-safe name.
* A config.pro in that folder makes the File Open dialog list that folder.
* A generated trail file opens every part, runs Tools > Model Information
  (ProCmdInfoModel, which writes <model>.inf.N), closes the window and erases the model.
* Creo runs with -g:no_graphics, so no window appears.

Safety: when a part cannot be opened, Creo writes the information of whatever model is
still displayed instead. So an .inf is only accepted when Creo's own trail log shows it
was written right after *that* part was opened, and its file name and PART header match.
Anything else falls back to the limited .prt scan - never to another part's data.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .parser import file_base_and_version

TEMP_PREFIX = "CreoAuditor_"


def _pids(image: str) -> set[int]:
    """PIDs of running processes with this image name (empty set on any error)."""
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    pids = set()
    for line in out.splitlines():
        parts = [s.strip('"') for s in line.split('","')]
        if len(parts) > 1 and parts[0].lower() == image.lower() and parts[1].isdigit():
            pids.add(int(parts[1]))
    return pids


def _remove_tree(root: Path, wait_s: float) -> bool:
    """rmtree that retries while files are still locked; True when the folder is gone."""
    deadline = time.time() + wait_s
    while True:
        shutil.rmtree(root, ignore_errors=True)
        if not root.exists():
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.5)

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
CREO_EXE_NAMES = ("parametric.exe",)
DEFAULT_TRAIL_VERSION = 2530      # Creo 12 trail format
SAFE_NAME = re.compile(r"[a-z0-9_\-]{1,31}")

# ------------------------------------------------------------------ discovery


@dataclass
class CreoInstall:
    exe: Path
    version: str

    @property
    def label(self) -> str:
        return f"Creo Parametric {self.version}" if self.version else "Creo Parametric"


def _version_from_path(p: Path) -> tuple[int, ...]:
    m = re.search(r"Creo\s*([\d.]+)", str(p), re.I)
    if not m:
        return (0,)
    return tuple(int(x) for x in m.group(1).split(".") if x.isdigit())


def _registry_candidates() -> list[Path]:
    if sys.platform != "win32":
        return []
    import winreg
    out: list[Path] = []
    keys = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")]
    for hive, path in keys:
        try:
            root = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, i)) as k:
                        name = str(winreg.QueryValueEx(k, "DisplayName")[0])
                        if "creo parametric" not in name.lower():
                            continue
                        loc = str(winreg.QueryValueEx(k, "InstallLocation")[0])
                except OSError:
                    continue
                out.append(Path(loc) / "bin" / "parametric.exe")
    return out


def _glob_candidates() -> list[Path]:
    out: list[Path] = []
    roots = [os.environ.get("ProgramFiles", r"C:\Program Files"),
             os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "C:\\", "D:\\"]
    for r in roots:
        base = Path(r) / "PTC"
        if base.is_dir():
            out.extend(base.glob("Creo*/Parametric/bin/parametric.exe"))
            out.extend(base.glob("Creo*/Common Files/*/bin/parametric.exe"))
    return out


def find_creo(custom_path: str = "") -> CreoInstall | None:
    """Locate parametric.exe: user setting first, then registry, then the usual PTC folders."""
    if custom_path:
        p = Path(custom_path.strip().strip('"'))
        if p.is_dir():
            p = p / "parametric.exe"
        if p.is_file():
            v = _version_from_path(p)
            return CreoInstall(p, ".".join(map(str, v)) if v != (0,) else "")
    seen, found = set(), []
    for p in _registry_candidates() + _glob_candidates():
        key = str(p).lower()
        if key not in seen and p.is_file():
            seen.add(key)
            found.append(p)
    if not found:
        return None
    best = max(found, key=_version_from_path)
    v = _version_from_path(best)
    return CreoInstall(best, ".".join(map(str, v)) if v != (0,) else "")


def creo_already_running() -> bool:
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq xtop.exe", "/NH"], capture_output=True,
                             text=True, timeout=10, creationflags=CREATE_NO_WINDOW).stdout
        return "xtop.exe" in out.lower()
    except (OSError, subprocess.SubprocessError):
        return False


# ------------------------------------------------------------------ trail log


RE_LOG_ACTIVATE = re.compile(r"~ Activate `file_open` `Ph_list\.Filelist` 1 `([^`]+?)\.prt`", re.I)
RE_LOG_START = re.compile(r"\bStart\s+(.+?)[\\/]([^\\/]+?)\.prt(?:\.\d+)?\s*$", re.I)
RE_LOG_WRITTEN = re.compile(r"Information written to file\s+(\S+?)\.?\s*$", re.I)


def parse_trail_log(text: str) -> tuple[dict[str, str], list[str]]:
    """Return ({alias: inf file name written for it}, [aliases Creo tried to open, in order])."""
    written: dict[str, str] = {}
    attempted: list[str] = []
    current: str | None = None
    opened: str | None = None
    for line in text.splitlines():
        if (m := RE_LOG_ACTIVATE.search(line)):
            current, opened = m.group(1).lower(), None
            attempted.append(current)
        elif (m := RE_LOG_START.search(line)):
            name = m.group(2).lower()
            opened = name if name == current else None
        elif (m := RE_LOG_WRITTEN.search(line)):
            fname = m.group(1)
            if opened and file_base_and_version(Path(fname))[0] == opened and opened not in written:
                written[opened] = fname
            opened = None     # one .inf per successful open
    return written, attempted


# ------------------------------------------------------------------ converter


@dataclass
class Conversion:
    source: Path
    inf: Path | None
    note: str


class CreoBatchConverter:
    def __init__(self, install: CreoInstall, settings: dict | None = None,
                 log: Callable[[str], None] | None = None):
        s = settings or {}
        self.install = install
        self.chunk_size = max(1, int(s.get("chunk_size", 40)))
        self.timeout_base = float(s.get("timeout_base_s", 120))
        self.timeout_per_part = float(s.get("timeout_per_part_s", 15))
        self.stall_timeout = float(s.get("stall_timeout_s", 60))
        self.trail_version = int(s.get("trail_version", DEFAULT_TRAIL_VERSION))
        self.log = log or (lambda _m: None)
        self.work_root: Path | None = None
        self.copy_errors: dict[str, str] = {}

    # -- public -------------------------------------------------------------------
    def convert(self, prts: list[Path],
                progress: Callable[[int, int, str], None] | None = None,
                cancel: threading.Event | None = None) -> dict[Path, Conversion]:
        progress = progress or (lambda *_a: None)
        results: dict[Path, Conversion] = {}
        if not prts:
            return results
        if creo_already_running():
            self.log("Note: Creo is already open. If your license allows only one session, "
                     "batch conversion may fail and .prt files fall back to the limited scan.")
        self.purge_stale()
        self._nmsd_before = _pids("nmsd.exe")
        self.work_root = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX))
        items = self._assign_aliases(prts)                 # [(alias, source)]
        self._session_no = 0
        self._process(items, items, results, progress, cancel)

        # one final attempt, in a fresh Creo session, for parts that failed (Creo occasionally
        # fails a part that opens fine on its own)
        again = [(a, s) for a, s in items
                 if s in results and results[s].inf is None and a not in self.copy_errors]
        creo_works = any(c.inf for c in results.values())   # no point retrying if Creo can't start
        if (again and creo_works and len(again) <= max(self.chunk_size, 10)
                and not (cancel is not None and cancel.is_set())):
            self.log(f"Retrying {len(again)} part(s) that failed, in a fresh Creo session...")
            for _a, s in again:
                del results[s]
            self._process(again, items, results, progress, cancel)

        for alias, src in items:
            results.setdefault(src, Conversion(src, None, "cancelled"))
        return results

    def _process(self, todo, all_items, results, progress, cancel) -> None:
        queue = [todo[i:i + self.chunk_size] for i in range(0, len(todo), self.chunk_size)]
        retried: set[str] = set()
        while queue:
            if cancel is not None and cancel.is_set():
                break
            chunk = queue.pop(0)
            self._session_no += 1
            session_no = self._session_no
            done = sum(1 for c in results.values())
            progress(done, len(all_items), f"Creo batch session {session_no}: {len(chunk)} part(s)…")
            found, attempted, timed_out, err = self._run_session(chunk, session_no, cancel)
            for alias, src in chunk:
                if alias in found:
                    results[src] = Conversion(src, found[alias], f"converted with {self.install.label}")
            if cancel is not None and cancel.is_set():
                break
            missing = [(a, s) for a, s in chunk if a not in found]
            if timed_out:
                # parts Creo never reached get one more chance in a fresh session
                last = attempted[-1] if attempted else None
                again = [(a, s) for a, s in missing
                         if a not in attempted and a not in retried and a not in self.copy_errors]
                for a, s in again:
                    retried.add(a)
                if again:
                    queue.insert(0, again)
                for a, s in missing:
                    if (a, s) not in again:
                        why = self.copy_errors.get(a) or (
                            "Creo stopped responding on this part" if a == last else "Creo session timed out")
                        results.setdefault(s, Conversion(s, None, why))
            else:
                for a, s in missing:
                    why = self.copy_errors.get(a) or err or (
                        "Creo could not open this part" if a in attempted else "Creo did not process this part")
                    results.setdefault(s, Conversion(s, None, why))
            done = sum(1 for c in results.values())
            progress(done, len(all_items),
                     f"Converted {sum(1 for c in results.values() if c.inf)}/{len(all_items)}")

    def cleanup(self, wait_s: float = 15.0) -> None:
        """Delete the temp work folder. Creo's xtop.exe can keep its trail/std.out files locked
        for a few seconds after parametric.exe exits, so retry until they are released."""
        root, self.work_root = self.work_root, None
        if root:
            self._stop_own_name_service()
            _remove_tree(root, wait_s)

    def _stop_own_name_service(self) -> None:
        """Creo's batch session starts nmsd.exe (PTC name service), which detaches, outlives Creo
        by 5 minutes and keeps the temp folder locked. Stop it only if this run started it and no
        other Creo session (e.g. the user's own) is running, which may be sharing it."""
        before = getattr(self, "_nmsd_before", None)
        if before is None or _pids("xtop.exe"):
            return
        for pid in _pids("nmsd.exe") - before:
            _kill_tree(pid)

    @staticmethod
    def purge_stale(max_age_s: float = 3600.0) -> None:
        """Remove CreoAuditor_* temp folders left behind by earlier runs (crash, power loss...)."""
        now = time.time()
        for d in Path(tempfile.gettempdir()).glob(TEMP_PREFIX + "*"):
            try:
                if d.is_dir() and now - d.stat().st_mtime > max_age_s:
                    _remove_tree(d, 0)
            except OSError:
                pass

    # -- internals ----------------------------------------------------------------
    @staticmethod
    def _assign_aliases(prts: list[Path]) -> list[tuple[str, Path]]:
        used: set[str] = set()
        out = []
        for i, p in enumerate(prts, 1):
            base = file_base_and_version(p)[0]
            alias = base if SAFE_NAME.fullmatch(base) and base not in used else f"ca_part_{i:04d}"
            while alias in used:
                alias += "_x"
            used.add(alias)
            out.append((alias, Path(p)))
        return out

    def _trail(self, aliases: list[str]) -> str:
        lines = [f"!trail file version No. {self.trail_version}",
                 "!Creo  TM  (generated by Creo Auditor)"]
        for a in aliases:
            lines += ["~ Command `ProCmdModelOpen` ",
                      "~ Trail `` `` `DLG_PREVIEW_POST` `file_open`",
                      f"~ Activate `file_open` `Ph_list.Filelist` 1 `{a}.prt`",
                      "~ Command `ProCmdInfoModel` ",
                      "~ Command `ProCmdWinClose` ",
                      "~ Command `ProCmdModelEraseNotDisp` ",
                      "~ Activate `file_erase_nd` `ok_pb`"]
        lines += ["~ Command `ProCmdExit` ", "~ Activate `UI Message Dialog` `yes`", ""]
        return "\n".join(lines)

    def _run_session(self, chunk, session_no, cancel):
        """Returns (found {alias: inf path}, attempted aliases, timed_out, error text)."""
        d = self.work_root / f"session_{session_no:03d}"
        d.mkdir(parents=True, exist_ok=True)
        ready = []
        for alias, src in chunk:
            try:
                shutil.copyfile(src, d / f"{alias}.prt.1")
                ready.append((alias, src))
            except OSError as e:
                self.copy_errors[alias] = f"could not read file: {e.strerror or e}"
        chunk = ready
        if not chunk:
            return {}, [], False, ""
        (d / "config.pro").write_text(
            "file_open_default_folder working_directory\n"
            f'trail_dir "{d}"\n', encoding="utf-8")
        (d / "batch_trail.txt").write_text(self._trail([a for a, _ in chunk]), encoding="utf-8")

        timeout = self.timeout_base + self.timeout_per_part * len(chunk)
        timed_out, err = False, ""
        try:
            proc = subprocess.Popen([str(self.install.exe), "-g:no_graphics", "batch_trail.txt"],
                                    cwd=d, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        except OSError as e:
            return {}, [], False, f"could not start Creo: {e}"
        start = last_growth = time.monotonic()
        last_size, next_check = -1, 0.0
        while proc.poll() is None:
            now = time.monotonic()
            if cancel is not None and cancel.is_set():
                _kill_tree(proc.pid)
                break
            if now >= next_check:              # heartbeat: Creo's trail log keeps growing while it works
                next_check = now + 2
                t = _newest(d.glob("trail.txt*"))
                size = t.stat().st_size if t else 0
                if size != last_size:
                    last_size, last_growth = size, now
            if now - last_growth > self.stall_timeout:
                timed_out = True
                self.log(f"Creo session {session_no} made no progress for {self.stall_timeout:.0f}s - restarting.")
                _kill_tree(proc.pid)
                break
            if now - start > timeout:
                timed_out = True
                self.log(f"Creo session {session_no} exceeded {timeout:.0f}s - stopping it.")
                _kill_tree(proc.pid)
                break
            time.sleep(0.25)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)

        trail = _newest(d.glob("trail.txt*"))
        written, attempted = ({}, [])
        if trail:
            written, attempted = parse_trail_log(trail.read_text(encoding="utf-8", errors="replace"))
        else:
            err = "Creo produced no log (license unavailable or Creo failed to start)"
        found: dict[str, Path] = {}
        for alias, _src in chunk:
            name = written.get(alias)
            if name is None and not trail:
                # no log to check against: the lowest-numbered file is the genuine one,
                # stale copies of a model can only be written after it
                name = _lowest_version_inf(d, alias)
            if name and _inf_matches(d / name, alias):
                found[alias] = d / name
        if not found and chunk and not err and not attempted:
            err = "Creo did not run the batch script (check the Creo version / trail format)"
        self.log(f"Creo session {session_no}: {len(found)}/{len(chunk)} converted"
                 f"{' (timed out)' if timed_out else ''} in {time.monotonic() - start:.0f}s")
        return found, attempted, timed_out, err


def _kill_tree(pid: int) -> None:
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                       timeout=30, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass


def _newest(paths) -> Path | None:
    paths = [p for p in paths if p.is_file()]
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None


def _lowest_version_inf(d: Path, alias: str) -> str | None:
    cands = [p for p in d.glob(f"{alias}.inf*") if file_base_and_version(p)[0] == alias]
    if not cands:
        return None
    return min(cands, key=lambda p: file_base_and_version(p)[2]).name


def _inf_matches(path: Path, alias: str) -> bool:
    if not path.is_file():
        return False
    head = path.read_text(encoding="utf-8", errors="replace")[:2000]
    m = re.search(r"^\s*(?:GENERIC\s+|INSTANCE\s+|SKELETON\s+)?(?:PART|ASSEMBLY|MODEL)\s+(\S+)\s*$", head, re.M)
    return bool(m) and m.group(1).lower() == alias.lower()
