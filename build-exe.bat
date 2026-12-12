@echo off
rem Builds dist\altdock.exe (no console window) and creates Desktop / Start-menu shortcuts for it.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_exe.ps1
pause
