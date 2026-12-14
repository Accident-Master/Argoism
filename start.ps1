param(
    [string] $Instance = 'instance',
    [int] $Port = 8765
)

$previousCache = $env:DVC_SITE_CACHE_DIR
$previousPath = $env:Path
$previousGitConfigCount = $env:GIT_CONFIG_COUNT
$gitConfigIndex = [int] $previousGitConfigCount
$gitKeyName = "GIT_CONFIG_KEY_$gitConfigIndex"
$gitValueName = "GIT_CONFIG_VALUE_$gitConfigIndex"
$previousGitKey = [Environment]::GetEnvironmentVariable($gitKeyName)
$previousGitValue = [Environment]::GetEnvironmentVariable($gitValueName)
Push-Location -LiteralPath $PSScriptRoot
try {
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        throw 'Argoism requires a project .venv built from uv.lock with Python 3.12.'
    }
    if (-not (Get-Command git.exe -ErrorAction SilentlyContinue)) {
        $codexGit = Get-AppxPackage -Name 'OpenAI.CodexPrimaryRuntime*' -ErrorAction SilentlyContinue |
            Sort-Object Version -Descending |
            ForEach-Object { Join-Path $_.InstallLocation 'dependencies\native\git\cmd\git.exe' } |
            Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
            Select-Object -First 1
        if (-not $codexGit) {
            throw 'Argoism requires Git on PATH for workspace creation and checkpoints.'
        }
        $env:Path = "$(Split-Path -Parent $codexGit);$env:Path"
    }
    if (-not $env:DVC_SITE_CACHE_DIR) {
        $env:DVC_SITE_CACHE_DIR = Join-Path $env:LOCALAPPDATA 'Argoism\DVC'
    }
    [Environment]::SetEnvironmentVariable($gitKeyName, 'core.longpaths')
    [Environment]::SetEnvironmentVariable($gitValueName, 'true')
    $env:GIT_CONFIG_COUNT = [string] ($gitConfigIndex + 1)
    & $python -m argoism serve --instance $Instance --port $Port
    $serverExitCode = $LASTEXITCODE
} finally {
    Pop-Location
    $env:DVC_SITE_CACHE_DIR = $previousCache
    $env:Path = $previousPath
    $env:GIT_CONFIG_COUNT = $previousGitConfigCount
    [Environment]::SetEnvironmentVariable($gitKeyName, $previousGitKey)
    [Environment]::SetEnvironmentVariable($gitValueName, $previousGitValue)
}

exit $serverExitCode
