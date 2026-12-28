param([ValidateSet("practice","controlled")][string]$Mode,[switch]$CheckOnly,[switch]$Open,[switch]$Status,[switch]$Follow,[switch]$Stop,[string]$Id="",[int]$Seconds=300)
$ErrorActionPreference="Stop"
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8="1"
$env:PYTHONDONTWRITEBYTECODE="1"
$env:PYTHONNOUSERSITE="1"
$env:DVC_NO_ANALYTICS="1"
$env:GIT_TERMINAL_PROMPT="0"
$env:UV_OFFLINE="1"
foreach ($key in 'OPENAI_API_KEY','DEEPSEEK_API_KEY','GEMINI_API_KEY','GOOGLE_API_KEY','ANTHROPIC_API_KEY','CODEX_API_KEY','DATABASE_URL','PGHOST','ARGOISM_INSTANCE','ARGOISM_TOKEN','ARGOISM_DATABASE_URL','PYTHONHOME','ARGO_NATIVE_BOOT','ARGO_H_LAB') {
 [Environment]::SetEnvironmentVariable($key,$null,'Process')
}
if ($Mode -ne 'practice') {
 [Environment]::SetEnvironmentVariable('WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS',$null,'Process')
 [Environment]::SetEnvironmentVariable('ARGO_LIVE_DEVTOOLS',$null,'Process')
}
$cfg=Get-Content -LiteralPath ./build.json -Raw -Encoding UTF8|ConvertFrom-Json
$home64=$cfg.runtime
$env:PATH="$home64\git\cmd;$home64;$home64\service\Scripts;$env:PATH"
$env:PYTHONPATH="$PSScriptRoot;$($cfg.identity)"
$env:VIRTUAL_ENV="$home64\service"
$env:ARGO_RENDER_PY=$cfg.renderer
$env:ARGOISM_SCIENCE="$home64\python"
$env:ARGOISM_STATA=$cfg.stata
$env:ARGOISM_SKILLS="$home64\upstream"
$env:ARGO_LIVE_ROOT=$env:ARGO_R6_ROOT="$PSScriptRoot\Spaces"
$op=if($CheckOnly){'check'}elseif($Status){'status'}elseif($Follow){'follow'}elseif($Stop){'stop'}else{'open'}
if (!$Mode) {$Mode=if ($op -eq 'open') {'choose'} else {'controlled'}}
& "$home64\service\Scripts\python.exe" -B -m argoism.desktop64 $op $Mode "--id=$Id" "--seconds=$Seconds"
exit $LASTEXITCODE
