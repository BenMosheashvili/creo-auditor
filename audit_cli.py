"""Headless command line: python audit_cli.py <folder-or-file> [-o report.xlsx]"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from creo_auditor.config import load_config
from creo_auditor.creo_batch import find_creo
from creo_auditor.report import export_report, source_label
from creo_auditor.scanner import audit_files, collect_targets


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Audit Creo .inf/.prt files against CAD modeling rules.")
    ap.add_argument("target", type=Path, help="folder to scan, or a single .prt/.inf file")
    ap.add_argument("-o", "--output", type=Path, help="Excel report path")
    ap.add_argument("--no-recursive", action="store_true")
    ap.add_argument("--all-versions", action="store_true")
    ap.add_argument("--no-creo", action="store_true", help="never use Creo to convert .prt files")
    ap.add_argument("--creo-path", default="", help="path to parametric.exe (default: auto-detect)")
    ap.add_argument("--config", type=Path, help="rules_config.json to use")
    a = ap.parse_args(argv)

    if not a.target.exists():
        print(f"Not found: {a.target}")
        return 2
    cfg, warn = load_config(a.config)
    if warn:
        print("WARNING:", warn)
    creo = None
    if not a.no_creo and cfg.get("creo", {}).get("enabled", True):
        creo = find_creo(a.creo_path or cfg.get("creo", {}).get("exe_path", ""))
        print(f"Creo: {creo.label} ({creo.exe})" if creo else "Creo: not found - .prt files get the limited scan")
    files = collect_targets(a.target, recursive=not a.no_recursive, latest_only=not a.all_versions,
                            prt_convertible=creo is not None)
    print(f"Found {len(files)} file(s)")
    results = audit_files(files, cfg, creo=creo, log=print)
    for r in results:
        status = r.result
        print(f"\n{r.model.path.name} [{source_label(r.model)}]: {status}  score={r.score}  findings={len(r.findings)}")
        for w in r.model.parse_warnings:
            print("   note:", w)
        if r.error:
            print("   error:", r.error)
        for f in r.findings:
            feat = f"#{f.feature_no} {f.feature_name}" if f.feature_no is not None else "(model)"
            print(f"   [{f.rule_id} {f.severity:<6}] {feat}: {f.message}")
    folder = a.target if a.target.is_dir() else a.target.parent
    out = a.output or folder / f"Creo_Audit_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    export_report(results, out, cfg, source_folder=str(a.target))
    print(f"\nReport: {out}")
    return 0 if results and all(r.result == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
