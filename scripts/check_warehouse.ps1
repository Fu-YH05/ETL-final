# Warehouse health check: services, storage, snapshot counts, dashboard API.
# 默认检查 v3（含上映时间扩展），-Snapshot bulk_20261215_v2 可回到历史基线。
param(
    [string]$Snapshot = 'bulk_release_v3'
)
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$snapshot = $Snapshot
$fail = 0

function Report($name, $ok, $detail) {
    if ($ok) { Write-Output ("[OK]   {0}: {1}" -f $name, $detail) }
    else { Write-Output ("[FAIL] {0}: {1}" -f $name, $detail); $script:fail++ }
}

& docker info *> $null
Report 'docker' ($LASTEXITCODE -eq 0) 'daemon reachable'

$expected = @('etl-namenode-1', 'etl-datanode-1', 'etl-spark-master-1',
              'etl-spark-worker-1', 'etl-spark-worker-2-1', 'etl-neo4j-1', 'etl-client-1')
$running = @(docker ps --format '{{.Names}}')
foreach ($name in $expected) {
    Report $name ($running -contains $name) 'container running'
}

try {
    $spark = Invoke-RestMethod -Uri 'http://127.0.0.1:8081/json/' -TimeoutSec 10
    Report 'spark' ($spark.status -eq 'ALIVE' -and $spark.aliveworkers -ge 2) `
        ("status={0} workers={1} cores={2}" -f $spark.status, $spark.aliveworkers, $spark.cores)
} catch {
    Report 'spark' $false $_.Exception.Message
}

$required = @('_manifest', 'movie', 'edition', 'review', 'credit', 'genre', 'page',
              'movie_stats', 'classification')
if ($snapshot -ne 'bulk_20261215_v2') { $required += 'release' }
try {
    $lines = @(docker exec etl-namenode-1 hdfs dfs -ls "/warehouse/$snapshot")
    $names = @()
    foreach ($line in $lines) {
        if ($line -match '/warehouse/') { $names += ($line.Trim() -split '/')[-1] }
    }
    $missing = @($required | Where-Object { $names -notcontains $_ })
    $detail = if ($missing.Count) { $missing -join ',' } else { 'none' }
    Report 'hdfs' ($missing.Count -eq 0) "missing: $detail"
} catch {
    Report 'hdfs' $false $_.Exception.Message
}

$config = Get-Content (Join-Path $root '.local\database.json') -Raw | ConvertFrom-Json
$env:PGPASSWORD = $config.password
$psql = Join-Path $root '.runtime\pgsql\bin\psql.exe'
& (Join-Path $root '.runtime\pgsql\bin\pg_isready.exe') -h 127.0.0.1 -p 55432 *> $null
Report 'postgres-port' ($LASTEXITCODE -eq 0) 'port 55432'
if ($LASTEXITCODE -eq 0) {
    $count = & $psql -h 127.0.0.1 -p 55432 -U $config.user -d etl -tAc `
        "select count(*) from wh_$snapshot.movie" 2>$null
    $ok = ($LASTEXITCODE -eq 0 -and $count -and $count.Trim() -eq '15063')
    $detail = if ($count) { $count.Trim() } else { 'no result' }
    Report 'postgres-snapshot' $ok "movie=$detail"
}

$body = '{"query":"release_year","parameters":{"year":2001},"repeats":1}'
try {
    $page = Invoke-WebRequest -Uri 'http://127.0.0.1:8086/' -UseBasicParsing -TimeoutSec 10
    Report 'dashboard-page' ($page.StatusCode -eq 200) 'http://127.0.0.1:8086'
    $answer = Invoke-RestMethod -Uri 'http://127.0.0.1:8086/api/run' -Method Post `
        -ContentType 'application/json' -Body $body -TimeoutSec 180
    $answerPath = Join-Path $root '.tmp\dashboard-answer.json'
    $answer | ConvertTo-Json -Depth 12 | Set-Content $answerPath -Encoding UTF8
    Push-Location $root
    try {
        & (Join-Path $root '.venv\Scripts\python.exe') -m warehouse.acceptance answer $answerPath
        $ok = ($LASTEXITCODE -eq 0)
    } finally {
        Pop-Location
    }
    Report 'dashboard-query' $ok `
        ("complete={0} consistent={1} results={2}" -f $answer.complete, $answer.consistent, @($answer.results).Count)
} catch {
    Report 'dashboard-page' $false $_.Exception.Message
}

if ($running -contains 'etl-client-1') {
    cmd /c "docker exec etl-client-1 python3 -m warehouse.health $snapshot --spark-root hdfs://namenode:9000/warehouse --local-spark 2>&1" | Out-Null
    Report 'three-engine-counts' ($LASTEXITCODE -eq 0) 'manifest and table counts'
}

if ($fail -gt 0) { throw "health check failed: $fail item(s)" } else { Write-Output 'All checks passed' }