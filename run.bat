@echo off
REM ==========================================================================
REM  Creo Auditor - run from source (no exe needed)
REM  First start: creates .venv and installs customtkinter + openpyxl
REM  (needs internet once). Later starts open the app straight away.
REM ==========================================================================
setlocal
cd /d "%~dp0"

set "VPY=.venv\Scripts\python.exe"
if exist ".venv\deps-ok.txt" goto :start

if exist "%VPY%" goto :install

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
    echo [ERROR] Python 3.10 or newer was not found.
    echo         Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^)
    echo         or run:  winget install Python.Python.3.12
    pause
    exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" || (
    echo [ERROR] Python 3.10 or newer is needed.
    pause
    exit /b 1
)
echo Creating the virtual environment ^(first start only^)...
%PY% -m venv .venv || goto :fail

:install
echo Installing dependencies ^(first start only^)...
"%VPY%" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :fail
echo ok> ".venv\deps-ok.txt"

:start
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0app.py" %*
exit /b 0

:fail
echo.
echo [ERROR] Setup failed. Check your internet connection and try again.
pause
exit /b 1
