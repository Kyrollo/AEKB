<#
.SYNOPSIS
One-command Windows installer for AEKB.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "python",
    [string]$VenvDir = ".venv",
    [switch]$WithDev
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot
try {
    Write-Host "[AEKB] Checking Python version..." -ForegroundColor Cyan
    $verOut = & $PythonExe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}'); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
    if ($LASTEXITCODE -ne 0) {
        throw "Python 3.11+ is required. Found: $verOut"
    }
    Write-Host "[AEKB] Using Python $verOut" -ForegroundColor Green

    if (-not (Test-Path $VenvDir)) {
        Write-Host "[AEKB] Creating virtual environment at $VenvDir..." -ForegroundColor Cyan
        & $PythonExe -m venv $VenvDir
    }

    $VenvPython = Join-Path $RepoRoot "$VenvDir\Scripts\python.exe"
    if (-not (Test-Path $VenvPython)) {
        throw "Virtual environment Python not found at $VenvPython"
    }

    Write-Host "[AEKB] Upgrading pip and installing AEKB..." -ForegroundColor Cyan
    & $VenvPython -m pip install --upgrade pip setuptools wheel
    if ($WithDev) {
        & $VenvPython -m pip install -e ".[dev]"
    } else {
        & $VenvPython -m pip install -e .
    }

    Write-Host "[AEKB] Verifying environment & dependencies..." -ForegroundColor Cyan
    & $VenvPython -m pip check
    & $VenvPython (Join-Path $RepoRoot "scripts\doctor.py")

    Write-Host ""
    Write-Host "[AEKB] Installation complete." -ForegroundColor Green
    Write-Host "  Quickstart demo : $VenvPython examples\quickstart.py"
    Write-Host "  Start HTTP API  : $VenvPython -m aekb.cli serve-api --host 127.0.0.1 --port 8765"
    Write-Host "  Start MCP server: $VenvPython -m aekb.cli serve-mcp --surface public"
    Write-Host "  Stop server     : Press Ctrl+C in the server terminal"
} finally {
    Pop-Location
}
