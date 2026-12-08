# One-time installation on Windows 11 (CPU only): Python environment, model files, demo images, checks.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1 [-Python <path to python.exe 3.10>]
#                                                                         [-Bundle <model bundle folder>] [-SkipModels]
#
# Steps (each can be repeated safely):
#   1. .venv with Python 3.10.11 (found with the py launcher, "py -3.10", unless -Python is given)
#   2. packages from the Windows lock files: requirements.lock.txt, requirements-windows-models.lock.txt (CPU-only
#      PyTorch 2.14.0+cpu; no CUDA packages), requirements-windows-service.lock.txt (hash-checked), then the
#      application itself (pip install -e . --no-deps)
#   3. model files copied from the model bundle and verified (scripts\import_models_windows.ps1)
#   4. demo folders rebuilt from the PIAD dataset (scripts\restore_demo_folders.py; the dataset is only read)
#   5. pre-start checks (scripts\check_windows.ps1 --quick)
# The assistant's Anthropic SDK is installed (hosted language model, used when ANTHROPIC_API_KEY is set in .env);
# the optional local Qwen language model and its packages are NOT installed.
param([string]$Python = "", [string]$Bundle = "", [switch]$SkipModels)
. "$PSScriptRoot\windows_env.ps1"
Set-Location -LiteralPath $ProjectRoot

function Invoke-Step([string]$Title, [scriptblock]$Body) {
    Write-Host "`n=== $Title" -ForegroundColor Cyan
    & $Body
    if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "step failed ($Title), exit code $LASTEXITCODE" }
}

# 1. Python 3.10
if (-not (Test-Path -LiteralPath $VenvPython)) {
    if (-not $Python) {
        $py = Get-Command py -ErrorAction SilentlyContinue
        if (-not $py) { throw "Python launcher 'py' not found. Install Python 3.10.11 (docs\WINDOWS_SETUP.md, section 2) or pass -Python <path>." }
        $Python = (& py -3.10 -c "import sys; print(sys.executable)" 2>$null)
        if (-not $Python) { throw "Python 3.10 not found (py -3.10). Install Python 3.10.11 (docs\WINDOWS_SETUP.md, section 2) or pass -Python <path>." }
    }
    $ver = (& $Python -c "import sys; print('.'.join(map(str, sys.version_info[:3])))")
    if ($ver -notlike "3.10.*") { throw "Python 3.10 is required (found $ver at $Python)." }
    if ($ver -ne "3.10.11") { Write-Warning "Python $ver found; the Windows deployment was tested with 3.10.11." }
    Invoke-Step "creating .venv with Python $ver ($Python)" { & $Python -m venv (Join-Path $ProjectRoot ".venv") }
} else {
    Write-Host "using the existing environment: $VenvPython ($(& $VenvPython --version))"
}

Invoke-Step "pip 25.1.1" { & $VenvPython -m pip install --disable-pip-version-check -q pip==25.1.1 }
Invoke-Step "base packages (requirements.lock.txt)" {
    & $VenvPython -m pip install --disable-pip-version-check -r requirements.lock.txt }
Invoke-Step "model packages, CPU-only PyTorch (requirements-windows-models.lock.txt; about 1 GB download)" {
    & $VenvPython -m pip install --disable-pip-version-check -c requirements.lock.txt -r requirements-windows-models.lock.txt }
Invoke-Step "service packages (requirements-windows-service.lock.txt, hash-checked)" {
    & $VenvPython -m pip install --disable-pip-version-check --require-hashes --no-deps -r requirements-windows-service.lock.txt }
Invoke-Step "assistant language-model client, Anthropic SDK (requirements-windows-assistant.lock.txt, hash-checked)" {
    & $VenvPython -m pip install --disable-pip-version-check --require-hashes --no-deps -r requirements-windows-assistant.lock.txt }
Invoke-Step "the application (pip install -e . --no-deps)" {
    & $VenvPython -m pip install --disable-pip-version-check -q -e . --no-deps }
Invoke-Step "pip check" { & $VenvPython -m pip check }
Invoke-Step "PyTorch" { & $VenvPython -c "import torch; print('torch', torch.__version__, '| CUDA available:', torch.cuda.is_available(), '| CPU threads:', torch.get_num_threads())" }

# 3. models
if (-not $SkipModels) {
    Invoke-Step "model files" {
        if ($Bundle) { & "$PSScriptRoot\import_models_windows.ps1" -Bundle $Bundle } else { & "$PSScriptRoot\import_models_windows.ps1" } }
}

# 4. demo folders
if (-not $env:PIAD_DATASET_ROOT) {
    Write-Warning "PIAD dataset not found. Set it, for example: `$env:PIAD_DATASET_ROOT = 'D:\data\PIAD_dataset'  (the folder that contains Real and Sim), then run this script again."
} else {
    Invoke-Step "demo folders from the PIAD dataset ($env:PIAD_DATASET_ROOT)" { & $VenvPython scripts\restore_demo_folders.py }
}

# 5. checks
Invoke-Step "pre-start checks" { & "$PSScriptRoot\check_windows.ps1" --quick }
Write-Host "`nInstallation finished. Start the application with:  powershell -ExecutionPolicy Bypass -File scripts\start_windows.ps1" -ForegroundColor Green
