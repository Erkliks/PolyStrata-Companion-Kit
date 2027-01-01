@echo off
setlocal
set "PY=python"
if exist "%~dp0..\.companion-env\Scripts\python.exe" set "PY=%~dp0..\.companion-env\Scripts\python.exe"
"%PY%" -c "import requests,PIL.Image,pypdfium2" >nul 2>nul
if errorlevel 1 call :setup
if errorlevel 1 goto failed
"%PY%" "%~dp0start_agent.py" %*
if errorlevel 1 goto failed
exit /b 0
:setup
set "PY=%~dp0.agent-venv\Scripts\python.exe"
if not exist "%PY%" python -m venv "%~dp0.agent-venv"
if not exist "%PY%" exit /b 1
"%PY%" -m pip install "requests>=2.31,<3" pillow "pypdfium2>=5,<6"
exit /b %errorlevel%
:failed
echo Check Python 3.10+, requests, and the server settings above.
pause
exit /b 1
