@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYEXE=python"
if exist ".venv\Scripts\python.exe" set "PYEXE=.venv\Scripts\python.exe"
"%PYEXE%" -B tools\check_local.py
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
