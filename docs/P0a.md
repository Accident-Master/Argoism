# P0a 本机试用

在产品仓根目录运行以下 PowerShell 命令。运行示例只需要本机 Python 3.12、Git、Node.js 和浏览器。真实 Codex 演示另需已登录的 Codex CLI。

```powershell
uv --no-config sync --locked --python 3.12
npm ci --prefix frontend
npm run build --prefix frontend
.venv\Scripts\python.exe -m argoism serve --instance demo
```

打开 `http://127.0.0.1:8765/ui/`。在另一窗口用 `Get-Content .\demo\owner.token` 读取实例的 Owner 凭证，填入「设置与备份」的「Owner 凭证」，点「初始化个人空间」。凭证框只保存在当前页面内，刷新后重新填写。

## 导入、发布 V2 和运行示例

1. 在「资产目录」将资产命名为 `F1 示例`，选择 [cities.csv](../tests/p0a/fixtures/cities.csv)，保留默认主键 `city_id,year` 和「虚构样本」。点「导入并封存」，资产字典显示 V1。
2. 打开「变更发布」，保留「逐键补缺」及默认主键 `{"city_id":"C02","year":2021}`、字段 `gdp`、新值 `220`。点「创建并预演」，核对差异后点「Owner 确认并发布」。刷新后可在该页点「查找待审候选」，打开此前已保存的预演；在「资产字典」的历史版本中可以用「恢复 V1 为候选」另建恢复 PR。
3. 在「会话与委托」输入研究用途（例如 `示例运行`），点「创建会话」。将页面所示工作区相对路径代入下面的 `$workspace`，把示例脚本复制到新工作区。保留所选列 `city_id,year,gdp`，「限定城市」留空，勾选「提交服务端计算」并点「授权给 Owner」。

```powershell
$workspace = 'workspaces/将此段替换为页面所示的工作区 ID'
Copy-Item .\tests\p0a\fixtures\analyze.py (Join-Path (Join-Path .\demo $workspace) 'analysis.py')
```

4. 打开「运行与回执」，点「冻结工作区」，再点「提交正式重跑」。核对界面上的输入、代码、环境摘要，点「Owner 确认正式重跑」。点「读取运行」直到状态为 `succeeded`，结果应为 `{"count":4,"sum":630}`。虚构回执可查看，正式接纳按钮禁用。刷新后可通过「查找已有运行」重新打开该结果。
5. 打开「设置与备份」，点「创建一致备份」。把界面返回的相对备份路径填到以下命令，恢复到新的 `demo-restored` 目录，然后启动恢复实例。

```powershell
$backupPath = 'backups/将此段替换为页面返回的备份路径'
.venv\Scripts\python.exe -m argoism backup restore (Join-Path .\demo $backupPath) .\demo-restored
.venv\Scripts\python.exe -m argoism serve --instance demo-restored --port 8766
```

在 `http://127.0.0.1:8766/ui/` 使用 `demo-restored/owner.token` 中的新凭证，通过「查找已有运行」读取已恢复的结果。

## Codex 委托与授权

在「会话与委托」选择绑定的快照，点「签发委托」。分别选择「读取并下载原始切片」和「提交服务端计算」，按用途授权。委托凭证只在签发时返回。C01 演示可将所选列设为 `city_id,year,gdp`、限定城市设为 `C01`，给同一个委托授予两项能力。预期可读两行并计算出 GDP 合计 210。刷新后通过「查找已有会话」打开会话，可选择已有委托或点「撤销委托」立即终止其后续访问。

通过环境变量 `ARGOISM_DELEGATE_TOKEN` 把委托凭证交给 Codex 启动进程。在产品仓根目录配置 stdio 命令，使用项目独立 Python。

```powershell
.venv\Scripts\python.exe -m argoism mcp serve --url http://127.0.0.1:8765/api/v1
```

`dataset_prepare_input` 使用下载授权可返回小切片的 CSV，使用计算授权返回冻结输入所需的摘要。`run_submit` 接收 RunSpec v1，输入采用计算授权，必须匹配 `view_hash`、`dictionary_hash`，代码和环境取自检查点响应。委托可提交正式请求，Owner 在界面核对摘要、确认启动并决定正式回执。取消和接纳通过 REST、CLI 或 Owner 界面操作。

## CLI 与发布验收

服务运行后，以下命令可核对实例、运行和一致备份。API 命令默认从实例目录读取 Owner 凭证，委托命令使用全局选项 `--as-delegate`。需要结构化输入的命令使用 `--body FILE` 传入 JSON，对照各命令的 `--help`。

```powershell
# 使用 CLI 初始化空实例时，执行下列 init 命令。
.venv\Scripts\python.exe -m argoism --instance demo init --personal
.venv\Scripts\python.exe -m argoism --instance demo catalog search "F1 示例"
.venv\Scripts\python.exe -m argoism --instance demo run status --help
.venv\Scripts\python.exe -m argoism --instance demo backup create
```

已登录真实 Codex CLI 且安装 Chrome 的机器可从产品仓执行注册表验收。

```powershell
.venv\Scripts\python.exe tools/verify_p0a.py --registry ../Argoism_Module1_v1.2/dev/test_registry.json --evidence "$env:TEMP/argoism-p0a-evidence"
```

正式接纳测试另用公开的美国 2020 年人口普查汇总事实。其 UTF-8/LF 原件 SHA-256 为 `dfa854aacbabc150677979381626bd47f0fae2e877f76a026b5ea157c2536517`。
