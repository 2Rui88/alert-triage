# Shared helpers for the local development scripts in scripts/.
# Compatible with Windows PowerShell 5.1+ and PowerShell 7+.
# Kept ASCII-only: Windows PowerShell 5.1 assumes ANSI for BOM-less files.
#
# Dot-source this file from scripts in the same directory:
#   . (Join-Path $PSScriptRoot 'common.ps1')

Set-StrictMode -Version Latest

function Get-RepoRoot {
    return (Split-Path -Parent $PSScriptRoot)
}

function Test-EnvFile {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    return (Test-Path -LiteralPath (Join-Path $RepoRoot '.env'))
}

function Assert-EnvFile {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    if (-not (Test-EnvFile -RepoRoot $RepoRoot)) {
        throw ".env not found at $RepoRoot/.env. Run scripts/bootstrap.ps1 first (it copies .env.example to .env)."
    }
}

function Get-VenvPython {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    $candidates = @(
        "$RepoRoot/.venv/Scripts/python.exe",
        "$RepoRoot/.venv/bin/python"
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    return $null
}

function Get-ProjectPython {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    $venvPython = Get-VenvPython -RepoRoot $RepoRoot
    if ($null -ne $venvPython) { return $venvPython }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $cmd) { return $cmd.Source }
    throw 'No Python interpreter found. Install Python 3.12 and run scripts/bootstrap.ps1.'
}

function Get-NpmCommand {
    $cmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if ($null -eq $cmd) { $cmd = Get-Command npm -ErrorAction SilentlyContinue }
    if ($null -eq $cmd) { throw 'npm not found. Install Node.js 22 LTS.' }
    return $cmd.Source
}

function Get-DockerCommand {
    $cmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($null -eq $cmd) { throw 'docker CLI not found. Install Docker Desktop / Docker Engine with the Compose plugin.' }
    return $cmd.Source
}

# Run an external command, print a banner and stop the script on a non-zero exit.
function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$ArgumentList = @()
    )
    Write-Host "==> $Label" -ForegroundColor Cyan
    & $FilePath @ArgumentList
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        Write-Host "ERROR: $Label failed (exit code $exitCode)." -ForegroundColor Red
        exit $exitCode
    }
}

# Environment for running backend code directly from the repository checkout.
# Paths are absolute so scripts work regardless of the caller's current directory.
# The backend itself loads repo-root .env for non-production APP_ENV; secrets are
# never passed on the command line.
function Set-BackendEnvironment {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    $env:APP_CONFIG_DIR = Join-Path $RepoRoot 'config'
    $env:PYTHONPATH = Join-Path $RepoRoot 'backend'
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
}

# Arguments for running Compose from anywhere, always against repo-root .env and
# deploy/docker-compose.yml (the compose file's own relative paths stay intact).
function Get-ComposeBaseArgs {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    Assert-EnvFile -RepoRoot $RepoRoot
    return @(
        'compose',
        '--env-file', (Join-Path $RepoRoot '.env'),
        '-f', (Join-Path $RepoRoot 'deploy/docker-compose.yml')
    )
}
