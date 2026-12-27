#Requires -Version 5.1
<#
.SYNOPSIS
    Apply MongoDB migrations (indexes / schema versions) for host-run development.

.DESCRIPTION
    Runs the same migration CLI as the Compose one-shot `migrate` service:
        python -m app.infra.migrate upgrade
    Requires MongoDB (scripts/infra.ps1 up) and an existing .env. Migrations are
    idempotent and recorded in the Mongo `schema_migrations` collection.

.EXAMPLE
    scripts/migrate.ps1
    scripts/migrate.ps1 -MigrateArgs @('status')
#>
[CmdletBinding()]
param(
    [string[]]$MigrateArgs = @('upgrade')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$repoRoot = Get-RepoRoot
Assert-EnvFile -RepoRoot $repoRoot
$python = Get-ProjectPython -RepoRoot $repoRoot
Set-BackendEnvironment -RepoRoot $repoRoot

$arguments = @('-m', 'app.infra.migrate') + $MigrateArgs
Push-Location $repoRoot
try {
    Invoke-Checked -Label ("Apply migrations (python -m app.infra.migrate " + ($MigrateArgs -join ' ') + ")") `
        -FilePath $python -ArgumentList $arguments
} finally {
    Pop-Location
}
