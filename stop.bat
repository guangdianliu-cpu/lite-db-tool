@echo off
rem Stop the background Oracle DB Tool service (autostart setting is kept).
cd /d "%~dp0"
python "%~dp0run.py" --stop %*
timeout /t 3 >nul
