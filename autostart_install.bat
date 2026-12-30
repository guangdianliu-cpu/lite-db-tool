@echo off
rem Enable autostart: start Oracle DB Tool in the background after Windows logon.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0autostart.ps1" -Install
pause
