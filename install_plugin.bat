@echo off
REM  Installs the AutoDungeon plugin into the game on this PC. ASCII-only on purpose (see run_agent.bat).
REM  Close the game first. Optional argument: the game folder.
cd /d "%~dp0."
if exist "python\python.exe" (
    "python\python.exe" -m bpsr_runner.install_plugin %*
) else (
    py -3.11 -m bpsr_runner.install_plugin %*
)
echo.
pause
