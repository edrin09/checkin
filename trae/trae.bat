@echo off
rem Trae multi-account check-in / command-line login entry.
rem Uses the same interpreter as the scheduled task; falls back to python on PATH.
rem
rem Usage:
rem   trae.bat                          daily check-in (random delay, renew first)
rem   trae.bat --login                  add account via browser login
rem   trae.bat --login --timeout 1800    same, 30 min login window (default 5 min)
rem   trae.bat --refresh                rolling renew of near-expiry tokens only
rem   trae.bat --refresh <account>      force renew one account
rem   trae.bat --refresh --dry-run      show the renew plan, send nothing
rem   trae.bat --no-delay               check in immediately (verify / manual)
rem   trae.bat --no-renew               skip auto renew before check-in
rem   trae.bat --list                   list captured accounts
rem   trae.bat --watch 15               watch 15 minutes, capture new logins
rem   trae.bat --status-only            query status only, claim nothing
rem
rem ASCII-only on purpose: cmd re-reads a .bat by byte offset, so comments with
rem multi-byte characters make it resume mid-line and run the tail as a command.
rem Chinese prompts live in switch.py and the Python scripts.
chcp 65001 >nul
set PYTHONUTF8=1
set "PY=C:/uv/py3.14.8/Scripts/python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0checkin_trae.py" %*
exit /b %errorlevel%
