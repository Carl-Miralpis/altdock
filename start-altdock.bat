@echo off
rem Opens the altdock window. Keep this console open while you play; closing it stops altdock.
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python -m altdock ui
pause
