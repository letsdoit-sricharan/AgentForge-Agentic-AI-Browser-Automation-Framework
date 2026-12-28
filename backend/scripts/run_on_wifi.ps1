# Run AgentForge on this PC so a phone on the same Wi-Fi can use it.
#
#   powershell -ExecutionPolicy Bypass -File backend\scripts\run_on_wifi.ps1
#
# The backend listens on this PC only (127.0.0.1:8000). The phone reaches
# the built app on port 3000, which forwards /api to the backend. Anyone on
# the same Wi-Fi can open the sign-in page, but nothing works without an
# access token (python -m app.cli users add <name>).
#
# The database is the SQLite file backend\agentforge.db unless -UseEnvDatabase
# is given (then DATABASE_URL from backend\.env, e.g. PostgreSQL, must be up).
# Ctrl+C stops both the app and the backend.

param(
    [switch]$UseEnvDatabase,
    [switch]$SkipBuild
)

$ErrorActionPreference = 'Stop'
$backend = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path (Split-Path -Parent $backend) 'frontend'
$python = Join-Path $backend '.venv\Scripts\python.exe'

if (-not (Test-Path $python)) { throw "No virtual environment at $python. Create it first (see README)." }
if (-not $UseEnvDatabase) {
    # Only for the processes started here; backend\.env is not changed.
    $env:DATABASE_URL = 'sqlite:///./agentforge.db'
}

Push-Location $backend
try {
    Write-Host 'Updating the database...'
    & $python -m app.cli migrate
    if ($LASTEXITCODE -ne 0) { throw 'The database migration failed.' }
} finally { Pop-Location }

if (-not $SkipBuild) {
    Write-Host 'Building the app...'
    Push-Location $frontend
    try {
        npm run build
        if ($LASTEXITCODE -ne 0) { throw 'The frontend build failed.' }
    } finally { Pop-Location }
}

$api = Start-Process -FilePath $python -WorkingDirectory $backend -PassThru -NoNewWindow `
    -ArgumentList '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'

$ips = Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias 'Wi-Fi*' -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike '169.254*' } | ForEach-Object { $_.IPAddress }
Write-Host ''
if ($ips) {
    foreach ($ip in $ips) { Write-Host "On your phone (same Wi-Fi), open:  http://${ip}:3000" -ForegroundColor Green }
} else {
    Write-Host 'No Wi-Fi address found: is this PC on Wi-Fi?' -ForegroundColor Yellow
}
Write-Host 'On this PC:  http://localhost:3000     Stop: Ctrl+C'
Write-Host ''

Push-Location $frontend
try {
    npx vite preview
} finally {
    Pop-Location
    if (-not $api.HasExited) { Stop-Process -Id $api.Id -Force }
    Write-Host 'Stopped.'
}
