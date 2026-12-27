#Requires -Version 5.1
<#
.SYNOPSIS
    Run the Vite dev server for the incident workbench on the host.

.DESCRIPTION
    Starts `npm run dev` in frontend/ on http://127.0.0.1:5173. The dev server
    proxies /api requests to the host-run API at http://127.0.0.1:8000 (see
    frontend/vite.config.*), so start scripts/run-api.ps1 and
    scripts/run-worker.ps1 first. Requires frontend/node_modules
    (scripts/bootstrap.ps1).

.EXAMPLE
    scripts/run-frontend.ps1
    scripts/run-frontend.ps1 -Port 5174
#>
[CmdletBinding()]
param(
    [int]$Port = 5173
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$repoRoot = Get-RepoRoot
$frontendDir = Join-Path $repoRoot 'frontend'
if (-not (Test-Path -LiteralPath (Join-Path $frontendDir 'node_modules'))) {
    throw 'frontend/node_modules is missing. Run scripts/bootstrap.ps1 first.'
}
$npm = Get-NpmCommand

Write-Host "==> Vite dev server: http://127.0.0.1:$Port (API proxy target: http://127.0.0.1:8000)" -ForegroundColor Cyan

Push-Location $frontendDir
try {
    & $npm run dev -- --host 127.0.0.1 --port "$Port"
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
