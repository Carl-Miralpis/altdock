# Usage:  powershell -ExecutionPolicy Bypass -File packaging\build.ps1 [-CertThumbprint <thumbprint>]
param([string]$CertThumbprint = "")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed (exit $LASTEXITCODE)." }
}
function Set-Signature([string]$File) {
    if ($CertThumbprint) {
        Invoke-Checked "signtool" @("sign", "/sha1", $CertThumbprint, "/fd", "SHA256",
            "/tr", "http://timestamp.digicert.com", "/td", "SHA256", $File)
    }
}

$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 7\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup not found. Install it: winget install JRSoftware.InnoSetup" }

foreach ($dir in "build", "dist", "release", ".venv-build") {
    if (Test-Path $dir) { Remove-Item $dir -Recurse -Force }
}
Invoke-Checked "py" @("-3.13", "-m", "venv", ".venv-build")
$py = ".venv-build\Scripts\python.exe"
Invoke-Checked $py @("-m", "pip", "install", "--quiet", "--upgrade", "pip")
Invoke-Checked $py @("-m", "pip", "install", "--quiet", "-e", ".[dev]", "pyinstaller==6.22.3")
Invoke-Checked $py @("-m", "pytest", "-m", "smoke", "-q")

$version = & $py packaging\make_version_info.py
if ($LASTEXITCODE -ne 0) { throw "Could not read the version." }
Invoke-Checked $py @("-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN", "packaging\altdock.spec")

# Refuse to ship caches, local data or secrets.
$bad = Get-ChildItem dist\altdock -Recurse -File -Include *.pyc, *.env, *.db, *.log, *.lock, *.cookie
if ($bad) { throw "Unwanted files in the build: $($bad.FullName -join ', ')" }

Set-Signature "dist\altdock\altdock.exe"
Invoke-Checked $iscc @("/Qp", "/DAppVersion=$version", "packaging\altdock.iss")
$setup = "release\altdock-$version-setup.exe"
Set-Signature $setup
$hash = (Get-FileHash $setup -Algorithm SHA256).Hash.ToLower()
"$hash  altdock-$version-setup.exe" | Out-File -Encoding ascii "$setup.sha256"
Write-Host "Done: $setup`nSHA-256: $hash"
