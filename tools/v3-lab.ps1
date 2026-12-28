param([int]$Port=8843)
$ErrorActionPreference='Stop'
$repo=Split-Path $PSScriptRoot
$lab=Split-Path $repo
$root=Split-Path $lab
$env:PYTHONPATH=$repo
$env:PYTHONUTF8='1'
$env:ARGOISM_LEAN="$root/.v1/lean-4.19.0-windows/bin/lean.exe"
$env:ARGOISM_SKILLS="$lab/upstream"
$env:ARGOISM_SCIENCE="$lab/python"
$python="$root/argoism/.venv/Scripts/python.exe"
$instance=Join-Path $lab ("practice-"+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $instance|Out-Null
Push-Location $repo
try {
    Write-Host "http://127.0.0.1:$Port/ui/"
    Write-Host "Local owner file: $instance/owner.token"
    & $python -m argoism serve --instance $instance --port $Port
} finally {Pop-Location}
