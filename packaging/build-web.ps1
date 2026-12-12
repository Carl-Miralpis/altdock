# Run after build.ps1 and after uploading the full installer to your website / GitHub Release.
# Usage: packaging\build-web.ps1 -SetupUrl https://example.com/altdock-1.10.1-setup.exe [-CertThumbprint <thumbprint>]
param([Parameter(Mandatory)][string]$SetupUrl, [string]$CertThumbprint = "")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

$setup = Get-ChildItem release -File | Where-Object { $_.Name -match '^altdock-\d+\.\d+\.\d+-setup\.exe$' } |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $setup) { throw "Run packaging\build.ps1 first." }
$hash = (Get-FileHash $setup.FullName -Algorithm SHA256).Hash.ToLower()

$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 7\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup not found." }

& $iscc /Qp "/DSetupUrl=$SetupUrl" "/DSetupSha256=$hash" packaging\altdock-web.iss
if ($LASTEXITCODE -ne 0) { throw "ISCC failed." }
$web = "release\altdock-web-setup.exe"
if ($CertThumbprint) {
    & signtool sign /sha1 $CertThumbprint /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 $web
    if ($LASTEXITCODE -ne 0) { throw "Signing failed." }
}
Write-Host "Done: $web (downloads $($setup.Name), SHA-256 $hash)"
