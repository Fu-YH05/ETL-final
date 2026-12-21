# Full acceptance: health checks, one-round three-engine workload and report.
# Always restores the dashboard, even when the workload fails.
param(
    [string]$Snapshot = 'bulk_release_v3'
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$snapshot = $Snapshot
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$config = switch ($snapshot) {
    'bulk_release_v3' { 'config/warehouse_workload-v3.json' }
    'bulk_20261215_v2' { 'config/warehouse_workload-v2.json' }
    default { throw "没有为快照 $snapshot 冻结验收清单" }
}
$output = "data/reports/acceptance-$stamp.json"
$report = "data/reports/acceptance-$stamp.md"

function Get-DashboardCount {
    $text = docker exec etl-client-1 sh -c 'ps -eo args | grep "[w]arehouse.dashboard" | wc -l'
    return [int]($text.Trim())
}

function Stop-Dashboard {
    if ((Get-DashboardCount) -eq 0) { return }
    docker exec etl-client-1 sh -c 'pkill -INT -f "[w]arehouse.dashboard" || true' *> $null
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Seconds 1
        if ((Get-DashboardCount) -eq 0) { return }
    }
    docker exec etl-client-1 sh -c 'pkill -TERM -f "[w]arehouse.dashboard" || true' *> $null
    Start-Sleep -Seconds 5
    if ((Get-DashboardCount) -ne 0) {
        docker exec etl-client-1 sh -c 'pkill -KILL -f "[w]arehouse.dashboard" || true' *> $null
    }
    Start-Sleep -Seconds 2
}

function Start-Dashboard {
    if ((Get-DashboardCount) -ne 0) { return }
    docker exec -d etl-client-1 python3 -m warehouse.dashboard $snapshot `
        --host 0.0.0.0 --spark-root hdfs://namenode:9000/warehouse
    Start-Sleep -Seconds 12
}

function Test-DashboardQuery {
    $body = '{"query":"release_year","parameters":{"year":2001},"repeats":1}'
    try {
        $answer = Invoke-RestMethod -Uri 'http://127.0.0.1:8086/api/run' -Method Post `
            -ContentType 'application/json' -Body $body -TimeoutSec 240
        $answerPath = Join-Path $root '.tmp\dashboard-answer.json'
        $answer | ConvertTo-Json -Depth 12 | Set-Content $answerPath -Encoding UTF8
        Push-Location $root
        try {
            & (Join-Path $root '.venv\Scripts\python.exe') -m warehouse.acceptance answer $answerPath
            return ($LASTEXITCODE -eq 0)
        } finally {
            Pop-Location
        }
    } catch {
        return $false
    }
}

$failed = $false
Start-Dashboard
try {
    & (Join-Path $PSScriptRoot 'check_warehouse.ps1') -Snapshot $snapshot
    if ($LASTEXITCODE -ne 0) { throw 'warehouse health check failed' }

    Stop-Dashboard
    docker exec etl-client-1 python3 -m warehouse.workload $snapshot `
        --spark-root hdfs://namenode:9000/warehouse --repeats 1 `
        --config $config --output $output
    if ($LASTEXITCODE -ne 0) { throw 'workload failed' }

    docker exec etl-client-1 python3 -m warehouse.report $output --output $report
    if ($LASTEXITCODE -ne 0) { throw 'report rendering failed' }

    docker exec etl-client-1 python3 -m warehouse.acceptance report $output `
        --config $config `
        --spark-root hdfs://namenode:9000/warehouse --snapshot $snapshot
    if ($LASTEXITCODE -ne 0) { throw 'acceptance record validation failed' }

    $summary = docker exec etl-client-1 python3 -c "import json;d=json.load(open('$output'));print(len(d['cases']),sum(1 for c in d['cases'] if c['complete'] and c['consistent']))"
    $parts = $summary.Trim() -split ' '
    Write-Output ("cases={0} consistent={1}" -f $parts[0], $parts[1])
    if ($parts[0] -ne $parts[1]) { $failed = $true }
    Write-Output "Acceptance record: $output"
} catch {
    $failed = $true
    Write-Output ("Acceptance failed: {0}" -f $_.Exception.Message)
} finally {
    Start-Dashboard
    if (-not (Test-DashboardQuery)) {
        Write-Output 'Dashboard query check failed after restore'
        $failed = $true
    } else {
        Write-Output 'Dashboard restored and verified'
    }
}

if ($failed) { exit 1 }