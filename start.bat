@echo off
rem Start Oracle DB Tool in the background (no window) and open the browser.
rem If it is already running, only the browser is opened. Log: logs\oracledb-tool.log
rem Keep this file ASCII-only: cmd mis-parses UTF-8 text in batch files.
cd /d "%~dp0"
start "" pythonw.exe "%~dp0run.py" %*
