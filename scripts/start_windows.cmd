@echo off
rem Double-click to start PIAD Inspect (Windows, CPU). Same as: powershell -ExecutionPolicy Bypass -File scripts\start_windows.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_windows.ps1" %*
echo.
pause
