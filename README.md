פרוייקט שנוצר בשיתוף המרצה שלי בקורס שרטוט הנדסי של הטמעת AI בתוכנות CAD .  
שילוב הניסיון ההנדסי העמוק שלו עם התוכנה והידע שלי בAI והטמעתו ובכך יצרנו פרוייקט זה שהתחיל כמערכת אוטונומית וממשיך בהבנה עד כמה העולם של הAI גולש לדספלינות שונות ויכול לעזור ולשנות את הדרך בה אנו עובדים גם בהן !

# Creo Auditor

Offline Windows desktop app that audits a folder of PTC Creo files against 15 CAD modeling rules and
exports an Excel report. It runs fully offline: no AI, no internet, no Creo license.

> **Disclaimer:** This is an independent open-source project. It is not affiliated with, endorsed by
> or sponsored by PTC Inc. "Creo" is a trademark of PTC Inc. and is used here only to describe which
> files the tool reads. The tool does not use any PTC code. It only reads text files that Creo writes.

## Download

Get `CreoAuditor.exe` from the [Releases](../../releases) page. You don't need to install anything.
The exe isn't code-signed, so Windows SmartScreen may show "Windows protected your PC". Click
**More info > Run anyway**. Some antivirus tools also falsely flag PyInstaller one-file builds. If you'd
rather not trust a downloaded exe, build it yourself from source with `build.bat` (see below).

## Use

1. Run `CreoAuditor.exe`, or `python app.py` from source.
2. Pick a folder and press **Run Audit**. Subfolders are scanned. Creo version suffixes such as
   `part.inf.3` are handled, and by default only the latest version of each model is audited.
3. Click a file to see its findings. Double-click a finding to see how to fix it.
4. Press **Export Excel**. The workbook has these sheets: **Summary**, **Findings**, **Rule Matrix**,
   **Features** (the full feature inventory) and **Rules** (the settings used).

Headless: `python audit_cli.py <folder> [-o report.xlsx]`. It exits with 1 if any file fails.

### Getting the `.inf` file from Creo
Use **Tools > Model Information > Feature** for all features, or **Info > Feature**, then save the
output. Creo writes `<model>.inf` (with a version suffix such as `.inf.1`). This text file gives a full
audit.

`.prt` files are binary and compressed. They only get a best-effort scan for plain-text feature names,
so only R01, R02, R06 and R07 can run on them. The other rules show **N/A**. When a `.inf` and a `.prt`
share the same name, the `.inf` is used.

## The 15 rules

| ID | Rule | Default severity |
|----|------|------------------|
| R01 | Default feature name (`EXTRUDE_1`, unnamed solid features) | Medium |
| R02 | Standalone `SKETCH` feature | Medium |
| R03 | `BLIND` (Variable) depth on a cut/hole instead of `THROUGH ALL` | High |
| R04 | Suppressed feature | High |
| R05 | Too many dimensions in one feature (> 6) | Medium |
| R06 | Unlearned feature type (not on the learned list, e.g. Sweep, Blend) | High |
| R07 | Default datum name (`DTM1`, `A_1`, `PNT0`, `CSYS0`) | Low |
| R08 | Model doesn't start with the 3 default datum planes | High |
| R09 | No coordinate system | Medium |
| R10 | Wrong unit system (default `mmKs`) | High |
| R11 | No material assigned (`PTC_SYSTEM_MTRL_PROPS`) | Low |
| R12 | Sketch placed on a part surface instead of a datum plane | Low |
| R13 | Failed / incomplete / frozen feature | High |
| R14 | Too many parent references (> 4) | Low |
| R15 | Datum feature not on a layer | Low |

**Score** = 100 − (High × 10 + Medium × 5 + Low × 2). A file passes when the score is at least 70 and
it has no High finding. You can change all of this in the **Rules & Settings** tab: turn rules on or
off, change severities and thresholds, and edit the learned-feature list. **Save settings** writes
`rules_config.json` next to the exe (or next to `app.py`). To give everyone the same rules, ship that
file next to the exe.

A feature that has no `NAME =` line in the `.inf` still has its Creo default name. The app infers that
name from references such as `Surf:F5(EXTRUDE_1)` when it can.

## Build the exe

```bat
build.bat
```

The script creates `.venv`, installs `customtkinter`, `openpyxl` and `pyinstaller`, runs the unit tests,
and builds `dist\CreoAuditor.exe` (one file, windowed). To build offline, run
`pip download -d wheels customtkinter openpyxl pyinstaller` on a connected machine first. `build.bat`
then installs from `wheels\`.

## Layout

```
app.py                  GUI (CustomTkinter)
audit_cli.py            command-line runner
creo_auditor/parser.py  .inf parser + .prt string scan
creo_auditor/rules.py   15 rules + scoring
creo_auditor/report.py  Excel export (openpyxl)
creo_auditor/scanner.py folder discovery / version handling
creo_auditor/config.py  defaults + rules_config.json
tests/                  unit tests + sample files
```

## License

MIT. See [LICENSE](LICENSE).
