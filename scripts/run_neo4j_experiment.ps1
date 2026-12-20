# Neo4j experiment driver: two independent records -> compare -> interface verification.
# Every record is written as an immutable run-<stamp>.json under docs/evidence/neo4j.
# NG-01 creates a temporary index with an exp_ prefix and always drops it before the run ends.
param(
    [int]$Rounds = 5
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$compose = Join-Path $root 'docker-compose.warehouse.yml'

function Invoke-NeoRun([int]$index) {
    docker exec etl-client-1 python3 -m experiments.neo4j_optimization run --rounds $Rounds
    if ($LASTEXITCODE -ne 0) { throw "neo4j experiment failed: record $index" }
}

function Test-ExperimentIndexCleared {
    $names = docker exec etl-client-1 python3 -c "from warehouse.backends import neo_driver; d=neo_driver(); s=d.session(); print(' '.join(r['name'] for r in s.run('SHOW INDEXES YIELD name RETURN name').data())); s.close(); d.close()"
    if ($LASTEXITCODE -ne 0) { throw 'failed to read the index list; cannot verify index cleanup' }
    if (-not $names) { throw 'index list is empty; cannot verify index cleanup' }
    return -not (($names -join ' ') -match 'exp_')
}

function Test-DashboardQuery {
    $body = '{"query":"release_year","parameters":{"year":2001},"repeats":1}'
    $answer = Invoke-RestMethod -Uri 'http://127.0.0.1:8086/api/run' -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 240
    $answerPath = Join-Path $root '.tmp\neo4j-dashboard-answer.json'
    New-Item -ItemType Directory -Force (Split-Path -Parent $answerPath) | Out-Null
    $answer | ConvertTo-Json -Depth 12 | Set-Content $answerPath -Encoding UTF8
    Push-Location $root
    try {
        $output = & (Join-Path $root '.venv\Scripts\python.exe') -m warehouse.acceptance answer $answerPath
        $code = $LASTEXITCODE
        $output | ForEach-Object { Write-Host $_ }
        return ($code -eq 0)
    } finally {
        Pop-Location
    }
}

Invoke-NeoRun 1
Invoke-NeoRun 2

docker exec etl-client-1 python3 -m experiments.neo4j_optimization compare
if ($LASTEXITCODE -ne 0) { throw 'neo4j comparison reports inconsistent results, failed plan checks or wrong business baseline' }

if (-not (Test-ExperimentIndexCleared)) { throw 'temporary experiment index was not removed' }
if (-not (Test-DashboardQuery)) { throw 'dashboard query verification failed after the experiment' }

Write-Host 'neo4j experiment finished: evidence in docs/evidence/neo4j, interface verified'