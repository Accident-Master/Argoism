param(
    [string] $Instance,
    [ValidateRange(0,65535)][int] $Port = 8766,
    [string] $LeanPath
)
$ErrorActionPreference = "Stop"
if (-not $Instance) {
    $Instance = Join-Path $env:LOCALAPPDATA ("Argoism\V1-practice\" + [guid]::NewGuid().ToString("N"))
}
$Instance = [IO.Path]::GetFullPath($Instance)
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'frontend/dist/index.html'))) {
    throw 'Build the frontend first: cd frontend, npm ci, node build.mjs'
}
if (-not $env:DVC_SITE_CACHE_DIR) {
    $env:DVC_SITE_CACHE_DIR = Join-Path $env:TEMP ("ArgoismStudyCache-" + [guid]::NewGuid().ToString("N"))
}
if ($LeanPath) {
    $env:ARGOISM_LEAN = (Resolve-Path -LiteralPath $LeanPath).Path
}
function Get-StudyPort([int] $Number) {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,$Number)
    try {
        $listener.ExclusiveAddressUse = $true
        $listener.Start()
        return $listener.LocalEndpoint.Port
    } finally {
        $listener.Stop()
    }
}
try { $chosen = Get-StudyPort $Port } catch {
    Write-Warning "Port $Port is unavailable. Selecting a free local port."
    $chosen = Get-StudyPort 0
}
Write-Host "Study instance: $Instance"
Write-Host "Owner file: $(Join-Path $Instance 'owner.token')"
Write-Host "Open http://127.0.0.1:$chosen/ui/ after startup. Ctrl+C to stop."
& (Join-Path $PSScriptRoot 'start.ps1') -Instance $Instance -Port $chosen
