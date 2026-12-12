@echo off
rem Creates an "altdock" shortcut (Desktop + Start menu) that opens the app without a console
rem window, and removes the old "Quit altdock" shortcut if you have one. Uses dist\altdock.exe if you built it, otherwise the venv.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1
pause
