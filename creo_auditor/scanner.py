"""Folder discovery and batch audit."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable

from .parser import CreoModel, file_base_and_version, file_kind, parse_file
from .rules import FileResult, audit_model


def find_creo_files(folder: Path, recursive: bool = True, latest_only: bool = True,
                    prefer_inf: bool = True) -> list[Path]:
    """Find *.inf, *.inf.N, *.prt, *.prt.N files.

    latest_only: keep only the highest Creo version number per model/extension.
    prefer_inf:  if model.inf and model.prt both exist, audit only the .inf (full detail).
    """
    folder = Path(folder)
    it: Iterable[Path] = folder.rglob("*") if recursive else folder.glob("*")
    files = [p for p in it if p.is_file() and file_kind(p)]

    if latest_only:
        best: dict[tuple[Path, str, str], Path] = {}
        for p in files:
            base, ext, ver = file_base_and_version(p)
            key = (p.parent, base, ext)
            if key not in best or ver > file_base_and_version(best[key])[2]:
                best[key] = p
        files = list(best.values())

    if prefer_inf:
        inf_keys = {(p.parent, file_base_and_version(p)[0]) for p in files if file_kind(p) == "inf"}
        files = [p for p in files
                 if file_kind(p) == "inf" or (p.parent, file_base_and_version(p)[0]) not in inf_keys]

    return sorted(files, key=lambda p: (str(p.parent).lower(), p.name.lower()))


def audit_files(paths: list[Path], cfg: dict,
                progress: Callable[[int, int, Path], None] | None = None) -> list[FileResult]:
    results: list[FileResult] = []
    for i, p in enumerate(paths, 1):
        if progress:
            progress(i, len(paths), p)
        try:
            model = parse_file(p)
            results.append(audit_model(model, cfg))
        except Exception as e:
            r = FileResult(model=CreoModel(path=p, source_kind=file_kind(p) or "?"),
                           score=0, passed=False, error=f"{type(e).__name__}: {e}")
            results.append(r)
    return results
