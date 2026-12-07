@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-stealler.ps1" %*
exit /b %ERRORLEVEL%
