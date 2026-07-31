@echo off
REM Windows
cd /d "%~dp0"
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
pip install -q -r requirements.txt
python -m playwright install chromium
python -m app.server
pause
