# P0b-B3 多格式数据与分区版本

## 首次启动

在产品目录准备 Python 3.12、uv、Git、Node 与 npm。DTA 转换、重建与 Stata 回归使用独立安装并获许可的本机 Stata 16 或更新版。以下 PowerShell 示例使用独立研究实例与端口。

```powershell
uv sync --locked --python 3.12
npm ci --prefix frontend
npm run build --prefix frontend
.\start.ps1 -Instance demo-b3 -Port 8766
```

若系统的 `npm.cmd` 无法调用，使用 `node <npm-cli.js 的实际路径> ci --prefix frontend` 和对应的 `run build` 命令。打开 [工作台](http://127.0.0.1:8766/ui/)，输入 `demo-b3/owner.token` 内的 Owner 凭证，点「初始化个人空间」。Stata 用户可以在「设置与备份」中点击「检测 Stata」，或选择本机已安装的可执行文件。

## 导入、授权和重跑

1. 在「多格式导入」选择 XLSX、Parquet、JSONL 或 DTA，填写来源与使用权说明，按实际情况标记虚构样本。点「读取导入预览」。XLSX 须明确选择工作表，填入数据表头所在行，然后重新预览。
2. 指定稳定主键，例如 `city_id,year`。需要按年度管理时填写 `year` 为分区字段，并确保它也是主键的一部分。预览中核对字段类型、样本和原件摘要，点击「Owner 确认并发布分析表」。旧入口仍可登记 CSV 和 DTA。在旧 DTA 字典点「从此原件生成分析表」可用已有原件生成 D1；在新字典点「读取原生 Stata 往返报告」。
3. 转到「会话与委托」，建立会话并指定行列范围。按需勾选「读取并下载原始切片」和「提交服务端计算」。只要计算时，授予 compute 即可。读取授权失效后，旧下载链接随之失效。
4. 在「运行与回执」选择 Python 分析或 Stata 受控回归。Stata 的模板是带截距、单解释变量、按指定字段聚类的 OLS。选择因变量、解释变量和聚类字段，点「预览 Stata do-file」。可使用公开 Table E 面板，字段分别为 `resident_population`、`post2020`、`area_id`。
5. 选择「正式重跑」并提交，检查冻结的数据、样本、代码和环境，再点「Owner 确认正式重跑」。成功后可审阅日志和结果。公开来源的正式结果可点击「接纳正式回执」。刷新后使用「查找已有运行」重新打开回执。

## CLI 示例

以下命令可直接登记仓库中的 F2 DTA。样本是虚构数据，使用 `id` 为主键。服务继续在另一个终端运行。

```powershell
$py = '.\.venv\Scripts\python.exe'
$b3 = @('-m','argoism','--instance','demo-b3','--port','8766')
$staged = & $py @b3 file stage tests/p0a/fixtures/original.dta --synthetic | ConvertFrom-Json
$request = @{
  file_token = $staged.file_token
  name = 'F2 DTA semantic checks'
  synthetic = $true
  source_note = 'Deterministic Argoism F2 fixture'
  options = @{ key_fields = @('id') }
}
$request | ConvertTo-Json -Depth 6 | Set-Content -Encoding utf8 b3-import.json
$preview = & $py @b3 formats preview --body b3-import.json | ConvertFrom-Json
$request.expected_hash = $preview.expected_hash
$request | ConvertTo-Json -Depth 6 | Set-Content -Encoding utf8 b3-import.json
$published = & $py @b3 formats confirm --body b3-import.json --key "b3-$($preview.expected_hash)" | ConvertFrom-Json
& $py @b3 dataset describe $published.snapshot_id
& $py @b3 formats verify-stata $published.snapshot_id
& $py @b3 formats export $published.d0_snapshot_id f2-original.dta
& $py @b3 formats export $published.snapshot_id f2-rebuilt.dta --rebuilt
```

将上例的 `file_token` 换成 `d0_snapshot_id` 可复用已登记原件。XLSX 可在 `options` 加 `sheet` 和 `header_row`，JSONL 和 XLSX 可按字段明确指定类型。沿用 [授权与 Python RunSpec 示例](P0a.md) 和 [Stata 请求示例](P0b-B2.md)，把快照 ID 换成新 D1。REST 使用同一请求体，路由为 `/api/v1/formats/import/preview` 和 `/api/v1/formats/import/confirm`。受限 MCP 使用既有 `dataset_describe`、`dataset_prepare_input` 和计算工具。

## 替换、恢复和备份

打开 D1 字典的当前版本，转到「变更发布」，选择「替换文件」，选用与原件格式、列顺序及类型相同的新文件，点击「创建并预演」。核对逐键差异和年度对象复用情况，再点「Owner 确认并发布」。从「历史版本」选「恢复 V… 为候选」可把旧版本作为新版本发布，历史快照可继续查阅。

```powershell
$copy = & $py @b3 backup create | ConvertFrom-Json
& $py @b3 backup restore (Join-Path 'demo-b3' $copy.backup_path) demo-b3-restored
.\start.ps1 -Instance demo-b3-restored -Port 8767
```

恢复要求目标目录为空，并验证备份文件和已封存对象的哈希。恢复服务使用新实例的 `owner.token`。若收到完整性错误，应保留原实例并改用核验过的备份。

## 支持范围

- XLSX 读取所选工作表的单元格和日期，隐藏行计入总数，REST 和 CLI 预览还显示隐藏行计数。含公式、宏、外部关系、数据区合并或错误单元格的输入会被拒绝。若 Excel 用 `00`、`000` 或带字面量的数字格式显示地区代码，请先把来源单元格存为实际文本，例如 `001`。普通小数格式如 `0.000` 会保留来源数值。
- Parquet 来源支持有符号整数、有限浮点、可支持精度内的十进制、布尔和 `date32` 日期。来源时间戳会被拒绝，包括无时区的 `timestamp[ms]`。嵌套值与外部行组也会被拒绝。DTA 转换仍支持已验收的 Stata 日期和毫秒时间戳。
- JSONL 必须每行一个 UTF-8 对象且列集合一致，允许字段顺序变化。预览使用文本编码显示超过 JavaScript 安全范围的整数及精确十进制。
- D0 下载验证原件字节。D1 重建的 DTA 可以有不同的文件哈希。原生比较验证其数据、缺失码与元数据。不能保真的 DTA 类型或名称会返回错误。切片用兼容 CSV 或带字段编码的 JSON。空字符串、普通缺失和扩展缺失分别保留。对受控计算无法安全投影的值，服务会拒绝。
