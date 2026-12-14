# 本机 Stata 首次使用

在产品根目录运行 `./start.ps1 -Instance instance-stata-demo`。在工作台的「设置与备份」填入该实例的 `owner.token`，点击「初始化个人空间」，再点击「检测 Stata」。首次安装前端和运行环境见 [Windows 安装说明](B1-Integration.md)。Stata 由研究者自行安装和授权。本批在 Windows Stata/MP 18 上实测，OLS 模板要求 Stata 16 或更新版。

自动发现顺序为 Owner 路径设置、`ARGOISM_STATA`、PATH、常见安装目录。自动检测失败时输入 Stata 可执行文件的完整路径，点击「应用路径设置」。留空并应用可恢复自动发现。恢复到另一台电脑后在目标电脑重新检测。运行超时默认 60 秒，管理员可在启动前通过 `ARGOISM_STATA_TIMEOUT_SECONDS` 配置 1 至 600 秒。已冻结的任务要求用原超时配置和原环境完成。

## 公开样本的探索与正式重跑

1. 在「资产目录」选择 `tests/p0a/fixtures/census_table_e_panel.csv`，再选择导入设置 `examples/stata/census.import.json`，点击「导入并封存」。
2. 打开「会话与委托」，填写研究用途并点击「创建会话」。将「所选列」设为 `area_id,year,resident_population,post2020`，勾选「提交服务端计算」，点击「授权给 Owner」。
3. 在「运行与回执」的「Stata 受控回归」选择因变量 `resident_population`、解释变量 `post2020`、聚类字段 `area_id`，点击「预览 Stata do-file」，核对代码和输入摘要，点击「提交 Stata 探索」。
4. 探索完成后，将模式切换到「正式重跑」，再次预览并点击「提交 Stata 正式重跑」。核对快照、样本、Git、代码和 Stata 摘要，点击「Owner 确认正式重跑」。完成后查看系数、聚类标准误、p 值和日志。审阅通过后点击「接纳正式回执」。
5. 刷新页面后重新提供 Owner 凭证，点击「查找已有运行」可回查结果。通过「设置与备份」创建一致备份，再在空目录恢复。

结果应为 102 项观测、51 个簇，2020 年指示变量的估计系数约为 445171.431373 人。数据来自 50 州和哥伦比亚特区的公开常住人口，地区编号为 Table E 顺序的三位字符。独立参考程序为 `tests/p0a/fixtures/census_table_e_reference.do`，输入文件名为 `panel.csv`。[美国人口普查局 Table E](https://www2.census.gov/programs-surveys/decennial/2020/data/apportionment/apportionment-2020-tableE.pdf)

## DTA 原件

在「资产目录」导入 `tests/p0a/fixtures/original.dta`，或从目录打开已有 DTA 快照。在「资产字典」点击「生成或读取 Stata 字典」，可按变量名、变量标签和值标签搜索。原件 SHA-256 及历史快照保留。原生核验在副本上另存重开。

## CLI 和委托

工作台「计算授权」中的 JSON 提供 `session_id`、`snapshot_id`、`grant_id` 和 `selector`。将这四项写入 `request.json`，加入 `outcome: "resident_population"`、`predictor: "post2020"`、`cluster: "area_id"` 和 `mode: "exploration"`。`selector` 与计算授权一致。以下命令在已启动的实例上执行，示例使用默认端口。

```powershell
$py = '.venv/Scripts/python.exe'
& $py -m argoism --instance instance-stata-demo stata detect
& $py -m argoism --instance instance-stata-demo stata preview --body request.json
& $py -m argoism --instance instance-stata-demo stata run --body request.json --key table-e-explore
& $py -m argoism --instance instance-stata-demo run results <RUN_ID>
& $py -m argoism --instance instance-stata-demo run logs <RUN_ID>
& $py -m argoism --instance instance-stata-demo stata dictionary <SNAPSHOT_ID> --build
& $py -m argoism --instance instance-stata-demo stata dictionary <SNAPSHOT_ID> --query 未采集
```

正式请求采用 `mode: "formal"`，可通过 `exploration_run_id` 关联同一快照和样本的成功探索。提交时可携带预览返回的 `preview_hash` 作为 `expected_preview_hash`。Owner 用 `run confirm <RUN_ID> --body confirm.json` 确认，确认文件中的 `expected_input_hash`、`expected_code_hash`、`expected_env_hash` 来自该运行状态。接纳或拒绝使用 `run accept <RUN_ID> --body receipt.json`，提供 `expected_receipt_hash`、`decision` 和 `reason`。取消使用 `run cancel <RUN_ID>`。

MCP 启动时使用 `python -m argoism.mcp_server --url http://127.0.0.1:8765/api/v1 --stata`，将委托令牌保存在进程环境变量 `ARGOISM_DELEGATE_TOKEN`。`stata_ols` 通过计算授权预览和提交固定模板，正式执行需 Owner 确认。虚构运行可用于研究流程验证，正式接纳要求公开非虚构资料。

`python -m argoism --instance instance-stata-demo backup create` 返回备份路径。用 `python -m argoism backup restore <BACKUP_PATH> <EMPTY_DIRECTORY>` 恢复。目标实例使用重新生成的 Owner 凭证。

## 公开数据与工程参考

已封存的 `census_table_e_source.tsv` 记录 Table E 的地区及原表两列人口，SHA-256 为 `de73d4dc613f851275b268c93e07ed4b806495ff3a5c8258022338da47dab215`。规范化 CSV 的 SHA-256 为 `ac1494afbe1b8bed86f6eab288674033ac79fa4322a61c28f9b14b8304ab231b`。2026-12-11 从官方 PDF 表格文本提取，保留 50 州及哥伦比亚特区，排除波多黎各和汇总行，去除千位分隔符后转成长表。验收重新由原表列生成并核对 CSV。命令行请求官方 PDF 与 XLSX 返回 HTTP 403，本次来源摘要对应提取表文本。 [美国人口普查局再利用说明](https://www.census.gov/about/policies/citation.html)

工程组织参考 Chen Zhu 的 `codex-stata-for-economists` 提交 `89559254db74eaabb4e7b224c338c31454c2f027`，采用独立作业目录、冻结脚本和可追溯结果。适配代码及验收 do-file 为本项目实现。[上游目录与 MIT 声明](https://github.com/maxwell2732/codex-stata-for-economists/blob/89559254db74eaabb4e7b224c338c31454c2f027/README.en.md)
