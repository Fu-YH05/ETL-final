param(
    [string]$Python = "python",
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $VenvPython)) {
    Write-Host "Creating Python virtual environment in .venv"
    & $Python -m venv (Join-Path $ProjectRoot ".venv")
    if ($LASTEXITCODE -ne 0) { throw "Failed to create .venv" }
}

Write-Host "Installing project and test dependencies"
& $VenvPython -m pip install -r (Join-Path $ProjectRoot "requirements-dev.txt")
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }

Write-Host "Checking imports"
& $VenvPython -c "import bs4, psycopg, zoneinfo; print('Python environment ready:', psycopg.__version__, bs4.__version__, zoneinfo.ZoneInfo('Asia/Shanghai'))"
if ($LASTEXITCODE -ne 0) { throw "Import check failed" }

if (-not $SkipTests) {
    Write-Host "Running unit tests"
    Push-Location $ProjectRoot
    try {
        & $VenvPython -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
    }
    finally {
        Pop-Location
    }
}

Write-Host "Environment setup complete"
