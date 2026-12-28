param(
  [string]$InstanceDir = "",
  [int]$Port = 8765,
  [switch]$NoStartServer
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
. (Join-Path $Root 'Env.ps1')
$env:ARGOISM_LOCAL_MODEL = Join-Path $HOME 'Documents\ChatGPT\Argoism\.v2\r1-model'
$env:ARGOISM_R3_MCP = '1'
$env:ARGOISM_R4_MCP = '1'
$argsList = @('-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'prepare_r4_practice.py'))
if ($InstanceDir) { $argsList += @('--instance-dir', $InstanceDir) }
$out = & $Py @argsList
$info = $out | ConvertFrom-Json
Write-Host "Prepared R4 synthetic A0 instance: $($info.instance_dir)"
Write-Host "Project ID: $($info.project_id)"
Write-Host "Owner token file: $($info.owner_token_file)"
if (-not $NoStartServer) {
  $env:ARGOISM_HOME = $info.instance_dir
  Write-Host "Starting Argoism R4 workbench at http://127.0.0.1:$Port/ui/"
  & $Py -B -X utf8 -m uvicorn argoism.api:create_app --factory --host 127.0.0.1 --port $Port
}
