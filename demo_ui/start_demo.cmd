@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" -X utf8 -B demo_ui\app.py --port 8790
pause
