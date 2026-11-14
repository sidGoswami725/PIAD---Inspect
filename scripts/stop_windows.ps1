# Stop the application cleanly: the backend first (an active acquisition session is drained: every image already taken
# gets its decision and one simulated actuator command), then the cloud PatchCore service. Prints the result
# ("backend_exit", "undecided_inspections": 0 = clean stop).
#
#   powershell -ExecutionPolicy Bypass -File scripts\stop_windows.ps1 [-Instance demo]
param([string]$Instance = "demo")
. "$PSScriptRoot\windows_env.ps1"
Assert-PiadVenv
& "$PSScriptRoot\demo_windows.ps1" down $Instance
exit $LASTEXITCODE
