#Requires -Version 5.1
<#
.SYNOPSIS
    Run the orchestrator-worker on the host for local development.

.DESCRIPTION
    Starts `python -m app.workers.orchestrator` from the repository root with
    PYTHONPATH=backend and APP_CONFIG_DIR=config. It polls MongoDB for queued
    workflow runs and writes reports/evidence/notifications. Requires .env,
    MongoDB and Redis (scripts/infra.ps1 up) and applied migrations.

    The worker has no HTTP port; watch its stdout/stderr log in this terminal.
    Use Ctrl+C to stop; an in-flight run's lease expires if the process dies
    and can be picked up again according to the worker configuration.

.EXAMPLE
    scripts/run-worker.ps1
#>
[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$repoRoot = Get-RepoRoot
Assert-EnvFile -RepoRoot $repoRoot
$python = Get-ProjectPython -RepoRoot $repoRoot
Set-BackendEnvironment -RepoRoot $repoRoot

Write-Host '==> orchestrator-worker: python -m app.workers.orchestrator (Ctrl+C to stop)' -ForegroundColor Cyan

Push-Location $repoRoot
try {
    & $python -m app.workers.orchestrator
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
