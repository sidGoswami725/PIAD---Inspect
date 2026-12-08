# Windows equivalent of scripts/import_models.sh: install the 34 model files from a model bundle into models\.
#
#   powershell -ExecutionPolicy Bypass -File scripts\import_models_windows.ps1 [-Bundle <folder>] [-VerifyOnly]
#
# -Bundle      the bundle folder (contains models\checkpoints and models\pretrained). Default: detected next to this
#              release folder (..\industrial-visual-inspection-models\industrial-visual-inspection-models).
# -VerifyOnly  only check the installed files (SHA-256 and read-only flag); copy nothing.
#
# Every file listed in models\MODEL_FILES.sha256 is COPIED (the bundle is only read, never changed), its SHA-256 is
# verified, and the trained checkpoints are made read-only (the model registry refuses writable checkpoint files).
# Files already present with the right SHA-256 are left alone.
param([string]$Bundle = "", [switch]$VerifyOnly)
. "$PSScriptRoot\windows_env.ps1"

$Manifest = Join-Path $ProjectRoot "models\MODEL_FILES.sha256"
$entries = Get-Content -LiteralPath $Manifest | Where-Object { $_.Trim() } | ForEach-Object {
    $sha, $rel = $_ -split "\s+", 2
    [pscustomobject]@{ Sha = $sha.ToLower(); Rel = $rel.Trim(); Path = Join-Path $ProjectRoot ($rel.Trim() -replace "/", "\") }
}

function Get-Sha([string]$p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower() }

$needCopy = @($entries | Where-Object { -not (Test-Path -LiteralPath $_.Path) -or ((Get-Sha $_.Path) -ne $_.Sha) })
if (-not $VerifyOnly -and $needCopy.Count -eq 0) {
    Write-Host "all $($entries.Count) model files are already installed with the right SHA-256; no bundle needed"
} elseif (-not $VerifyOnly) {
    if (-not $Bundle) { $Bundle = Get-PiadModelBundle }
    if (-not $Bundle -or -not (Test-Path -LiteralPath $Bundle)) {
        throw "$($needCopy.Count) model file(s) missing or different, and no model bundle was found; pass -Bundle <folder that contains models\checkpoints>"
    }
    $Bundle = (Resolve-Path -LiteralPath $Bundle).Path
    Write-Host "model bundle: $Bundle"
    $copied = 0; $skipped = 0; $missing = 0
    foreach ($e in $entries) {
        if ((Test-Path -LiteralPath $e.Path) -and ((Get-Sha $e.Path) -eq $e.Sha)) { $skipped++; continue }
        $src = Join-Path $Bundle ($e.Rel -replace "/", "\")
        if (-not (Test-Path -LiteralPath $src)) { Write-Warning "MISSING in bundle: $($e.Rel)"; $missing++; continue }
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $e.Path) | Out-Null
        if (Test-Path -LiteralPath $e.Path) {           # a wrong copy from an earlier attempt: replace it
            (Get-Item -LiteralPath $e.Path).IsReadOnly = $false
            Remove-Item -LiteralPath $e.Path -Force
        }
        Copy-Item -LiteralPath $src -Destination $e.Path
        (Get-Item -LiteralPath $e.Path).IsReadOnly = $false   # the copy's own flag; set again below for checkpoints
        $copied++
    }
    Write-Host "installed $copied files, $skipped already present, $missing missing; verifying SHA-256 ..."
}

$bad = @()
foreach ($e in $entries) {
    if (-not (Test-Path -LiteralPath $e.Path)) { $bad += "missing: $($e.Rel)"; continue }
    if ((Get-Sha $e.Path) -ne $e.Sha) { $bad += "SHA-256 differs: $($e.Rel)"; continue }
    if ($e.Rel -like "models/checkpoints/*") {
        $item = Get-Item -LiteralPath $e.Path
        if (-not $item.IsReadOnly) {
            if ($VerifyOnly) { $bad += "writable (must be read-only): $($e.Rel)" } else { $item.IsReadOnly = $true }
        }
    }
}
if ($bad.Count) {
    $bad | ForEach-Object { Write-Host "FAIL $_" -ForegroundColor Red }
    throw "FAILED: $($bad.Count) model file problem(s) (see above)"
}
Write-Host "OK: all $($entries.Count) model files present and verified; checkpoints are read-only." -ForegroundColor Green
