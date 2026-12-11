# Start the complete application on this PC (Windows, CPU inference): the cloud PatchCore service (port 8001, all 30
# categories), then the backend with the EfficientAD-S edge model and the dashboard (port 8000). Waits until both are
# ready, then opens the dashboard in the browser.
#
# The assistant is rule-based (no language model, API key or internet).
#
#   powershell -ExecutionPolicy Bypass -File scripts\start_windows.ps1 [-Instance demo] [-NoBrowser] [-Quick] [-OriginalTiming]
#
# -Instance        name of the database / file store under data\app\<instance>\ (default demo; a new name starts empty)
# -NoBrowser       do not open the dashboard
# -Quick           skip re-hashing the checkpoints in the pre-start checks
# -OriginalTiming  use the original configuration (configs\app\default.yaml: 1000 ms deadline, 500 ms cloud wait,
#                  only Sim/CL/Parts and Real/IL/11Filter).
#                  Default on Windows: configs\app\windows_cpu_demo.yaml (5000 ms deadline, 2500 ms cloud wait, all 30
#                  categories; docs\WINDOWS_SETUP.md, 16).
# The services keep running after this window closes. Stop them with scripts\stop_windows.ps1.
param([string]$Instance = "demo", [switch]$NoBrowser, [switch]$Quick, [switch]$OriginalTiming)
. "$PSScriptRoot\windows_env.ps1"
Assert-PiadVenv
$appConfig = if ($OriginalTiming) { "configs/app/default.yaml" } else { "configs/app/windows_cpu_demo.yaml" }
$opsArgs = @("up", $Instance, "--app-config", $appConfig)
if ($Quick) { $opsArgs += "--quick" }

Write-Host "Starting PIAD Inspect (CPU inference; configuration $appConfig; loading 30 PatchCore categories takes a few minutes) ..."
& "$PSScriptRoot\demo_windows.ps1" @opsArgs
$code = $LASTEXITCODE
if ($code -eq 0 -and -not $NoBrowser) { Start-Process "http://127.0.0.1:8000/app/" }
exit $code
