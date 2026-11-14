# Shared settings for the Windows PowerShell scripts (dot-sourced: . "$PSScriptRoot\windows_env.ps1").
# Native Windows 11, CPU-only deployment (docs/WINDOWS_SETUP.md). The Linux scripts (*.sh) are not used on Windows.
#
# Sets, for the current PowerShell session only (nothing is written to the registry or the user profile):
#   $ProjectRoot   the release folder (the parent of this scripts folder), wherever it is placed
#   $VenvPython    .venv\Scripts\python.exe inside the release folder
#   PYTHONUTF8=1           Python reads/writes text as UTF-8 (Windows' default code page is not UTF-8)
#   HF_HUB_OFFLINE=1       nothing is downloaded implicitly (as scripts/demo.sh does on Linux)
#   PIAD_EDGE_DEVICE=cpu   EfficientAD-S edge model on the CPU   (configs/app/default.yaml says cuda; env overrides)
#   PIAD_INFER_DEVICE=cpu  PatchCore cloud service on the CPU    (configs/inference_service/cloud.yaml says cuda)
#   PIAD_DATASET_ROOT      the PIAD dataset folder, detected below if not already set
# A value you set yourself before running a script (for example $env:PIAD_DATASET_ROOT) is kept.

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

$env:PYTHONUTF8 = "1"
$env:HF_HUB_OFFLINE = "1"
if (-not $env:PIAD_EDGE_DEVICE) { $env:PIAD_EDGE_DEVICE = "cpu" }
if (-not $env:PIAD_INFER_DEVICE) { $env:PIAD_INFER_DEVICE = "cpu" }

function Test-PiadDatasetRoot([string]$Path) {
    return ($Path -and (Test-Path -LiteralPath (Join-Path $Path "Real") -PathType Container) -and
            (Test-Path -LiteralPath (Join-Path $Path "Sim") -PathType Container))
}

if (-not $env:PIAD_DATASET_ROOT) {
    # Default location of the release (data\PIAD_dataset), then the folder layout of the transferred working directory:
    # <work>\PIAD_dataset\PIAD_dataset\{Real,Sim} next to <work>\industrial-visual-inspection-release.
    $parent = Split-Path -Parent $ProjectRoot
    foreach ($c in @((Join-Path $ProjectRoot "data\PIAD_dataset"),
                     (Join-Path $parent "PIAD_dataset\PIAD_dataset"),
                     (Join-Path $parent "PIAD_dataset"))) {
        if (Test-PiadDatasetRoot $c) { $env:PIAD_DATASET_ROOT = (Resolve-Path -LiteralPath $c).Path; break }
    }
}

function Get-PiadModelBundle {
    # The model bundle folder (contains models\checkpoints and models\pretrained). Transferred layout:
    # <work>\industrial-visual-inspection-models\industrial-visual-inspection-models\models\...
    $parent = Split-Path -Parent $ProjectRoot
    foreach ($c in @((Join-Path $parent "industrial-visual-inspection-models\industrial-visual-inspection-models"),
                     (Join-Path $parent "industrial-visual-inspection-models"))) {
        if (Test-Path -LiteralPath (Join-Path $c "models\checkpoints") -PathType Container) { return (Resolve-Path -LiteralPath $c).Path }
    }
    return $null
}

function Assert-PiadVenv {
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        throw "Python environment not found: $VenvPython. Run scripts\install_windows.ps1 first (docs\WINDOWS_SETUP.md)."
    }
}
