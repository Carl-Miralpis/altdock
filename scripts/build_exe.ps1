# Builds a single-file Windows executable with PyInstaller and creates shortcuts for it.
#   powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1            # no console window
#   powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1 -Console    # keeps a console
# Result: dist\altdock.exe and dist\altdock.exe.sha256. It is NOT code-signed, so Windows
# SmartScreen or antivirus may warn about it; that is normal for unsigned PyInstaller apps.
param([switch]$Console)
$ErrorActionPreference = "Stop"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

$py = ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
$exe = Join-Path $root "dist\altdock.exe"

# Windows will not let a running program be deleted or replaced, so an altdock.exe that is still
# open (for example started from the Desktop shortcut) makes the build fail with "Access is denied".
function Get-RunningAltdock {
    @(Get-Process -Name altdock -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe })
}

if (Test-Path $exe) {
    if ((Get-RunningAltdock).Count -gt 0) {
        Write-Host "altdock.exe is running. Asking it to quit (this also closes the Roblox clients it started)..."
        & $exe quit | Out-Null
        for ($i = 0; $i -lt 15 -and (Get-RunningAltdock).Count -gt 0; $i++) { Start-Sleep -Seconds 1 }
        if ((Get-RunningAltdock).Count -gt 0) {
            throw "altdock.exe is still running. Close it first (use Quit in the altdock window, or end 'altdock.exe' in Task Manager > Details), then run this again."
        }
    }
    # Antivirus or File Explorer can hold the old exe for a moment, so try a few times.
    $removed = $false
    for ($i = 0; $i -lt 8 -and -not $removed; $i++) {
        try { Remove-Item -LiteralPath $exe -Force -ErrorAction Stop; $removed = $true }
        catch { Start-Sleep -Seconds 1 }
    }
    if (-not $removed) {
        throw "Could not delete $exe (Access is denied). Something is holding it: close any File Explorer window showing the dist folder, wait a few seconds (antivirus may be scanning it) or add this folder to your antivirus exclusions, then run this again."
    }
}

# A leftover __pycache__ would be bundled (with this PC's paths inside), so remove it first.
$env:PYTHONDONTWRITEBYTECODE = "1"
Remove-Item (Join-Path $root "src\altdock\web\__pycache__") -Recurse -Force -ErrorAction SilentlyContinue

& $py -m pip install --quiet --upgrade pip pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Could not install PyInstaller." }

$mode = "--noconsole"
if ($Console) { $mode = "--console" }
& $py -m PyInstaller --noconfirm --clean --log-level WARN --onefile --noupx $mode --name altdock `
    --icon "assets\altdock.ico" `
    --paths src `
    --add-data "src\altdock\web;altdock\web" `
    --hidden-import altdock.web `
    src\altdock\__main__.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

if (-not (Test-Path $exe)) { throw "Build failed: $exe was not created." }
$hash = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
"$hash  altdock.exe" | Out-File -Encoding ascii "$exe.sha256"
Write-Host "Built $exe"
Write-Host "SHA-256: $hash"

& "$PSScriptRoot\make_shortcut.ps1" -Target exe
