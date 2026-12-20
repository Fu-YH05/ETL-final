# Start the local PostgreSQL instance safely and verify its identity.
# - Checks the port and instance before touching any file.
# - Never deletes postmaster.pid; a stale file is renamed only after PID checks.
# - Launches pg_ctl through WMI so the server is not attached to the calling console.
param(
    [string]$Snapshot = 'bulk_release_v3',
    [int]$ExpectedMovies = 15063
)
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$data = Join-Path $root '.local\pgdata'
$log = Join-Path $root '.local\postgres.log'
$bin = Join-Path $root '.runtime\pgsql\bin'
$pgctl = Join-Path $bin 'pg_ctl.exe'
$pgisready = Join-Path $bin 'pg_isready.exe'
$psql = Join-Path $bin 'psql.exe'
$port = 55432

$config = Get-Content (Join-Path $root '.local\database.json') -Raw | ConvertFrom-Json
$env:PGPASSWORD = $config.password

function Test-Ready {
    & $pgisready -h 127.0.0.1 -p $port *> $null
    return $LASTEXITCODE -eq 0
}

function Get-DataDirectory {
    $value = & $psql -h 127.0.0.1 -p $port -U $config.user -d etl -tAc 'show data_directory' 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) { return $null }
    return ($value.Trim() -replace '/', '\')
}

function Assert-Snapshot {
    $count = & $psql -h 127.0.0.1 -p $port -U $config.user -d etl -tAc `
        "select count(*) from wh_$Snapshot.movie" 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $count) {
        throw "Snapshot wh_$Snapshot is not queryable"
    }
    if ([int]$count.Trim() -ne $ExpectedMovies) {
        throw "Snapshot wh_$Snapshot.movie=$($count.Trim()), expected $ExpectedMovies"
    }
    return $count.Trim()
}

if (Test-Ready) {
    $actual = Get-DataDirectory
    if (-not $actual) {
        throw "Port $port answers but the etl database cannot be queried; inspect the port owner"
    }
    if ($actual.ToLower() -ne $data.ToLower()) {
        throw "Port $port is served by another instance ($actual), not $data"
    }
    $movies = Assert-Snapshot
    Write-Output "PostgreSQL is already running on port $port; snapshot wh_$Snapshot.movie=$movies"
    return
}

& $pgctl -D $data status *> $null
$status = $LASTEXITCODE
if ($status -eq 0) {
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-Ready) { break }
    }
    if (-not (Test-Ready)) {
        throw "pg_ctl reports a running server but port $port is not accepting connections"
    }
} elseif ($status -eq 3) {
    $pidFile = Join-Path $data 'postmaster.pid'
    if (Test-Path $pidFile) {
        $owner = (Get-Content $pidFile -TotalCount 1).Trim()
        if ($owner -notmatch '^\d+$') {
            throw "postmaster.pid does not start with a numeric PID ('$owner'); inspect it manually"
        }
        $process = Get-Process -Id ([int]$owner) -ErrorAction SilentlyContinue
        if ($process -and $process.ProcessName -eq 'postgres') {
            throw "postmaster.pid points to a live postgres process (PID $owner); refusing to start"
        }
        if ($process) {
            throw "PID $owner in postmaster.pid belongs to '$($process.ProcessName)', not postgres"
        }
        $backup = "$pidFile.stale-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
        Move-Item $pidFile $backup
        Write-Output "Stale postmaster.pid (PID $owner) moved to $backup"
    }

    $quoted = '"' + $pgctl + '" -D "' + $data + '" -l "' + $log + '" -o "-h 0.0.0.0 -p ' + $port + ' -c timezone=UTC" -w start'
    $started = $false
    try {
        $result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=$quoted}
        $started = ($result.ReturnValue -eq 0)
    } catch {
        $started = $false
    }
    if (-not $started) {
        & $pgctl -D $data -l $log -o "-h 0.0.0.0 -p $port -c timezone=UTC" -w start
    }
    $script:startedByWmi = $started
} else {
    throw "pg_ctl status returned $status; inspect the data directory before starting"
}

for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-Ready) { break }
}
if (-not (Test-Ready)) { throw "PostgreSQL did not become ready; see $log" }

$actual = Get-DataDirectory
if (-not $actual) { throw 'PostgreSQL is ready but the etl database cannot be queried' }
if ($actual.ToLower() -ne $data.ToLower()) {
    throw "Started instance uses $actual, expected $data"
}

$count = Assert-Snapshot
$pidLine = (Get-Content (Join-Path $data 'postmaster.pid') -TotalCount 1).Trim()
$method = if ($script:startedByWmi) { 'wmi' } else { 'direct' }
Add-Content (Join-Path $root '.local\postgres-start.log') `
    ("{0} started method={1} pid={2} data={3}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $method, $pidLine, $data)
Write-Output "PostgreSQL started on port $port; snapshot wh_$Snapshot.movie=$count (method=$method pid=$pidLine)"