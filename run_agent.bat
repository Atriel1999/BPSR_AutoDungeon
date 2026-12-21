@echo off
REM  Headless bot for the in-game AutoDungeon panel.
REM  This file is intentionally ASCII-only.
REM  cmd.exe reads a batch file byte by byte using the codepage
REM  that is active at the time. Calling "chcp" in the middle of a
REM  file that contains non-ASCII text desyncs the read position
REM  and corrupts every following line. So: no chcp, no Korean here.
REM  All messages are printed by Python instead.
REM  %~dp0 ends with a backslash, so "%~dp0" would make cmd read the
REM  closing quote as escaped. Appending a dot keeps the quoting sane.
cd /d "%~dp0."
title AutoDungeon
if exist "python\python.exe" (
    "python\python.exe" -m bpsr_runner.agent
) else (
    py -3.11 -m bpsr_runner.agent
)
echo.
pause
