# Download, verify and install the model weights into industrial-models\ (Windows wrapper of scripts\download_models.py).
#
#   powershell -ExecutionPolicy Bypass -File scripts\download_models_windows.ps1                 # from the GitHub Release
#   powershell -ExecutionPolicy Bypass -File scripts\download_models_windows.ps1 -FromDir <folder with the .zip archives>
#   powershell -ExecutionPolicy Bypass -File scripts\download_models_windows.ps1 -Bundle <folder with checkpoints\, pretrained\>
#   powershell -ExecutionPolicy Bypass -File scripts\download_models_windows.ps1 -Verify          # check only
#
# About 3.1 GB. Every archive and every file is checked against its SHA-256 (industrial-models\release_assets.json,
# industrial-models\MODEL_FILES.sha256); the trained checkpoints are made read-only. Safe to repeat; downloads resume.
param([string]$FromDir = "", [string]$Bundle = "", [string]$BaseUrl = "", [switch]$Verify, [switch]$KeepDownloads)
. "$PSScriptRoot\windows_env.ps1"
Assert-PiadVenv
$a = @((Join-Path $PSScriptRoot "download_models.py"))
if ($Verify) { $a += "--verify" }
if ($FromDir) { $a += @("--from-dir", $FromDir) }
if ($Bundle) { $a += @("--bundle", $Bundle) }
if ($BaseUrl) { $a += @("--base-url", $BaseUrl) }
if ($KeepDownloads) { $a += "--keep-downloads" }
& $VenvPython @a
if ($LASTEXITCODE -ne 0) { throw "model files: FAILED (exit code $LASTEXITCODE)" }
