#Requires -Version 5.1
<#
.SYNOPSIS
    Start/stop the local MongoDB (single-node replica set rs0) and Redis
    containers from deploy/docker-compose.yml, for running the API and worker
    directly on the host.

.DESCRIPTION
    - up      starts mongo + redis, waits for health, then runs the idempotent
              one-shot mongo-init service (replica set bootstrap).
    - down    stops the whole Compose project (volumes are kept).
    - status  shows Compose service state.
    Requires Docker with the Compose plugin and an existing .env.

.EXAMPLE
    scripts/infra.ps1 up
    scripts/infra.ps1 status
    scripts/infra.ps1 down
#>
[CmdletBinding()]
param(
    [ValidateSet('up', 'down', 'status')]
    [string]$Action = 'up'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$repoRoot = Get-RepoRoot
$docker = Get-DockerCommand
$composeArgs = Get-ComposeBaseArgs -RepoRoot $repoRoot

switch ($Action) {
    'up' {
        Invoke-Checked -Label 'Start MongoDB + Redis (Compose, wait for health)' `
            -FilePath $docker -ArgumentList ($composeArgs + @('up', '-d', '--wait', 'mongo', 'redis'))
        Invoke-Checked -Label 'Initialise MongoDB replica set rs0 (idempotent)' `
            -FilePath $docker -ArgumentList ($composeArgs + @('run', '--rm', 'mongo-init'))
        Write-Host ''
        Write-Host 'Infra ready on 127.0.0.1:' -ForegroundColor Green
        Write-Host '  MongoDB : mongodb://127.0.0.1:27017/alert_triage?replicaSet=rs0&directConnection=true'
        Write-Host '  Redis   : redis://127.0.0.1:6379/0'
        Write-Host 'Next: scripts/migrate.ps1, then scripts/run-api.ps1 and scripts/run-worker.ps1.'
    }
    'down' {
        Invoke-Checked -Label 'Stop the Compose project (named volumes are kept)' `
            -FilePath $docker -ArgumentList ($composeArgs + @('down'))
    }
    'status' {
        Invoke-Checked -Label 'Compose status' -FilePath $docker -ArgumentList ($composeArgs + @('ps'))
    }
}
