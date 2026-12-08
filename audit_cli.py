"""Headless command line: python audit_cli.py <folder> [-o report.xlsx]"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from creo_auditor.config import load_config
from creo_auditor.report import export_report
from creo_auditor.scanner import audit_files, find_creo_files


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Audit Creo .inf/.prt files against CAD modeling rules.")
    ap.add_argument("folder", type=Path)
    ap.add_argument("-o", "--output", type=Path, help="Excel report path")
    ap.add_argument("--no-recursive", action="store_true")
    ap.add_argument("--all-versions", action="store_true")
    ap.add_argument("--config", type=Path, help="rules_config.json to use")
    a = ap.parse_args(argv)

    cfg, warn = load_config(a.config)
    if warn:
        print("WARNING:", warn)
    files = find_creo_files(a.folder, recursive=not a.no_recursive, latest_only=not a.all_versions)
    print(f"Found {len(files)} file(s)")
    results = audit_files(files, cfg)
    for r in results:
        status = "ERROR" if r.error else ("PASS" if r.passed else "FAIL")
        print(f"\n{r.model.path.name}: {status}  score={r.score}  findings={len(r.findings)}")
        for w in r.model.parse_warnings:
            print("   note:", w)
        for f in r.findings:
            feat = f"#{f.feature_no} {f.feature_name}" if f.feature_no is not None else "(model)"
            print(f"   [{f.rule_id} {f.severity:<6}] {feat}: {f.message}")
    out = a.output or a.folder / f"Creo_Audit_{datetime.now():%Y%m%d_%H%M}.xlsx"
    export_report(results, out, cfg, source_folder=str(a.folder))
    print(f"\nReport: {out}")
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
