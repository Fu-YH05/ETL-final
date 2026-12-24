param(
    [string]$Snapshot = 'bulk_release_v3',
    [ValidateRange(1, 15)][int]$Repeats = 5,
    [ValidateRange(1, 4)][int]$ExecutorCores = 4,
    [string]$Output = 'docs/evidence/federation/v3-cluster-5x-reproduced.json'
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not [System.IO.Path]::IsPathRooted($Output)) { $Output = Join-Path $root $Output }
if (Test-Path -LiteralPath $Output) { throw "Output already exists: $Output" }

$master = Invoke-RestMethod -Uri 'http://127.0.0.1:8081/json/' -TimeoutSec 10
if ($master.aliveworkers -lt 2) { throw 'Spark cluster needs two alive workers' }
if ($master.coresused -gt 0) { throw 'Spark cluster is busy; stop the dashboard Spark app before measuring' }

Push-Location $root
try {
    $dockerArgs = @(
        'compose', '-f', 'docker-compose.warehouse.yml', 'exec', '-T',
        '-e', 'WAREHOUSE_SPARK_MASTER=spark://spark-master:7077',
        '-e', "PYSPARK_SUBMIT_ARGS=--conf spark.cores.max=$ExecutorCores pyspark-shell",
        'client', 'python3', '-m', 'warehouse.federation', $Snapshot,
        '--spark-root', 'hdfs://namenode:9000/warehouse', '--mode', 'compare',
        '--repeats', $Repeats, '--require-rows'
    )
    $stderr = [System.IO.Path]::GetTempFileName()
    try {
        $stdout = & docker @dockerArgs 2> $stderr
        $code = $LASTEXITCODE
        if ($code -ne 0) {
            Get-Content -LiteralPath $stderr | Out-Host
            throw "warehouse.federation exited with code $code"
        }
    } finally {
        Remove-Item -LiteralPath $stderr -ErrorAction SilentlyContinue
    }
    $text = (($stdout -join "`n") + "`n")
    [System.IO.File]::WriteAllText($Output, $text, [System.Text.UTF8Encoding]::new($false))
    Write-Output "wrote $Output"
} finally { Pop-Location }
