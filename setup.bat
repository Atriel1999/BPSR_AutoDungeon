@echo off
REM ------------------------------------------------------------
REM  AutoDungeon one-step setup for a new PC.
REM
REM    1. installs Python 3.11 if this PC does not have it
REM    2. installs the Python packages the bot needs
REM    3. installs the plugin into the game
REM
REM  Close the game before running this.
REM  Optional argument: the game folder (only if it is not found by itself).
REM
REM  ASCII-only on purpose (see run_agent.bat): everything after Python
REM  exists is printed by Python, in Korean.
REM ------------------------------------------------------------
setlocal
cd /d "%~dp0."
title AutoDungeon setup

REM  A package that already contains python\python.exe: install it into the shared folder
REM  (%LOCALAPPDATA%\BPSR_AutoDungeon), move what an old AutoDungeon had, and connect the games.
if exist "python\python.exe" (
    echo.
    "python\python.exe" -X utf8 -m bpsr_runner.install %*
    goto end
)

set "PYVER=3.11.9"
set "PYURL=https://www.python.org/ftp/python/%PYVER%/python-%PYVER%-amd64.exe"
set "PYSETUP=%TEMP%\python-%PYVER%-amd64.exe"
set "PY="

call :find_python
if defined PY goto have_python

echo.
echo [1/3] Python 3.11 was not found on this PC. Installing it now...
echo       (from python.org, for this Windows user only)
echo.

if exist "%PYSETUP%" del "%PYSETUP%" >nul 2>&1
where curl >nul 2>&1
if not errorlevel 1 curl -L --fail -o "%PYSETUP%" "%PYURL%"
if not exist "%PYSETUP%" powershell -NoProfile -ExecutionPolicy Bypass -Command "try { [Net.ServicePointManager]::SecurityProtocol = 'Tls12'; Invoke-WebRequest -Uri '%PYURL%' -OutFile '%PYSETUP%' } catch { exit 1 }"

if exist "%PYSETUP%" (
    echo       Running the Python installer. This takes a minute...
    "%PYSETUP%" /passive InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_pip=1
    del "%PYSETUP%" >nul 2>&1
) else (
    echo       Download failed. Trying winget instead...
    winget install -e --id Python.Python.3.11 --scope user --silent --accept-package-agreements --accept-source-agreements
)

call :find_python
if defined PY goto have_python

echo.
echo ------------------------------------------------------------
echo  Could not install Python 3.11 automatically.
echo  Install it by hand from https://www.python.org/downloads/release/python-3119/
echo  (Windows installer 64-bit, keep "py launcher" checked) and run this file again.
echo ------------------------------------------------------------
goto end

:have_python
echo.
echo Python: %PY%
"%PY%" -X utf8 -m bpsr_runner.setup_pc %*

:end
echo.
pause
endlocal
exit /b

REM --- sets PY to a working Python 3.11, or leaves it empty ---
:find_python
set "PY="
for /f "usebackq delims=" %%P in (`py -3.11 -c "import sys; print(sys.executable)" 2^>nul`) do set "PY=%%P"
if defined PY exit /b
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if defined PY exit /b
if exist "%ProgramFiles%\Python311\python.exe" set "PY=%ProgramFiles%\Python311\python.exe"
exit /b
