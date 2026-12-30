@echo off
rem Disable autostart (a running service keeps running; use stop.bat to stop it).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0autostart.ps1" -Uninstall
pause
