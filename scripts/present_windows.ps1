# The demonstration sequence on pre-recorded PIAD images (scripts/demo.sh present on Linux), with the Windows CPU image
# interval of 3000 ms (each image takes 1.5-3 s on the CPU; a shorter interval only queues images). The application must
# be running (scripts\start_windows.ps1). Press Enter before each step:
#   A  Parts line: 36 images; confident ones decided by EfficientAD-S, uncertain ones escalated to PatchCore
#   B  (only with -Filter) the EXPERIMENTAL Filter lighting limitation
#   C  genuine cloud outage: the PatchCore service is stopped, the line runs again (uncertain -> REVIEW)
#   D  the PatchCore service is restarted (about 2 minutes on the CPU)
#
#   powershell -ExecutionPolicy Bypass -File scripts\present_windows.ps1 [-Instance demo] [-Filter] [-IntervalMs 3000]
param([string]$Instance = "demo", [switch]$Filter, [int]$IntervalMs = 3000)
. "$PSScriptRoot\windows_env.ps1"
Assert-PiadVenv
$opsArgs = @("present", $Instance, "--interval-ms", "$IntervalMs", "--outage-interval-ms", "$IntervalMs")
if ($Filter) { $opsArgs += "--filter" }
& "$PSScriptRoot\demo_windows.ps1" @opsArgs
exit $LASTEXITCODE
