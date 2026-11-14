@echo off
rem Double-click to stop PIAD Inspect cleanly. Same as: powershell -ExecutionPolicy Bypass -File scripts\stop_windows.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop_windows.ps1" %*
echo.
pause
