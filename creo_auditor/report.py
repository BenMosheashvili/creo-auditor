"""Excel report export (openpyxl)."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import APP_NAME, __version__
from .rules import RULES, FileResult, rule_setting

HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
HEADER_FONT = Font(bold=True, color="FFFFFF")
TITLE_FONT = Font(bold=True, size=14)
THIN = Side(style="thin", color="C8CED6")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WRAP = Alignment(wrap_text=True, vertical="top")

FILLS = {
    "PASS": PatternFill("solid", fgColor="D6F0DC"),
    "FAIL": PatternFill("solid", fgColor="F8D3D0"),
    "LIMITED": PatternFill("solid", fgColor="FCE8C3"),
    "High": PatternFill("solid", fgColor="F8D3D0"),
    "Medium": PatternFill("solid", fgColor="FCE8C3"),
    "Low": PatternFill("solid", fgColor="E3ECF7"),
    "N/A": PatternFill("solid", fgColor="EDEDED"),
    "OFF": PatternFill("solid", fgColor="EDEDED"),
    "ERROR": PatternFill("solid", fgColor="E5D3F2"),
}


def source_label(model) -> str:
    """How the file was read: INF, PRT via Creo, PRT via a sibling .inf, or limited PRT scan."""
    if getattr(model, "converted_by_creo", False):
        return "PRT (via Creo)"
    if model.source_kind == "prt":
        return "PRT (limited)"
    if getattr(model, "inf_path", None) is not None and Path(model.inf_path) != Path(model.path):
        return "PRT (sibling .inf)"
    return "INF"


def _table(ws, headers: list[str], rows: list[list], start_row: int = 1,
           widths: list[int] | None = None, wrap_cols: set[int] = frozenset()):
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=start_row, column=c, value=h)
        cell.fill, cell.font, cell.border = HEADER_FILL, HEADER_FONT, BORDER
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for r, row in enumerate(rows, start_row + 1):
        for c, v in enumerate(row, 1):
            cell = ws.cell(row=r, column=c, value=v)
            cell.border = BORDER
            if c in wrap_cols:
                cell.alignment = WRAP
            else:
                cell.alignment = Alignment(vertical="top")
    last_col = get_column_letter(len(headers))
    ws.auto_filter.ref = f"A{start_row}:{last_col}{start_row + max(len(rows), 1)}"
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    if widths:
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w


# rule id -> (problem, how to fix), shown on the Hebrew sheets
HEBREW = {
    "R01": ("פיצ'ר בלי שם משלו", "לחיצה ימנית על הפיצ'ר בעץ > Rename, ולתת שם שמתאר אותו"),
    "R02": ("סקיצה נפרדת (SKETCH)", "להגדיר את הסקיצה בתוך הפיצ'ר (Placement > Define)"),
    "R03": ("עומק Blind בחיתוך", "לשנות את העומק ל-Through All"),
    "R04": ("פיצ'ר מושהה (Suppressed)", "להחזיר אותו (Resume) או למחוק"),
    "R05": ("יותר מדי מידות בפיצ'ר", "להשתמש באילוצים או לפצל לכמה פיצ'רים"),
    "R06": ("פיצ'ר שלא נלמד", "לבנות עם פיצ'רים שנלמדו, או להוסיף אותו לרשימה ב-Rules & Settings"),
    "R07": ("שם ברירת מחדל למישור / ציר / נקודה", "לשנות שם (למשל DTM1 ל-MID_PLANE)"),
    "R08": ("חסרים 3 מישורי הבסיס בהתחלה", "להתחיל את הקובץ מתבנית"),
    "R09": ("אין מערכת צירים", "להוסיף Coordinate System"),
    "R10": ("מערכת יחידות שגויה", "File > Prepare > Model Properties > Units"),
    "R11": ("לא הוגדר חומר", "File > Prepare > Model Properties > Material"),
    "R12": ("סקיצה על פאה של המודל", "להעביר את הסקיצה למישור (Datum Plane)"),
    "R13": ("פיצ'ר שנכשל", "לתקן את ההפניות ולעשות Regenerate"),
    "R14": ("יותר מדי הפניות (Parents)", "להפנות למישורים וצירים ולא לקצוות"),
    "R15": ("מישור / ציר לא משויך לשכבה", "להוסיף אותו לשכבה (Layer)"),
}
HEBREW_RESULT = {"PASS": "עבר", "FAIL": "נכשל", "LIMITED": "נבדק חלקית", "ERROR": "שגיאה"}
HEBREW_SEVERITY = {"High": "חמור", "Medium": "בינוני", "Low": "קל"}


def _rtl(ws):
    """Right-to-left sheet with right-aligned, wrapped cells, printable on one page width."""
    ws.sheet_view.rightToLeft = True
    for row in ws.iter_rows():
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top", horizontal="right", readingOrder=2)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def _hebrew_sheets(wb: Workbook, results: list[FileResult]):
    summary, details = [], []
    for r in results:
        by_rule: dict[str, list] = {}
        for f in r.findings:
            by_rule.setdefault(f.rule_id, []).append(f)
        ordered = sorted(by_rule.items(), key=lambda kv: (["High", "Medium", "Low"].index(kv[1][0].severity), kv[0]))
        todo = []
        for rule_id, found in ordered:
            problem, fix = HEBREW.get(rule_id, (found[0].rule_title, found[0].recommendation))
            where = [f"#{f.feature_no} " + (f.feature_type if f.feature_name.startswith("<") else f.feature_name)
                     for f in found if f.feature_no is not None]
            todo.append(f"• {problem}" + (f" ({len(where)})" if len(where) > 1 else ""))
            details.append([r.model.path.name, HEBREW_SEVERITY.get(found[0].severity, found[0].severity),
                            problem, "\n".join(where) or "כל המודל", fix])
        if r.error:
            todo = [r.error]
        elif r.limited:
            todo.append("הקובץ נבדק רק לפי חלק מהכללים (Creo לא המיר אותו)")
        summary.append([r.model.path.name, HEBREW_RESULT[r.result], r.score, "\n".join(todo) or "הכל תקין"])

    ws = wb.active
    ws.title = "סיכום"
    _table(ws, ["קובץ", "תוצאה", "ציון", "מה לתקן"], summary, widths=[30, 14, 8, 60])
    _rtl(ws)
    for i, r in enumerate(results, 2):
        ws.cell(row=i, column=2).fill = FILLS.get(r.result, FILLS["N/A"])
        ws.cell(row=i, column=2).font = Font(bold=True)

    ws = wb.create_sheet("איך לתקן")
    _table(ws, ["קובץ", "חומרה", "הבעיה", "איפה", "איך לתקן"], details, widths=[28, 9, 34, 30, 60])
    _rtl(ws)


def export_report(results: list[FileResult], out_path: Path, cfg: dict, source_folder: str = "") -> Path:
    out_path = Path(out_path)
    wb = Workbook()

    # ------------------------------------------------------------------ Summary
    _hebrew_sheets(wb, results)
    ws = wb.create_sheet("Summary")
    ws["A1"] = f"{APP_NAME} - CAD Modeling Rules Audit"
    ws["A1"].font = TITLE_FONT
    total = len(results)
    passed = sum(1 for r in results if r.result == "PASS")
    limited = sum(1 for r in results if r.result == "LIMITED")
    meta = [
        ("Generated", datetime.now().strftime("%Y-%m-%d %H:%M")),
        ("Folder", source_folder),
        ("Files audited", total),
        ("Passed", passed),
        ("Failed", total - passed - limited),
        ("Limited (only 4 of 15 rules could run)", limited),
        ("Pass score", f">= {cfg.get('pass_score', 70)}"
                       + (" and no High findings" if cfg.get("fail_on_high", True) else "")),
        ("Tool version", __version__),
    ]
    for i, (k, v) in enumerate(meta, 3):
        ws.cell(row=i, column=1, value=k).font = Font(bold=True)
        ws.cell(row=i, column=2, value=v)
    start = 3 + len(meta) + 1
    headers = ["File", "Folder", "Source", "Model", "Type", "Units", "Material", "Features",
               "High", "Medium", "Low", "Total findings", "Score", "Result", "Notes"]
    rows = []
    for r in results:
        m = r.model
        notes = r.error or "; ".join(m.parse_warnings)
        result = r.result
        rows.append([m.path.name, str(m.path.parent), source_label(m), m.model_name, m.model_type,
                     m.units_system or "", m.material or "", len(m.features),
                     r.count("High"), r.count("Medium"), r.count("Low"), len(r.findings),
                     r.score, result, notes])
    _table(ws, headers, rows, start_row=start,
           widths=[30, 30, 17, 22, 10, 8, 24, 9, 7, 9, 7, 9, 8, 9, 60], wrap_cols={15})
    res_col = headers.index("Result") + 1
    for i in range(start + 1, start + 1 + len(rows)):
        cell = ws.cell(row=i, column=res_col)
        cell.fill = FILLS.get(cell.value, FILLS["N/A"])
        cell.font = Font(bold=True)
    score_col = get_column_letter(headers.index("Score") + 1)
    if rows:
        rng = f"{score_col}{start + 1}:{score_col}{start + len(rows)}"
        ws.conditional_formatting.add(rng, CellIsRule(operator="lessThan",
                                                      formula=[str(cfg.get("pass_score", 70))],
                                                      fill=FILLS["FAIL"]))

    # ----------------------------------------------------------------- Findings
    ws = wb.create_sheet("Findings")
    headers = ["File", "Rule", "Rule title", "Severity", "Feature #", "Feature name",
               "Feature type", "Finding", "Recommendation"]
    rows = []
    for r in results:
        for f in r.findings:
            rows.append([r.model.path.name, f.rule_id, f.rule_title, f.severity, f.feature_no,
                         f.feature_name, f.feature_type, f.message, f.recommendation])
    _table(ws, headers, rows, widths=[28, 7, 30, 10, 10, 24, 22, 60, 60], wrap_cols={8, 9})
    for i in range(2, 2 + len(rows)):
        c = ws.cell(row=i, column=4)
        c.fill = FILLS.get(c.value, FILLS["N/A"])

    # -------------------------------------------------------------- Rule matrix
    ws = wb.create_sheet("Rule Matrix")
    headers = ["File"] + [r.id for r in RULES] + ["Score", "Result"]
    rows = []
    for r in results:
        cells = []
        for rule in RULES:
            st = r.rule_status.get(rule.id, "N/A" if r.error else "")
            n = sum(1 for f in r.findings if f.rule_id == rule.id)
            cells.append(f"FAIL ({n})" if st == "FAIL" else st)
        rows.append([r.model.path.name] + cells +
                    [r.score, r.result])
    _table(ws, headers, rows, widths=[30] + [10] * len(RULES) + [8, 9])
    for i in range(2, 2 + len(rows)):
        for c in range(2, len(headers) + 1):
            cell = ws.cell(row=i, column=c)
            key = str(cell.value).split(" ")[0] if cell.value is not None else ""
            if key in FILLS:
                cell.fill = FILLS[key]
                cell.alignment = Alignment(horizontal="center")
    legend_row = len(rows) + 4
    ws.cell(row=legend_row, column=1, value="Rule legend").font = Font(bold=True)
    for i, rule in enumerate(RULES, legend_row + 1):
        ws.cell(row=i, column=1, value=rule.id)
        ws.cell(row=i, column=2, value=rule.title)

    # ----------------------------------------------------------------- Features
    ws = wb.create_sheet("Features")
    headers = ["File", "Feature #", "Internal ID", "Name", "Name source", "Type", "Category",
               "Parents", "Children", "Dimensions", "Depth / angle options", "Sketching plane",
               "Layers", "Suppressed", "Status"]
    rows = []
    for r in results:
        for f in r.model.features:
            depth = "; ".join(f"{e.name}={e.info}" for e in f.elements
                              if re.search(r"depth|angle", e.name, re.I) and e.info
                              and e.info.lower() != "defined")
            sk = "; ".join(e.info for e in f.element("Sketching Plane"))
            rows.append([r.model.path.name, f.number, f.internal_id, f.name or "", f.name_source,
                         f.type_header, f.category,
                         " ".join(f"#{p}" for p in f.parents), " ".join(f"#{c}" for c in f.children),
                         ", ".join(f"{d.symbol}={d.displayed}" for d in f.dimensions),
                         depth, sk, ", ".join(f.layers), "YES" if f.suppressed else "",
                         ", ".join(f.status_flags)])
    _table(ws, headers, rows, widths=[28, 9, 10, 22, 12, 22, 18, 14, 18, 36, 40, 28, 22, 10, 14],
           wrap_cols={10, 11})

    # -------------------------------------------------------------------- Rules
    ws = wb.create_sheet("Rules")
    headers = ["Rule", "Title", "Enabled", "Severity", "Description", "Recommendation", "Works on .prt scan"]
    rows = []
    for rule in RULES:
        enabled, sev = rule_setting(cfg, rule)
        rows.append([rule.id, rule.title, "Yes" if enabled else "No", sev, rule.description,
                     rule.recommendation, "No" if rule.needs_full_info else "Yes"])
    _table(ws, headers, rows, widths=[7, 32, 9, 10, 60, 60, 12], wrap_cols={5, 6})
    r0 = len(rows) + 4
    ws.cell(row=r0, column=1, value="Settings used").font = Font(bold=True)
    th = cfg.get("thresholds", {})
    settings = [
        ("Max dimensions per feature", th.get("max_dims_per_feature")),
        ("Max parents per feature", th.get("max_parents_per_feature")),
        ("Required units", th.get("required_units")),
        ("Blind-depth check on", ", ".join(cfg.get("blind_check_categories", []))),
        ("Learned features", ", ".join(cfg.get("learned_features", []))),
        ("Severity weights", ", ".join(f"{k}={v}" for k, v in cfg.get("severity_weights", {}).items())),
    ]
    for i, (k, v) in enumerate(settings, r0 + 1):
        ws.cell(row=i, column=1, value=k)
        ws.cell(row=i, column=2, value=str(v))

    for name in ("Summary", "Findings", "Rule Matrix", "Features", "Rules"):
        wb[name].sheet_state = "hidden"     # technical detail: right-click a tab > Unhide

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path
