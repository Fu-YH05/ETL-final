# Spark experiment driver: stop dashboard -> two dual-worker runs -> two single-worker runs -> restore -> compare.
# Total cores stay at 4 and total worker memory at 8 GB; only the worker topology changes.
# Every run writes an immutable run-<stamp>.json under docs/evidence/spark.
# 13 项专项性能实验固定在 bulk_20261215_v2 基线上复现，不要改成 v3。
param(
    [int]$Rounds = 5,
    [switch]$Clean
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$evidence = Join-Path $root 'docs\evidence\spark'
$compose = Join-Path $root 'docker-compose.warehouse.yml'
$failed = $false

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
    docker exec -d etl-client-1 python3 -m warehouse.dashboard bulk_20261215_v2 --host 0.0.0.0 --spark-root hdfs://namenode:9000/warehouse
    Start-Sleep -Seconds 12
}

function Test-DashboardQuery {
    $body = '{"query":"release_year","parameters":{"year":2001},"repeats":1}'
    try {
        $answer = Invoke-RestMethod -Uri 'http://127.0.0.1:8086/api/run' -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 240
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

function Invoke-SparkRun([string]$only, [string]$label = '') {
    if ($label) {
        docker exec etl-client-1 python3 -m experiments.spark_optimization run --only $only --rounds $Rounds --label $label
    } else {
        docker exec etl-client-1 python3 -m experiments.spark_optimization run --only $only --rounds $Rounds
    }
    if ($LASTEXITCODE -ne 0) { throw "spark experiment failed: only=$only label=$label" }
}

function Wait-SparkIdle([int]$timeoutSeconds = 180) {
    for ($i = 0; $i -lt $timeoutSeconds; $i += 2) {
        try {
            $state = Invoke-RestMethod -Uri 'http://127.0.0.1:8081/json/' -TimeoutSec 10
        } catch {
            Start-Sleep -Seconds 2
            continue
        }
        $busy = @($state.activeapps | Where-Object { $_.state -eq 'RUNNING' -and $_.cores -gt 0 })
        if ($busy.Count -eq 0) {
            Write-Output 'spark cluster idle'
            return
        }
        Start-Sleep -Seconds 2
    }
    throw 'spark cluster still holds cores'
}

function Wait-Workers([int]$count, [int]$cores) {
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 2
        try {
            $state = Invoke-RestMethod -Uri 'http://127.0.0.1:8081/json/' -TimeoutSec 10
        } catch {
            continue
        }
        $alive = @($state.workers | Where-Object { $_.state -eq 'ALIVE' })
        $total = ($alive | Measure-Object -Property cores -Sum).Sum
        if ($alive.Count -eq $count -and $total -eq $cores) {
            Write-Output ("workers={0} cores={1}" -f $count, $cores)
            return
        }
    }
    throw "spark workers did not converge to $count x $cores cores"
}

function Set-SingleWorker {
    docker stop etl-spark-worker-1 etl-spark-worker-2-1 2>&1 | Out-Null
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $output = docker compose -f $compose run -d --name etl-worker-4c -e SPARK_WORKER_CORES=4 -e SPARK_WORKER_MEMORY=8g spark-worker 2>&1
    $code = $LASTEXITCODE
    $ErrorActionPreference = $previous
    if ($code -ne 0) { throw ("failed to start 4-core worker: {0}" -f ($output -join ' ')) }
    Wait-Workers 1 4
}

function Set-DualWorker {
    docker rm -f etl-worker-4c 2>&1 | Out-Null
    docker compose -f $compose up -d --scale spark-worker-2=1 spark-worker spark-worker-2
    Wait-Workers 2 4
}

try {
    if ($Clean -and (Test-Path $evidence)) {
        Get-ChildItem $evidence -Filter 'run-*.json' | Remove-Item -Force
        Remove-Item (Join-Path $evidence 'comparison.json') -ErrorAction SilentlyContinue
        Remove-Item (Join-Path $evidence 'comparison.md') -ErrorAction SilentlyContinue
    }

    $hadSecondWorker = @(docker ps --format '{{.Names}}') -contains 'etl-spark-worker-2-1'
    Stop-Dashboard
    Wait-SparkIdle

    Set-DualWorker
    Invoke-SparkRun 'core'
    Invoke-SparkRun 'sp05' '2workers-2cores'
    Invoke-SparkRun 'core'
    Invoke-SparkRun 'sp05' '2workers-2cores'

    Set-SingleWorker
    Invoke-SparkRun 'sp05' '1worker-4cores'
    Invoke-SparkRun 'sp05' '1worker-4cores'

    Set-DualWorker
    Invoke-SparkRun 'sp05' '2workers-2cores'

    docker exec etl-client-1 python3 -m experiments.spark_optimization compare
    if ($LASTEXITCODE -ne 0) { throw 'spark comparison failed' }
} catch {
    $failed = $true
    Write-Output ("Spark experiment failed: {0}" -f $_.Exception.Message)
} finally {
    Set-DualWorker
    if (-not $hadSecondWorker) {
        docker compose -f $compose up -d --scale spark-worker-2=0 spark-worker-2
        Wait-Workers 1 2
    }
    Start-Dashboard
    & (Join-Path $PSScriptRoot 'check_warehouse.ps1')
    if ($LASTEXITCODE -ne 0) {
        Write-Output 'warehouse health check failed after restore'
        $failed = $true
    } elseif (-not (Test-DashboardQuery)) {
        Write-Output 'Dashboard query check failed after restore'
        $failed = $true
    } else {
        Write-Output 'Dashboard restored and verified'
    }
}

if ($failed) { exit 1 }