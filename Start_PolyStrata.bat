@echo off
setlocal DisableDelayedExpansion
title PolyStrata Companion Kit v1.1.0
cd /d "%~dp0" || exit /b 1
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" auto %*
set "rc=%errorlevel%"
if not "%rc%"=="0" if /I not "%~1"=="--check-only" pause
exit /b %rc%
