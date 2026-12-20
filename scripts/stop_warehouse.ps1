# Stop the dashboard gracefully, then the Docker stack and local PostgreSQL.
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$ok = $true

function Get-DashboardCount {
    $text = docker exec etl-client-1 sh -c 'ps -eo args | grep "[w]arehouse.dashboard" | wc -l' 2>$null
    if (-not $text) { return 0 }
    return [int]($text.Trim())
}

if ((Get-DashboardCount) -gt 0) {
    docker exec etl-client-1 sh -c 'pkill -INT -f "[w]arehouse.dashboard" || true' *> $null
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        if ((Get-DashboardCount) -eq 0) { break }
    }
    if ((Get-DashboardCount) -ne 0) {
        Write-Output 'Dashboard did not exit after SIGINT; sending SIGTERM'
        docker exec etl-client-1 sh -c 'pkill -TERM -f "[w]arehouse.dashboard" || true' *> $null
        Start-Sleep -Seconds 5
    }
    if ((Get-DashboardCount) -ne 0) {
        Write-Output 'Dashboard still alive; forcing termination'
        docker exec etl-client-1 sh -c 'pkill -KILL -f "[w]arehouse.dashboard" || true' *> $null
        Start-Sleep -Seconds 2
    }
    if ((Get-DashboardCount) -ne 0) { $ok = $false; Write-Output 'Dashboard could not be stopped' }
}

Push-Location $root
try {
    docker compose -f docker-compose.warehouse.yml stop
    if ($LASTEXITCODE -ne 0) { $ok = $false; Write-Output 'docker compose stop failed' }
} finally {
    Pop-Location
}

& (Join-Path $root '.runtime\pgsql\bin\pg_ctl.exe') -D (Join-Path $root '.local\pgdata') -m fast stop
if ($LASTEXITCODE -ne 0) { $ok = $false; Write-Output 'PostgreSQL stop failed' }

if ($ok) { Write-Output 'Warehouse stopped' } else { Write-Output 'Warehouse stopped with errors'; exit 1 }