# Start PostgreSQL, the Docker warehouse stack and the dashboard, then run health checks.
# 默认发布 v3（含上映时间三表）；用 -Snapshot bulk_20261215_v2 可回到历史基线。
param(
    [string]$Snapshot = 'bulk_release_v3',
    [ValidateSet(1,2)][int]$Workers = 1
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

cmd /c "docker info >nul 2>&1"
if ($LASTEXITCODE -ne 0) {
    throw 'Docker daemon is not running; start Docker Desktop first'
}

Push-Location $root
try {
    docker compose -f docker-compose.warehouse.yml up -d --scale "spark-worker-2=$($Workers - 1)"
    if ($LASTEXITCODE -ne 0) { throw 'docker compose up failed' }
} finally {
    Pop-Location
}

$deadline = (Get-Date).AddMinutes(3)
do {
    Start-Sleep -Seconds 3
    $spark = $null
    try { $spark = Invoke-RestMethod -Uri 'http://127.0.0.1:8081/json/' -TimeoutSec 5 } catch { }
} while ((Get-Date) -lt $deadline -and (-not $spark -or $spark.aliveworkers -lt $Workers))

# 先启动 Docker 再启动 PostgreSQL：Docker Desktop 启动过程可能向控制台发送中断事件。
& (Join-Path $PSScriptRoot 'start_postgres.ps1') -Snapshot $Snapshot

$dashboard = docker exec etl-client-1 sh -c 'ps -eo args | grep "[w]arehouse.dashboard" | wc -l'
if ([int]$dashboard -eq 0) {
    docker exec -d etl-client-1 python3 -m warehouse.dashboard $Snapshot `
        --host 0.0.0.0 --spark-root hdfs://namenode:9000/warehouse
    Start-Sleep -Seconds 12
}

& (Join-Path $PSScriptRoot 'check_warehouse.ps1') -Snapshot $Snapshot -Workers $Workers
exit $LASTEXITCODE