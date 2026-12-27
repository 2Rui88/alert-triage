#Requires -Version 5.1
<#
.SYNOPSIS
    Run the same quality gates as CI locally: ruff check/format, pytest, and
    the frontend lint / vitest / production build.

.DESCRIPTION
    Uses .venv when present (run scripts/bootstrap.ps1 first). Real-Mongo /
    real-Redis / MCP integration tests depend on the environment; see
    docs/deployment.md and backend/tests for marker usage. Pass extra pytest
    arguments with -PytestArgs, e.g.:

      scripts/test.ps1 -Scope backend -PytestArgs @('-m', 'not mongo_integration')

.EXAMPLE
    scripts/test.ps1
    scripts/test.ps1 -Scope frontend
    scripts/test.ps1 -Scope backend -SkipLint -PytestArgs @('-q')
#>
[CmdletBinding()]
param(
    [ValidateSet('all', 'backend', 'frontend')]
    [string]$Scope = 'all',
    [switch]$SkipLint,
    [string[]]$PytestArgs = @()
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$repoRoot = Get-RepoRoot

if ($Scope -eq 'all' -or $Scope -eq 'backend') {
    $python = Get-ProjectPython -RepoRoot $repoRoot
    Push-Location $repoRoot
    try {
        # Same scope as CI: Python sources under backend/ and scripts/.
        if (-not $SkipLint) {
            Invoke-Checked -Label 'ruff check' -FilePath $python -ArgumentList @('-m', 'ruff', 'check', 'backend', 'scripts')
            Invoke-Checked -Label 'ruff format --check' -FilePath $python -ArgumentList @('-m', 'ruff', 'format', '--check', 'backend', 'scripts')
        }
        # Parity with CI: tests must pass under the test profile without real
        # Mongo/Redis; integration markers skip unless TEST_* URLs are supplied.
        $env:APP_ENV = 'test'
        $pythonPytestArgs = @('-m', 'pytest')
        if ($PytestArgs.Count -gt 0) { $pythonPytestArgs += $PytestArgs }
        Invoke-Checked -Label 'pytest' -FilePath $python -ArgumentList $pythonPytestArgs
    } finally {
        Pop-Location
    }
}

if ($Scope -eq 'all' -or $Scope -eq 'frontend') {
    $frontendDir = Join-Path $repoRoot 'frontend'
    if (-not (Test-Path -LiteralPath (Join-Path $frontendDir 'node_modules'))) {
        throw 'frontend/node_modules is missing. Run scripts/bootstrap.ps1 first.'
    }
    $npm = Get-NpmCommand
    Push-Location $frontendDir
    try {
        if (-not $SkipLint) {
            Invoke-Checked -Label 'frontend eslint' -FilePath $npm -ArgumentList @('run', 'lint')
        }
        Invoke-Checked -Label 'frontend tests (vitest run)' -FilePath $npm -ArgumentList @('test')
        Invoke-Checked -Label 'frontend build (tsc + vite)' -FilePath $npm -ArgumentList @('run', 'build')
    } finally {
        Pop-Location
    }
}

Write-Host ''
Write-Host 'All selected checks passed.' -ForegroundColor Green
