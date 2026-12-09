"""File discovery and batch audit (with optional Creo .prt -> .inf conversion)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Iterable

from .creo_batch import CreoBatchConverter, CreoInstall
from .parser import CreoModel, file_base_and_version, file_kind, parse_file, parse_inf_text, read_text
from .rules import FileResult, audit_model

Progress = Callable[[str, int, int, str], None]     # (stage, done, total, message)


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def find_creo_files(folder: Path, recursive: bool = True, latest_only: bool = True,
                    prefer_inf: bool = True, prt_convertible: bool = False) -> list[Path]:
    """Find *.inf, *.inf.N, *.prt, *.prt.N files.

    latest_only: keep only the highest Creo version number per model/extension.
    prefer_inf:  when model.inf.N and model.prt.M sit in the same folder, audit only one:
                 the .inf - unless Creo can convert the .prt and the .prt is newer
                 (the .inf would then describe an outdated model).
    """
    folder = Path(folder)
    it: Iterable[Path] = folder.rglob("*") if recursive else folder.glob("*")
    files = [p for p in it if p.is_file() and file_kind(p)]

    if latest_only:
        best: dict[tuple[str, str, str], Path] = {}
        for p in files:
            base, ext, ver = file_base_and_version(p)
            key = (str(p.parent).lower(), base, ext)
            if key not in best or ver > file_base_and_version(best[key])[2]:
                best[key] = p
        files = list(best.values())

    if prefer_inf:
        by_model: dict[tuple[str, str], dict[str, list[Path]]] = {}
        for p in files:
            base, ext, _ = file_base_and_version(p)
            by_model.setdefault((str(p.parent).lower(), base), {}).setdefault(ext, []).append(p)
        keep: list[Path] = []
        for group in by_model.values():
            infs, prts = group.get("inf", []), group.get("prt", [])
            if infs and prts:
                newest_inf = max(_mtime(p) for p in infs)
                newest_prt = max(_mtime(p) for p in prts)
                keep.extend(prts if (prt_convertible and newest_prt > newest_inf + 1) else infs)
            else:
                keep.extend(infs or prts)
        files = keep

    return sorted(files, key=lambda p: (str(p.parent).lower(), p.name.lower()))


def collect_targets(target: Path, recursive: bool = True, latest_only: bool = True,
                    prefer_inf: bool = True, prt_convertible: bool = False) -> list[Path]:
    """A single chosen file is audited as-is; a folder is scanned."""
    target = Path(target)
    if target.is_file():
        return [target] if file_kind(target) else []
    return find_creo_files(target, recursive, latest_only, prefer_inf, prt_convertible)


def sibling_inf(prt: Path) -> Path | None:
    """The newest model.inf[.N] next to model.prt[.N] (same base name, any version)."""
    base = file_base_and_version(prt)[0]
    cands = [p for p in prt.parent.glob("*") if p.is_file() and file_kind(p) == "inf"
             and file_base_and_version(p)[0] == base]
    return max(cands, key=lambda p: file_base_and_version(p)[2]) if cands else None


def audit_files(paths: list[Path], cfg: dict, progress: Progress | None = None,
                creo: CreoInstall | None = None, log: Callable[[str], None] | None = None,
                cancel: threading.Event | None = None) -> list[FileResult]:
    progress = progress or (lambda *_a: None)
    log = log or (lambda _m: None)
    paths = [Path(p) for p in paths]
    prts = [p for p in paths if file_kind(p) == "prt"]

    conversions = {}
    converter = None
    if creo is not None and prts:
        log(f"Converting {len(prts)} .prt file(s) with {creo.label} (background, no window)...")
        converter = CreoBatchConverter(creo, cfg.get("creo", {}), log=log)
        conversions = converter.convert(
            prts, progress=lambda i, n, msg: progress("convert", i, n, msg), cancel=cancel)
        ok = sum(1 for c in conversions.values() if c.inf)
        log(f"Creo converted {ok}/{len(prts)} .prt file(s).")

    results: list[FileResult] = []
    try:
        for i, p in enumerate(paths, 1):
            if cancel is not None and cancel.is_set():
                break
            progress("audit", i, len(paths), p.name)
            try:
                model = _load_model(p, conversions.get(p), creo is not None)
                results.append(audit_model(model, cfg))
            except Exception as e:   # one bad file must never stop the batch
                results.append(FileResult(model=CreoModel(path=p, source_kind=file_kind(p) or "?"),
                                          score=0, passed=False, error=f"{type(e).__name__}: {e}"))
    finally:
        if converter is not None:
            converter.cleanup()
    return results


def _load_model(p: Path, conv, creo_used: bool) -> CreoModel:
    if file_kind(p) != "prt":
        return parse_file(p)
    base = file_base_and_version(p)[0]
    if conv is not None and conv.inf is not None:
        model = parse_inf_text(read_text(conv.inf), p)
        model.converted_by_creo = True
        model.inf_path = conv.inf
        model.model_name = model.model_name if model.model_name.lower() == base else base.upper()
        model.parse_warnings.insert(0, f"Read from .prt: {conv.note}.")
        return model
    sib = sibling_inf(p)
    if sib is not None:
        model = parse_inf_text(read_text(sib), p)
        model.inf_path = sib
        reason = f"Creo conversion failed ({conv.note})" if conv else "Creo not available"
        age = " - NOTE: the .inf is older than the .prt and may be outdated" if _mtime(sib) + 1 < _mtime(p) else ""
        model.parse_warnings.insert(0, f"{reason}; used {sib.name} from the same folder{age}.")
        return model
    model = parse_file(p)
    if conv is not None:
        model.parse_warnings.insert(0, f"Creo conversion failed: {conv.note}.")
    return model
