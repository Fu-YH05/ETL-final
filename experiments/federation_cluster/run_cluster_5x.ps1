param(
    [string]$Snapshot = 'bulk_release_v3',
    [ValidateRange(1, 15)][int]$Repeats = 5,
    [ValidateRange(1, 4)][int]$ExecutorCores = 4,
    [string]$Output = 'docs/evidence/federation/v3-cluster-5x-reproduced.json',
    [string]$MetadataOutput = '',
    [string]$ProjectName = 'etl',
    [string]$Container = '',
    [string]$ContainerRepoPath = '',
    [string]$SparkMasterUrl = 'http://127.0.0.1:8081/json/',
    [string]$SparkMasterRpc = 'spark://spark-master:7077',
    [string]$SparkRoot = 'hdfs://namenode:9000/warehouse',
    [string]$SparkVersion = '4.0.1',
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not [System.IO.Path]::IsPathRooted($Output)) { $Output = Join-Path $root $Output }
if (Test-Path -LiteralPath $Output) { throw "Output already exists: $Output" }
if ([string]::IsNullOrWhiteSpace($MetadataOutput)) {
    $MetadataOutput = [System.IO.Path]::ChangeExtension($Output, '.metadata.json')
} elseif (-not [System.IO.Path]::IsPathRooted($MetadataOutput)) {
    $MetadataOutput = Join-Path $root $MetadataOutput
}
if (Test-Path -LiteralPath $MetadataOutput) { throw "Metadata output already exists: $MetadataOutput" }

# Find the client container from the Compose project labels; this does not require
# loading the compose file or its WAREHOUSE_* secrets into the host shell.
if ([string]::IsNullOrWhiteSpace($Container)) {
    $ids = @(& docker ps --filter "label=com.docker.compose.project=$ProjectName" --filter 'label=com.docker.compose.service=client' --format '{{.ID}}')
    if ($LASTEXITCODE -ne 0) { throw 'docker ps failed' }
    if ($ids.Count -ne 1) { throw "Expected one running client container for Compose project '$ProjectName', found $($ids.Count); pass -Container explicitly" }
    $Container = $ids[0].Trim()
}
$running = (& docker inspect --format '{{.State.Running}}' $Container).Trim()
if ($LASTEXITCODE -ne 0 -or $running -ne 'true') { throw "Container is not running: $Container" }

if ([string]::IsNullOrWhiteSpace($ContainerRepoPath)) {
    $mounts = (& docker inspect --format '{{json .Mounts}}' $Container) | ConvertFrom-Json
    $mountSource = [string](($mounts | Where-Object { $_.Destination -eq '/opt/etl' } | Select-Object -First 1).Source)
    $mountSource = $mountSource.Trim()
    if ([string]::IsNullOrWhiteSpace($mountSource)) { throw 'Could not find the /opt/etl bind mount; pass -ContainerRepoPath' }
    $repoFull = (Resolve-Path -LiteralPath $root).Path
    $mountFull = (Resolve-Path -LiteralPath $mountSource).Path
    $prefix = $mountFull.TrimEnd('\') + '\'
    if ($repoFull.Equals($mountFull, [StringComparison]::OrdinalIgnoreCase)) { $relative = '' }
    elseif ($repoFull.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { $relative = $repoFull.Substring($prefix.Length) }
    else { throw "Repository root '$repoFull' is not inside the container mount '$mountFull'; pass -ContainerRepoPath explicitly" }
    $ContainerRepoPath = '/opt/etl/' + ($relative -replace '\\', '/')
}
$ContainerRepoPath = $ContainerRepoPath.TrimEnd('/')
& docker exec $Container test -f "$ContainerRepoPath/warehouse/federation/benchmark.py"
if ($LASTEXITCODE -ne 0) { throw "warehouse.federation is not present in container path: $ContainerRepoPath" }

$preflightCode = @'
import json
import sys
from contextlib import closing
from warehouse.backends import Postgres
from warehouse.federation import benchmark
try:
    with closing(Postgres('etl', sys.argv[1])) as pg:
        print(json.dumps({'snapshot': sys.argv[1], 'token': pg.metadata.get('token')}))
except Exception as exc:
    print(json.dumps({'error': type(exc).__name__ + ': ' + str(exc)}))
    sys.exit(1)
'@
$preRaw = @(& docker exec -w $ContainerRepoPath -e "PYTHONPATH=$ContainerRepoPath" $Container python3 -c $preflightCode $Snapshot)
if ($LASTEXITCODE -ne 0) { throw "Database/snapshot preflight failed: $($preRaw -join ' ')" }
$preflight = ($preRaw -join "`n") | ConvertFrom-Json

try { $master = Invoke-RestMethod -Uri $SparkMasterUrl -TimeoutSec 10 } catch { throw "Cannot reach Spark Master at $SparkMasterUrl : $($_.Exception.Message)" }
if ([int]$master.aliveworkers -lt 2) { throw 'Spark cluster needs two alive workers' }
if ([int]$master.coresused -gt 0) { throw 'Spark cluster is busy; stop the dashboard Spark app before measuring' }
if ([int]$master.cores -lt $ExecutorCores) { throw "Cluster has only $($master.cores) cores; cannot allocate $ExecutorCores executor cores" }

Write-Output "preflight_ok container=$Container repo=$ContainerRepoPath project=$ProjectName snapshot=$($preflight.snapshot) workers=$($master.aliveworkers) cluster_cores=$($master.cores) executor_cores=$ExecutorCores"
if ($CheckOnly) { return }

$sparkPythonPath = "$ContainerRepoPath`:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip"
$dockerArgs = @(
    'exec', '-w', $ContainerRepoPath,
    '-e', "PYTHONPATH=$sparkPythonPath",
    '-e', "WAREHOUSE_SPARK_MASTER=$SparkMasterRpc",
    '-e', 'WAREHOUSE_SPARK_DRIVER_HOST=client',
    '-e', "PYSPARK_SUBMIT_ARGS=--conf spark.cores.max=$ExecutorCores pyspark-shell",
    $Container, 'python3', '-m', 'warehouse.federation', $Snapshot,
    '--spark-root', $SparkRoot, '--mode', 'compare', '--repeats', $Repeats, '--require-rows'
)
$stderr = [System.IO.Path]::GetTempFileName()
$oldEncoding = [Console]::OutputEncoding
$oldErrorAction = $ErrorActionPreference
try {
    $ErrorActionPreference = 'Continue'
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $stdout = @(& docker @dockerArgs 2> $stderr)
    $code = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $oldErrorAction
    [Console]::OutputEncoding = $oldEncoding
}
if ($code -ne 0) {
    Get-Content -LiteralPath $stderr | Out-Host
    Remove-Item -LiteralPath $stderr -ErrorAction SilentlyContinue
    throw "warehouse.federation exited with code $code"
}
Remove-Item -LiteralPath $stderr -ErrorAction SilentlyContinue
$text = (($stdout -join "`n").TrimEnd() + "`n")
try { $parsed = $text | ConvertFrom-Json -ErrorAction Stop } catch { throw 'warehouse.federation output is not valid JSON' }
if (@($parsed).Count -ne 6) { throw "Expected six cases, got $(@($parsed).Count)" }
$bad = @($parsed | Where-Object { $_.accepted -ne $true -or $_.complete -ne $true -or $_.consistent -ne $true -or $_.nonempty -ne $true })
if ($bad.Count -gt 0) { throw 'One or more reproduction cases were not accepted; output was not saved' }
[System.IO.File]::WriteAllText($Output, $text, [System.Text.UTF8Encoding]::new($false))

$commit = $null
try { $commit = (& git -C $root rev-parse HEAD 2>$null).Trim() } catch { }
$meta = [ordered]@{
    experiment = 'reproduced-standard'
    date = (Get-Date).ToString('o')
    snapshot = $Snapshot
    token = $preflight.token
    source_commit = $commit
    mode = 'compare'
    warmup_rounds = 1
    repeats = $Repeats
    cases = @($parsed).Count
    result_groups = 24
    samples = 24 * $Repeats
    execution_mode = 'client container -> Spark Standalone executors (client mode)'
    spark = [ordered]@{
        version = $SparkVersion; master_url = $SparkMasterRpc; workers = [int]$master.aliveworkers;
        total_cluster_cores = [int]$master.cores;
        worker_details = @($master.workers | ForEach-Object { [ordered]@{ host = $_.host; cores = $_.cores } })
    }
    query_app = [ordered]@{ id = $null; state = 'not_recorded'; executor_cores = $ExecutorCores }
    launcher_driver = $null
    runtime = [ordered]@{ spark_root = $SparkRoot; jdk = 'Spark worker default'; pyspark = '4.0.1'; python_driver = 'client container' }
    notes = @('Standard client-container reproduction; driver is outside the cluster.', 'Metadata auto-generated by run_cluster_5x.ps1; Spark application id was not captured.')
}
[System.IO.File]::WriteAllText($MetadataOutput, ($meta | ConvertTo-Json -Depth 8), [System.Text.UTF8Encoding]::new($false))
Write-Output "wrote $Output"
Write-Output "wrote $MetadataOutput"
