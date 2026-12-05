@echo off
rem WorkBuddy multi-account check-in / login-state capture entry.
rem Uses the same interpreter as the scheduled task; falls back to python on PATH.
rem
rem Usage:
rem   workbuddy.bat              daily check-in (random delay)
rem   workbuddy.bat --no-delay   check in immediately (verify / manual)
rem   workbuddy.bat --list       list captured accounts
rem   workbuddy.bat --refresh    renew tokens of all accounts now
rem   workbuddy.bat --watch 15   watch 15 minutes, capture accounts logged in meanwhile
rem
rem ASCII-only on purpose: cmd re-reads a .bat by byte offset, so comments with
rem multi-byte characters make it resume mid-line and run the tail as a command.
rem Chinese prompts live in switch.py and the Python scripts.
chcp 65001 >nul
set PYTHONUTF8=1
set "PY=C:/uv/py3.14.8/Scripts/python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0checkin_workbuddy.py" %*
exit /b %errorlevel%
