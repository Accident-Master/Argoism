param(
    [string]$InstanceDir = "",
    [string]$Fixture = "",
    [int]$Port = 8765,
    [switch]$NoStartServer
)
$ErrorActionPreference = 'Stop'
$root = Resolve-Path (Join-Path $PSScriptRoot '..\..')
. (Join-Path $root 'Env.ps1')

$pyArgs = @('-B', (Join-Path $PSScriptRoot 'prepare_r5_practice.py'))
if ($InstanceDir) { $pyArgs += @('--instance-dir', $InstanceDir) }
if ($Fixture) { $pyArgs += @('--fixture', $Fixture) }

$out = & $Py @pyArgs
if ($LASTEXITCODE -ne 0) { throw "prepare_r5_practice.py failed" }
$info = $out | ConvertFrom-Json
Write-Host "Prepared isolated R5 synthetic A0 instance: $($info.instance_dir)"
Write-Host "Owner token file: $($info.owner_token_file)"
Write-Host "Project ID: $($info.project_id)"
Write-Host "Real D02 path: NOT STARTED (default closed)"

if (-not $NoStartServer) {
    $env:ARGOISM_R3_MCP = '1'
    $env:ARGOISM_R4_MCP = '1'
    $env:ARGOISM_R5_MCP = '1'
    Write-Host "Starting Argoism on http://127.0.0.1:$Port/ui/ ..."
    & $Py -B -m argoism serve --instance $info.instance_dir --port $Port
}
