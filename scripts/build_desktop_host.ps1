param(
  [switch]$Offline
)
$ErrorActionPreference = 'Stop'
$ProductRoot = Split-Path -Parent $PSScriptRoot
$HostDir = Join-Path $ProductRoot 'desktop_host'
$LockPath = Join-Path $HostDir 'webview2.lock.json'
$Lock = Get-Content -Raw -Path $LockPath | ConvertFrom-Json
$VendorDir = Join-Path $HostDir ".vendor\webview2-$($Lock.version)"
$PkgPath = Join-Path $VendorDir "$($Lock.package).$($Lock.version).nupkg"
$ExtractDir = Join-Path $VendorDir 'extracted'
$OutDir = Join-Path $HostDir 'bin'
$IcoPath = Join-Path $ProductRoot 'frontend\brand\derived\argoism.ico'

if (-not (Test-Path $IcoPath)) {
  throw "Missing multi-resolution icon: $IcoPath (run python product/scripts/generate_brand_icons.py first)"
}

New-Item -ItemType Directory -Force -Path $VendorDir | Out-Null
if (-not (Test-Path $PkgPath)) {
  if ($Offline) { throw "Offline mode requested but pinned WebView2 SDK not cached at $PkgPath" }
  Write-Host "Downloading pinned $($Lock.package) $($Lock.version) from official NuGet..."
  Invoke-WebRequest -Uri $Lock.source_url -OutFile $PkgPath -UseBasicParsing -TimeoutSec 60
}

$ActualSha = (Get-FileHash -Path $PkgPath -Algorithm SHA256).Hash.ToLower()
if ($ActualSha -ne $Lock.sha256.ToLower()) {
  throw "WebView2 SDK SHA-256 mismatch! Expected $($Lock.sha256), got $ActualSha"
}

$CoreDll = Join-Path $ExtractDir 'lib\net462\Microsoft.Web.WebView2.Core.dll'
$WinFormsDll = Join-Path $ExtractDir 'lib\net462\Microsoft.Web.WebView2.WinForms.dll'
$LoaderDll = Join-Path $ExtractDir 'runtimes\win-x64\native\WebView2Loader.dll'
if (-not ((Test-Path $CoreDll) -and (Test-Path $WinFormsDll) -and (Test-Path $LoaderDll))) {
  if (Test-Path $ExtractDir) { Remove-Item -Recurse -Force $ExtractDir }
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  [System.IO.Compression.ZipFile]::ExtractToDirectory($PkgPath, $ExtractDir)
}

$Csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $Csc)) {
  throw ".NET Framework C# compiler not found at $Csc"
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutExe = Join-Path $OutDir 'ArgoHost.exe'
$SrcCs = Join-Path $HostDir 'ArgoHost.cs'
$Manifest = Join-Path $HostDir 'app.manifest'

& $Csc /nologo /optimize+ /target:winexe /platform:x64 `
  "/out:$OutExe" `
  "/win32icon:$IcoPath" `
  "/win32manifest:$Manifest" `
  "/reference:$CoreDll" `
  "/reference:$WinFormsDll" `
  /reference:System.dll `
  /reference:System.Drawing.dll `
  /reference:System.Windows.Forms.dll `
  /reference:System.Web.Extensions.dll `
  "$SrcCs"

if ($LASTEXITCODE -ne 0) {
  throw "ArgoHost.exe compilation failed with exit code $LASTEXITCODE"
}

Copy-Item -Force $CoreDll (Join-Path $OutDir 'Microsoft.Web.WebView2.Core.dll')
Copy-Item -Force $WinFormsDll (Join-Path $OutDir 'Microsoft.Web.WebView2.WinForms.dll')
Copy-Item -Force $LoaderDll (Join-Path $OutDir 'WebView2Loader.dll')
Copy-Item -Force $IcoPath (Join-Path $OutDir 'argoism.ico')

$ExeSha = (Get-FileHash -Path $OutExe -Algorithm SHA256).Hash.ToLower()
Write-Host "Built $OutExe (sha256=$ExeSha)"
