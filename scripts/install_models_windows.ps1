# Install and verify the model weights in industrial-models\ (Windows wrapper of scripts\install_models.py).
#
#   powershell -ExecutionPolicy Bypass -File scripts\install_models_windows.ps1 -From <folder>   # the folder downloaded
#                       from Google Drive (or the folder holding the .zip file(s) Google Drive made of it)
#   powershell -ExecutionPolicy Bypass -File scripts\install_models_windows.ps1                  # files already in place
#   powershell -ExecutionPolicy Bypass -File scripts\install_models_windows.ps1 -Verify          # check only
#
# 34 files, about 3.1 GB. Every file is checked against industrial-models\MODEL_FILES.sha256; the trained checkpoints
# are made read-only. Safe to repeat.
param([string]$From = "", [switch]$Verify)
. "$PSScriptRoot\windows_env.ps1"
Assert-PiadVenv
$a = @((Join-Path $PSScriptRoot "install_models.py"))
if ($Verify) { $a += "--verify" }
if ($From) { $a += @("--from", $From) }
& $VenvPython @a
if ($LASTEXITCODE -ne 0) { throw "model files: FAILED (exit code $LASTEXITCODE)" }
