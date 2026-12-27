#Requires -Version 5.1
<#
.SYNOPSIS
    Prepare a local development checkout: .env, Python virtualenv, backend and
    frontend dependencies.

.DESCRIPTION
    Idempotent and safe to re-run. It never overwrites an existing .env unless
    -ResetEnv is given (the old file is backed up first). Docker is not
    required for this script; use scripts/infra.ps1 or the Compose full stack
    to run MongoDB/Redis.

.EXAMPLE
    scripts/bootstrap.ps1
    scripts/bootstrap.ps1 -SkipFrontend
    scripts/bootstrap.ps1 -ResetEnv -ForceFrontend
#>
[CmdletBinding()]
param(
    [switch]$SkipBackend,
    [switch]$SkipFrontend,
    [switch]$ResetEnv,
    [switch]$ForceFrontend
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$repoRoot = Get-RepoRoot
Write-Host "==> Repository: $repoRoot" -ForegroundColor Cyan

# --- 1. Local .env -----------------------------------------------------------
$envPath = Join-Path $repoRoot '.env'
$examplePath = Join-Path $repoRoot '.env.example'
if (-not (Test-Path -LiteralPath $examplePath)) {
    throw ".env.example not found at $examplePath"
}
if (Test-Path -LiteralPath $envPath) {
    if ($ResetEnv) {
        $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
        $backupPath = Join-Path $repoRoot ".env.bak-$stamp"
        Copy-Item -LiteralPath $envPath -Destination $backupPath -Force
        Copy-Item -LiteralPath $examplePath -Destination $envPath -Force
        Write-Host "==> Replaced .env with .env.example (previous file backed up to $backupPath)" -ForegroundColor Yellow
    } else {
        Write-Host '==> Keeping existing .env (use -ResetEnv to replace it with .env.example)'
    }
} else {
    Copy-Item -LiteralPath $examplePath -Destination $envPath -Force
    Write-Host '==> Created .env from .env.example (local placeholders only; .env is gitignored, never commit it)' -ForegroundColor Yellow
}

# --- 2. Backend: .venv + dev dependencies -----------------------------------
if (-not $SkipBackend) {
    $venvDir = Join-Path $repoRoot '.venv'
    $venvPython = Get-VenvPython -RepoRoot $repoRoot
    if ($null -eq $venvPython) {
        $basePython = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $basePython) {
            throw 'Python 3.12 not found on PATH. Install Python 3.12 and re-run.'
        }
        Write-Host '==> Creating virtualenv .venv'
        & $basePython.Source -m venv $venvDir
        if ($LASTEXITCODE -ne 0) { throw "python -m venv failed with exit code $LASTEXITCODE" }
        $venvPython = Get-VenvPython -RepoRoot $repoRoot
        if ($null -eq $venvPython) { throw 'Virtualenv creation did not produce a python executable.' }
    } else {
        Write-Host "==> Reusing existing virtualenv: $venvPython"
    }

    # Prefer the CI/dev lockfile; fall back to the unpinned input if the lock
    # has not been generated yet.
    $devLock = Join-Path $repoRoot 'requirements-dev.lock'
    $devInput = Join-Path $repoRoot 'requirements-dev.in'
    if (Test-Path -LiteralPath $devLock) {
        Invoke-Checked -Label 'Install backend dev dependencies (requirements-dev.lock)' `
            -FilePath $venvPython -ArgumentList @('-m', 'pip', 'install', '-r', $devLock)
    } elseif (Test-Path -LiteralPath $devInput) {
        Invoke-Checked -Label 'Install backend dev dependencies (requirements-dev.in; unpinned fallback)' `
            -FilePath $venvPython -ArgumentList @('-m', 'pip', 'install', '-r', $devInput)
    } else {
        throw 'Neither requirements-dev.lock nor requirements-dev.in was found; cannot install backend dependencies.'
    }
}

# --- 3. Frontend: npm ci -----------------------------------------------------
if (-not $SkipFrontend) {
    $frontendDir = Join-Path $repoRoot 'frontend'
    if (-not (Test-Path -LiteralPath (Join-Path $frontendDir 'package.json'))) {
        throw 'frontend/package.json not found.'
    }
    if (-not (Test-Path -LiteralPath (Join-Path $frontendDir 'package-lock.json'))) {
        throw 'frontend/package-lock.json not found; npm ci requires a committed lockfile.'
    }
    $npm = Get-NpmCommand
    $nodeModules = Join-Path $frontendDir 'node_modules'
    if ($ForceFrontend -or (-not (Test-Path -LiteralPath $nodeModules))) {
        Push-Location $frontendDir
        try {
            Invoke-Checked -Label 'Install frontend dependencies (npm ci)' -FilePath $npm -ArgumentList @('ci', '--no-audit', '--no-fund')
        } finally {
            Pop-Location
        }
    } else {
        Write-Host '==> frontend/node_modules already present; skipping npm ci (use -ForceFrontend to reinstall)'
    }
}

Write-Host ''
Write-Host 'Bootstrap complete. Next steps:' -ForegroundColor Green
Write-Host '  Docker full stack : docker compose --env-file .env -f deploy/docker-compose.yml up -d --build'
Write-Host '                      then open http://localhost:8080'
Write-Host '  Host-run dev      : scripts/infra.ps1 up'
Write-Host '                      scripts/migrate.ps1'
Write-Host '                      scripts/run-api.ps1'
Write-Host '                      scripts/run-worker.ps1   (second terminal)'
Write-Host '                      scripts/run-frontend.ps1 (second terminal, http://localhost:5173)'
Write-Host '  Tests             : scripts/test.ps1'
