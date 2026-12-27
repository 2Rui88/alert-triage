#Requires -Version 5.1
<#
.SYNOPSIS
    Run the FastAPI api-server on the host for local development.

.DESCRIPTION
    Starts uvicorn from the repository root with PYTHONPATH=backend and
    APP_CONFIG_DIR=config. Requires .env (scripts/bootstrap.ps1), MongoDB and
    Redis (scripts/infra.ps1 up) and applied migrations (scripts/migrate.ps1).

    Health : http://127.0.0.1:8000/health/live and /health/ready
    Docs   : http://127.0.0.1:8000/api/v1/docs (development only; disabled in production)
    API    : http://127.0.0.1:8000/api/v1

.EXAMPLE
    scripts/run-api.ps1
    scripts/run-api.ps1 -Port 8001 -Reload
#>
[CmdletBinding()]
param(
    [string]$BindHost = '127.0.0.1',
    [int]$Port = 8000,
    [switch]$Reload
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$repoRoot = Get-RepoRoot
Assert-EnvFile -RepoRoot $repoRoot
$python = Get-ProjectPython -RepoRoot $repoRoot
Set-BackendEnvironment -RepoRoot $repoRoot

$uvicornArgs = @('-m', 'uvicorn', 'app.main:app', '--host', $BindHost, '--port', "$Port")
if ($Reload) { $uvicornArgs += '--reload' }

Write-Host "==> api-server: http://${BindHost}:${Port}  (health /health/ready, API /api/v1)" -ForegroundColor Cyan
if ($Reload) { Write-Host '    (auto-reload enabled; do not use in production)' -ForegroundColor Yellow }

Push-Location $repoRoot
try {
    & $python @uvicornArgs
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
