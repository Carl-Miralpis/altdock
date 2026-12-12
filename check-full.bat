@echo off
rem Same as check.bat but runs every test (and `doctor`).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1 -Full
pause
