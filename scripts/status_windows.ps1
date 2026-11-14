# What is running: process ids, ports, readiness, active acquisition session.
#
#   powershell -ExecutionPolicy Bypass -File scripts\status_windows.ps1 [-Instance demo]
param([string]$Instance = "demo")
. "$PSScriptRoot\windows_env.ps1"
Assert-PiadVenv
& "$PSScriptRoot\demo_windows.ps1" status $Instance
exit $LASTEXITCODE
