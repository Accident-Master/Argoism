# Local A0 exercises only. A new, loopback-only cluster, never a system service.
[CmdletBinding()]
param(
    [string]$LabRoot,
    [string]$PgBin,
    [string]$Python,
    [string]$DriverPath,
    [int]$DbPort=56791,
    [int]$Port=8776,
    [switch]$PrepareOnly
)
$ErrorActionPreference='Stop'
$repo=Split-Path -Parent $PSScriptRoot
$lab=Join-Path (Split-Path -Parent $repo) '.b6'
if (-not $LabRoot) { $LabRoot=Join-Path $lab 'team-lab' }
if (-not $PgBin) { $PgBin=Join-Path $lab 'pgsql\bin' }
if (-not $DriverPath) { $DriverPath=Join-Path $lab 'driver' }
if (-not $Python) { $Python=Join-Path $repo '.venv\Scripts\python.exe' }
$LabRoot=[IO.Path]::GetFullPath($LabRoot)
$PgBin=[IO.Path]::GetFullPath($PgBin)
$Python=[IO.Path]::GetFullPath($Python)
$DriverPath=[IO.Path]::GetFullPath($DriverPath)
$db=Join-Path $LabRoot 'pgdata'
$app=Join-Path $LabRoot 'node'
$pw=Join-Path $LabRoot 'local-pg.key'
$marker=Join-Path $LabRoot 'argoism-lab.txt'
if ($DbPort -lt 1024 -or $DbPort -gt 65535 -or $Port -lt 1024 -or $Port -gt 65535 -or $DbPort -eq $Port) {
    throw 'Choose two distinct non-privileged ports'
}
foreach ($exe in @($Python,(Join-Path $PgBin 'pg_ctl.exe'),(Join-Path $PgBin 'initdb.exe'))) {
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "Missing $exe" }
}
$oldDb=$env:ARGOISM_DATABASE_URL
$oldPython=$env:PYTHONPATH
$started=$false
Push-Location -LiteralPath $repo
try {
    $env:PYTHONPATH=$DriverPath
    & $Python -c 'import psycopg, argoism.api'
    if ($LASTEXITCODE) { throw 'Check the product environment and the optional PostgreSQL driver' }
    if (-not (Test-Path -LiteralPath $LabRoot)) {
        New-Item -ItemType Directory -Path $LabRoot | Out-Null
        $bytes=New-Object byte[] 32
        $rng=[Security.Cryptography.RandomNumberGenerator]::Create()
        try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
        [IO.File]::WriteAllText($pw,[BitConverter]::ToString($bytes).Replace('-',''))
        & "$PgBin\initdb.exe" -D $db -U lab_owner -E UTF8 --locale=C --auth=scram-sha-256 "--pwfile=$pw" *> (Join-Path $LabRoot 'init.log')
        if ($LASTEXITCODE) { throw 'initdb failed. See init.log and choose a fresh LabRoot after correcting the cause.' }
        [IO.File]::WriteAllText($marker,'argoism-a0-lab-v1')
    }
    if (-not (Test-Path -LiteralPath $marker) -or [IO.File]::ReadAllText($marker) -ne 'argoism-a0-lab-v1') {
        throw 'Refusing to use an existing unrelated directory'
    }
    $secret=[IO.File]::ReadAllText($pw)
    if ($secret -notmatch '^[0-9A-F]{64}$') { throw 'Invalid local lab key' }
    # Only wait for pg_ctl itself. A redirected parent shell can otherwise wait for the server as well.
    $log=Join-Path $LabRoot 'postgres.log'
    $control=Start-Process -FilePath "$PgBin\pg_ctl.exe" -WindowStyle Hidden -PassThru -ArgumentList @(
        'start','-D',('"' + $db + '"'),'-o',('"-h 127.0.0.1 -p ' + $DbPort + '"'),'-l',('"' + $log + '"'),'-w'
    )
    $control.WaitForExit()
    if ($control.ExitCode) { throw 'Could not start the isolated lab. Check the database port and log.' }
    $started=$true
    $env:ARGOISM_DATABASE_URL="postgresql://lab_owner:$secret@127.0.0.1:$DbPort/postgres"
    if (-not (Test-Path -LiteralPath $app)) {
        & $Python -m argoism team-init --instance $app --name "Argoism A0 Lab"
        if ($LASTEXITCODE) { throw 'Team initialization failed' }
    }
    foreach ($file in 'team.schema','team.ready','owner.token') {
        if (-not (Test-Path -LiteralPath (Join-Path $app $file))) { throw "Missing $file" }
    }
    Write-Output "Instance $app"
    if (-not $PrepareOnly) {
        Write-Output "Open http://127.0.0.1:$Port/ui/ after startup. Stop with Ctrl+C."
        & $Python -m argoism serve --instance $app --port $Port
        if ($LASTEXITCODE) { throw 'Team service stopped with an error' }
    }
} finally {
    $env:ARGOISM_DATABASE_URL=$oldDb
    $env:PYTHONPATH=$oldPython
    Pop-Location
    if ($started) {
        & "$PgBin\pg_ctl.exe" stop -D $db -m fast -w
    }
}
