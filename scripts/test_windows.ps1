# Verification on Windows (CPU). Stop the application first (scripts\stop_windows.ps1): the real-model tests load the
# models themselves.
#
#   powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1                 automated tests (pytest; mock-model
#                                                                                      tests + real files, no inference)
#   powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1 -RealModels     also the tests marked for the real
#                                                                                      models (PIAD_GPU_TESTS=1; on CPU)
#   powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1 -Models         real-model verification on the CPU:
#                                                                                      scores vs stored scores, all 30
#                                                                                      PatchCore categories, latency, RAM
#   powershell -ExecutionPolicy Bypass -File scripts\test_windows.ps1 -Pipeline       end-to-end pipeline with the real
#                                                                                      models (starts/stops the stack
#                                                                                      itself; about 30 minutes)
# Extra arguments are passed to pytest (for example -k upload).
param([switch]$RealModels, [switch]$Models, [switch]$Pipeline)
. "$PSScriptRoot\windows_env.ps1"
Assert-PiadVenv
Set-Location -LiteralPath $ProjectRoot
if ($Models) {
    & $VenvPython -W ignore scripts\verify_models_windows.py
    exit $LASTEXITCODE
}
if ($Pipeline) {
    & $VenvPython -W ignore scripts\verify_pipeline_windows.py
    exit $LASTEXITCODE
}
if ($RealModels) { $env:PIAD_GPU_TESTS = "1" }     # name kept from Linux: "tests with the real models" (here on CPU)
& $VenvPython -m pytest @args
exit $LASTEXITCODE
