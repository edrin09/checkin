@echo off
rem checkin installer entry. ASCII-only on purpose: cmd re-reads a .bat by byte offset,
rem so multi-byte comments make it resume mid-line. Chinese messages live in install.ps1.
rem
rem Usage:
rem   install.bat                  check environment + install deps + create .env
rem   install.bat -Check           check only, change nothing
rem   install.bat -DryRun          print the plan, do nothing
rem   install.bat -RegisterTasks   also register the 4 check-in tasks + 1 mail task
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "RC=%errorlevel%"
if "%~1"=="" pause
exit /b %RC%
