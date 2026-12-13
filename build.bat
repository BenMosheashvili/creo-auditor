@echo off
REM ==========================================================================
REM  Creo Auditor - build a single standalone .exe with PyInstaller
REM  Output: dist\CreoAuditor.exe   (runs fully offline, no Python needed)
REM
REM  Offline build: put the wheels for customtkinter, openpyxl, pyinstaller
REM  (and their dependencies) in a "wheels" folder next to this script:
REM      pip download -d wheels customtkinter openpyxl pyinstaller
REM ==========================================================================
setlocal
cd /d "%~dp0"

set "VPY=.venv\Scripts\python.exe"
if exist "%VPY%" goto :have_venv

REM ---- find a real Python (the WindowsApps "python" stub does not count) ----
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*") do (
        if exist "%%~D\python.exe" set "PY="%%~D\python.exe""
    )
)
if not defined PY (
    echo [ERROR] Python 3.9+ not found. Install it from python.org or:
    echo         winget install Python.Python.3.12
    exit /b 1
)
echo [1/4] Creating virtual environment with %PY% ...
%PY% -m venv .venv || goto :fail

:have_venv

echo [2/4] Installing dependencies...
if exist "wheels" (
    "%VPY%" -m pip install --no-index --find-links wheels -r requirements.txt pyinstaller || goto :fail
) else (
    "%VPY%" -m pip install --upgrade pip >nul
    "%VPY%" -m pip install -r requirements.txt pyinstaller || goto :fail
)

echo [3/4] Running self-test on sample files...
"%VPY%" -m unittest discover -s tests -v || goto :fail

echo [4/4] Building CreoAuditor.exe...
if exist build rmdir /s /q build
if exist dist\CreoAuditor.exe del /q dist\CreoAuditor.exe
"%VPY%" -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name CreoAuditor ^
    --icon assets\icon.ico ^
    --add-data "assets\icon.ico;assets" ^
    --collect-data customtkinter ^
    --hidden-import openpyxl.cell._writer ^
    app.py || goto :fail

echo.
echo ==========================================================================
echo  Done:  %~dp0dist\CreoAuditor.exe
echo  Optional: copy rules_config.json next to the exe to ship custom rules.
echo ==========================================================================
exit /b 0

:fail
echo.
echo [ERROR] Build failed.
exit /b 1
