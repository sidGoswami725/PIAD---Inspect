# Windows equivalent of scripts/demo.sh: the operator tool (python -m piad_ec.ops) with the Windows CPU settings of
# scripts\windows_env.ps1. Same commands and options as on Linux (docs/RUN_SYSTEM.md, docs/WINDOWS_SETUP.md):
#
#   .\scripts\demo_windows.ps1 check [--quick]
#   .\scripts\demo_windows.ps1 up [demo] [--quick] [--port 8000 --cloud-port 8001]
#   .\scripts\demo_windows.ps1 status [demo]
#   .\scripts\demo_windows.ps1 present [demo] [--filter] [--interval-ms 1500]
#   .\scripts\demo_windows.ps1 cloud-stop [demo]  /  cloud-start [demo]
#   .\scripts\demo_windows.ps1 down [demo]
#   .\scripts\demo_windows.ps1 validate-session demo <session-id>
#   .\scripts\demo_windows.ps1 reset demo --confirm demo
#
# If PowerShell refuses to run scripts: powershell -ExecutionPolicy Bypass -File scripts\demo_windows.ps1 <command> ...
. "$PSScriptRoot\windows_env.ps1"
Assert-PiadVenv
Set-Location -LiteralPath $ProjectRoot
& $VenvPython -m piad_ec.ops @args
exit $LASTEXITCODE
