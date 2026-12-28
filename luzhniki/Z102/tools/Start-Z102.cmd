@echo off
setlocal
powershell.exe -NoLogo -NoProfile -File "%~dp0Connect-Z102.ps1" %*
echo.
pause
