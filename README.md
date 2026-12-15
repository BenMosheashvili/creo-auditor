פרוייקט שנוצר בשיתוף המרצה שלי בקורס שרטוט הנדסי של הטמעת AI בתוכנות CAD . 
שילוב הניסיון ההנדסי העמוק שלו עם התוכנה והידע שלי בAI והטמעתו ובכך יצרנו פרוייקט זה שהתחיל כמערכת אוטונומית וממשיך בהבנה עד כמה העולם של הAI גולש לדספלינות שונות ויכול לעזור ולשנות את הדרך בה אנו עובדים גם בהן !

# Creo Auditor

Offline Windows desktop app that audits Creo part files (a whole folder, or a single file) against 15 CAD
modeling rules and exports an Excel report. It runs fully offline: no AI, no internet. Creo is optional:
if it's installed, `.prt` files get the full audit; without it, `.inf` files still get the full audit.

**Version 1.2.0** · Windows 10/11 · MIT license · **No AI / LLM**: every check is a fixed, readable rule
in [`creo_auditor/rules.py`](creo_auditor/rules.py). The app makes no network connections and sends no
data anywhere.

**בעברית:** אפליקציה לווינדוס שבודקת קובצי חלקים של Creo (תיקייה שלמה או קובץ בודד) מול 15 כללי
מידול, ומפיקה דוח Excel עם ציון לכל חלק והסבר איך לתקן כל בעיה. היא עובדת בלי אינטרנט ובלי AI. אם Creo
מותקן במחשב, גם קובצי `.prt` נבדקים במלואם. בלי Creo, נבדקים במלואם קובצי `.inf`, וקובצי `.prt`
נבדקים רק חלקית (4 מתוך 15 כללים).

![Results tab](docs/screenshot-results.png)

> **Disclaimer:** This is an independent open-source project. It is not affiliated with, endorsed by
> or sponsored by PTC Inc. "Creo" is a trademark of PTC Inc. and is used here only to describe which
> files the tool reads. The tool contains no PTC code. It reads the text files Creo writes and, if Creo
> is installed, asks your own Creo to write them.

## Download

Get `CreoAuditor.exe` from the [Releases](../../releases) page. You don't need to install anything.
The exe isn't code-signed, so Windows SmartScreen may show "Windows protected your PC". Click
**More info > Run anyway**. Some antivirus tools also falsely flag PyInstaller one-file builds. If you'd
rather not trust a downloaded exe, build it yourself from source with `build.bat` (see below).

If Windows says **"An Application Control policy has blocked this file"**, Smart App Control is on.
Smart App Control blocks unsigned apps that don't have a reputation yet, and it has no "Run anyway"
option. In that case, run from source instead: `python app.py` with the dependencies installed, or
`.venv\Scripts\python app.py` after one run of `build.bat`.

## Install and run

**Option 1: the exe.** Download `CreoAuditor.exe` from [Releases](../../releases) and double-click it
(see the SmartScreen and Smart App Control notes above).

**Option 2: from source** (Python 3.10 or newer, from [python.org](https://www.python.org/downloads/)).
Download the repository (**Code > Download ZIP**, or *Source code (zip)* on the Releases page), unzip
it, and double-click **`run.bat`**. On first start it creates a `.venv` folder and installs the two
dependencies (`customtkinter`, `openpyxl`), which needs internet once. After that it starts straight away.

Or by hand:

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app.py
```

## Use

1. Run `CreoAuditor.exe`, or `python app.py` from source. The window opens maximized.
2. Press **Browse Folder…** to audit a whole folder, or **Browse File…** to audit one `.prt` or `.inf`
   file. Then press **Run Audit** (press **Stop** to cancel). In a folder, subfolders are scanned, Creo
   version suffixes such as `part.prt.3` are handled, and by default only the latest version of each
   model is audited.
3. Click a file to see its findings. Double-click a finding to see how to fix it. The **Read as**
   column shows how each file was read (see below).
4. Press **Export Excel**. The workbook opens on two Hebrew sheets: **סיכום** (result, score and what to
   fix per file) and **איך לתקן** (where each problem is and how to fix it). The technical sheets
   (**Summary**, **Findings**, **Rule Matrix**, **Features**, **Rules**) are hidden; right-click a tab >
   **Unhide** to see them.

Headless: `python audit_cli.py <folder-or-file> [-o report.xlsx] [--no-creo]`. It exits with 1 if any
file fails.

## Example

[`docs/example/`](docs/example) has three synthetic input files (made up for this repo, not real
coursework). Auditing that folder gives [`docs/sample_report.xlsx`](docs/sample_report.xlsx):

| File | What it shows | Result |
|---|---|---|
| `demo_good.inf.1` | a cleanly modeled part | PASS |
| `demo_bad.inf` | default names, a blind and suppressed cut, a failed feature, wrong units… | FAIL |
| `demo_formats.inf.2` | blends, mirrors, rounds, patterns, relations (parser coverage) | FAIL |

The workbook has these sheets:

| Sheet | Contents |
|---|---|
| **סיכום** | one row per file: result, score and what to fix (Hebrew, right-to-left) |
| **איך לתקן** | every problem: file, feature, and how to fix it (Hebrew) |
| **Summary** | per file: how it was read, model, units, material, feature count, findings per severity, score, result |
| **Findings** | one row per finding: rule, severity, feature number, name and type, message, recommendation |
| **Rule Matrix** | files × 15 rules, each cell PASS / FAIL (n) / N/A |
| **Features** | the full feature inventory of every file: type, name, parents, dimensions, layers, status |
| **Rules** | the rule settings used for this report |

The last five are hidden by default; right-click a sheet tab > **Unhide** to show them.

![Rules & Settings tab](docs/screenshot-settings.png)

### How `.prt` files are read

`.prt` files are binary, so the app needs Creo's own text output (`.inf`) for a full audit. It gets it in
this order:

| Read as | When | Rules |
|---|---|---|
| **PRT (via Creo)** | Creo Parametric is installed. The app runs Creo in the background (`-g:no_graphics`, no window), opens each part and saves **Tools > Model Information** as `.inf`. Your files are copied to a temp folder first, so they are never changed. | all 15 |
| **PRT (sibling .inf)** | Creo isn't available, but a `<model>.inf.N` sits next to the `.prt`. Matching ignores version numbers and capitals (`bracket.inf.1` matches `BRACKET.prt.3`). | all 15 |
| **PRT (limited)** | Neither. Only plain-text feature names can be read. | R01, R02, R06, R07; the rest show **N/A** |

Creo is found automatically (Windows registry and `C:\Program Files\PTC`). You can also set the path to
`parametric.exe` under **Rules & Settings**. Creo runs about 40 parts per session, taking roughly 1–2 s
per part after a 5–10 s start. If Creo is already open and your license allows only one session, the
conversion fails cleanly and the app falls back to the sibling `.inf` or the limited scan. The conversion
was developed and tested with Creo Parametric 12.4.

When a folder has both `model.inf` and `model.prt`, only one is audited. That's the `.inf`, unless Creo
can convert the `.prt` and the `.prt` is newer (the `.inf` would then be out of date).

To make an `.inf` by hand in Creo, use **Tools > Model Information**. Creo writes `<model>.inf.N` to the
working directory.

## The 15 rules

| ID | Rule | Default severity |
|----|------|------------------|
| R01 | Default feature name (`EXTRUDE_1`, unnamed solid features) | Medium |
| R02 | Standalone `SKETCH` feature | Medium |
| R03 | `BLIND` (Variable) depth on a cut/hole instead of `THROUGH ALL` | High |
| R04 | Suppressed feature | High |
| R05 | Too many dimensions in one feature (> 6) | Medium |
| R06 | Unlearned feature type (not on the learned list, e.g. surface copy, replace surface, cosmetic thread) | High |
| R07 | Default datum name (`DTM1`, `A_1`, `PNT0`, `CSYS0`) | Low |
| R08 | Model doesn't start with the 3 default datum planes | High |
| R09 | No coordinate system | Medium |
| R10 | Wrong unit system (default `mmKs`) | High |
| R11 | No material assigned (`PTC_SYSTEM_MTRL_PROPS`) | Low |
| R12 | Sketch placed on a part surface instead of a datum plane | Low |
| R13 | Failed / incomplete / frozen feature | High |
| R14 | Too many parent references (> 4) | Low |
| R15 | Datum feature not on a layer | Low |

**Score** = 100 minus 10 (High), 5 (Medium) or 2 (Low) for each rule that is broken, counted once however
many features break it. A file passes when the score is at least 70 and
it has no High finding. You can change all of this in the **Rules & Settings** tab: turn rules on or
off, change severities and thresholds, and edit the learned-feature list. **Save settings** writes
`rules_config.json` next to the exe (or next to `app.py`). To give everyone the same rules, ship that
file next to the exe.

A feature that has no `NAME =` line in the `.inf` still has its Creo default name. The app infers that
name from references such as `Surf:F5(EXTRUDE_1)` when it can.

The parser was checked against hundreds of real Creo 12 model-info files. It handles:
- long parent/child lists that wrap onto several lines
- old-style `TYPE = ROUND - EDGE …` blocks
- `FIRST FEATURE`, `Mirrored HOLE`, pattern leaders (pattern dimensions don't count toward R05)
- cross sections and groups (ignored by R01/R06)
- family-table `GENERIC PART` models
- renamed dimensions such as `body_dia`
- `RELATIONS` sections, which never feed names, statuses or dimensions

For holes, R03 checks the hole's own depth, not the thread depth of a tapped hole.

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
creo_auditor/parser.py     .inf parser + .prt string scan
creo_auditor/creo_batch.py Creo detection + background .prt -> .inf conversion
creo_auditor/rules.py      15 rules + scoring
creo_auditor/report.py     Excel export (openpyxl)
creo_auditor/scanner.py    folder / single-file discovery, version and .inf/.prt matching
creo_auditor/config.py     defaults + rules_config.json
tests/                     unit tests + synthetic sample files
docs/                      example inputs, sample report, screenshots
run.bat                    run from source (creates .venv on first start)
build.bat                  build dist\CreoAuditor.exe
```

To also test the real Creo conversion, point the tests at a folder of `.prt` files:

```bat
set CREO_AUDITOR_TEST_PRT_DIR=C:\path\to\parts
.venv\Scripts\python -m unittest discover -s tests
```

## License

MIT. See [LICENSE](LICENSE).
