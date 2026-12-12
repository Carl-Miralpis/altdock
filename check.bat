@echo off
rem Runs the full routine: venv, install, format, lint, types, tests, doctor.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1
pause
