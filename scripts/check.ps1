# The whole routine in one command: venv, install, format, lint, types, tests.
#   powershell -ExecutionPolicy Bypass -File scripts\check.ps1          # ~20 smoke tests, short output
#   powershell -ExecutionPolicy Bypass -File scripts\check.ps1 -Full    # every test, plus `doctor`
# Each step prints one line; the full output appears only for a step that fails.
param([switch]$Full)
$ErrorActionPreference = "Stop"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
Set-Location (Split-Path $PSScriptRoot -Parent)

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "== creating .venv"
    python -m venv .venv
}
$py = ".venv\Scripts\python.exe"   # the venv's Python directly: no activation needed

function Step($title, [string[]]$arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"      # native tools write progress to stderr
    $output = & $py @arguments 2>&1
    $code = $LASTEXITCODE
    $ErrorActionPreference = $previous
    $lines = @($output | ForEach-Object { "$_" } | Where-Object { $_.Trim() })
    if ($code -ne 0) {
        Write-Host "== ${title}: FAILED" -ForegroundColor Red
        $lines | ForEach-Object { Write-Host $_ }
        throw "FAILED: $title"
    }
    $last = ""
    if ($lines.Count -gt 0) { $last = $lines[-1] }
    Write-Host ("== {0}: ok   {1}" -f $title, $last) -ForegroundColor Green
}

Step "install"     @("-m", "pip", "install", "--quiet", "-e", ".[dev]")
Step "ruff format" @("-m", "ruff", "format", "--quiet", ".")
Step "ruff check"  @("-m", "ruff", "check", "--fix", "--quiet", ".")
Step "mypy"        @("-m", "mypy")
if ($Full) {
    Step "pytest (all)" @("-m", "pytest", "-q", "-rfE", "--no-header", "-p", "no:cacheprovider")
    Step "doctor"       @("-m", "altdock", "doctor")
} else {
    Step "pytest (smoke)" @("-m", "pytest", "-m", "smoke", "-q", "-rfE", "--no-header", "-p", "no:cacheprovider")
}
Write-Host "`nAll checks passed." -ForegroundColor Green
