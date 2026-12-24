# Run every offline check: lint + all tests.
# Usage (from anywhere):  powershell -File backend/scripts/check.ps1
# No network, no API keys: LLM keys are blanked for this process only
# (the test suite also blanks them itself, see conftest.py).

$ErrorActionPreference = "Stop"
$backend = Split-Path -Parent $PSScriptRoot
$python = Join-Path $backend ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Error "No virtualenv at $python. Create it: py -3.13 -m venv backend\.venv; then install requirements-dev.txt"
}

Push-Location $backend
try {
    $env:LLM_API_KEY = ""
    $env:LLM_FALLBACK_API_KEY = ""
    Write-Host "== Lint (ruff) ==" -ForegroundColor Cyan
    & $python -m ruff check .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "== Tests (pytest) ==" -ForegroundColor Cyan
    & $python -m pytest @args
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
