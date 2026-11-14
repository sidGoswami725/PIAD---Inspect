# Pre-start checks (Windows, CPU): packages (Windows lock files), configuration, registry and model checksums, dataset,
# demo folders, compute device (CPU), free RAM, ports, disk. Starts nothing, changes nothing.
#
#   powershell -ExecutionPolicy Bypass -File scripts\check_windows.ps1 [--quick] [-OriginalTiming]
#
# --quick          do not re-hash the 3 GB of checkpoints (faster)
# -OriginalTiming  check configs\app\default.yaml instead of the Windows CPU demo configuration (the one start uses)
param([switch]$OriginalTiming)
. "$PSScriptRoot\windows_env.ps1"
Assert-PiadVenv
$appConfig = if ($OriginalTiming) { "configs/app/default.yaml" } else { "configs/app/windows_cpu_demo.yaml" }
Write-Host "PIAD dataset: $(if ($env:PIAD_DATASET_ROOT) { $env:PIAD_DATASET_ROOT } else { 'not found (set PIAD_DATASET_ROOT)' })"
Write-Host "backend configuration: $appConfig"
& "$PSScriptRoot\demo_windows.ps1" check --app-config $appConfig @args
exit $LASTEXITCODE
