# B1 Windows 集成与验收

批准的 P0a 提交 `0da60e4638456457fef0ee4f9db55843c47e01e8` 与历史 B1 候选 `e94f87a053f41e9deb7835daf15da9625a5d4ae1` 用作历史引用。本机从已核验恢复输入建立新 Git 根 `d1867acf77a1253d93d2cf7503b37f1d27326fc4`，随后独立应用技术复审通过的补丁。工作目录按恢复清单核验原始字节，提交中的文本依照 `.gitattributes` 采用 LF。

在项目父目录用 PowerShell 设置本机工具路径，然后进入一个空目录中的产品检出。

```powershell
$root = (Get-Location).Path
$spec = Join-Path $root 'Argoism_Module1_v1.2'
$npmCli = Join-Path $root '.restore-npm/bin/npm-cli.js'
$uv = Join-Path $root '.restore-runtime/uv.exe'
$python = (Get-Item (Join-Path $root '.restore-runtime/python/*/python.exe')).FullName
$scratch = Join-Path $env:LOCALAPPDATA ('argoism-accept-' + [guid]::NewGuid().ToString('N').Substring(0,8))
git -c core.longpaths=true clone --no-local --config core.longpaths=true (Join-Path $root 'argoism') $scratch
Set-Location $scratch
& $uv --no-config sync --locked --python $python
node $npmCli ci --prefix frontend
node $npmCli run build --prefix frontend
```

验收要求干净检出，并把证据写到检出之外。A-10 使用本机 Chrome 和已登录的 Codex CLI。

```powershell
$evidence = $scratch + '-evidence'
.venv\Scripts\python.exe tools/verify_b1.py --registry (Join-Path $spec 'dev/p0b_b1_test_registry.json') --evidence $evidence --npm-cli $npmCli
.venv\Scripts\python.exe tools/verify_p0a.py --registry (Join-Path $spec 'dev/test_registry.json') --evidence $evidence --npm-cli $npmCli
```

验收工具记录 Git HEAD，校验逐项与联跑使用同一个干净检出。已将 npm 加入 PATH 的电脑可省略 `--npm-cli`。

实际产品启动时，在原项目的 `argoism` 目录运行 `.\start.ps1`。默认实例是同目录的 `instance`，默认访问地址为 `http://127.0.0.1:8765/ui/`。在已有服务正常运行时可直接打开该地址；需要重启时先结束原服务。
