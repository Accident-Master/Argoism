# P0b-B4 研究主库与拟面板

## 第一次打开

在产品目录运行以下命令，使用专用的示例实例和端口。需要 Python 3.12、uv、Git、Node 与 npm。Stata 回归使用已有许可的本机 Stata。

```powershell
uv sync --locked --python 3.12
npm ci --prefix frontend
npm run build --prefix frontend
.\start.ps1 -Instance demo-b4 -Port 8768
```

打开 [工作台](http://127.0.0.1:8768/ui/)，输入 `demo-b4/owner.token` 中的凭证，点击「初始化个人空间」。在「设置与备份」可点「检测 Stata」。若 `npm.cmd` 不可用，可改用 `node <npm-cli.js 实际路径> ci --prefix frontend`，构建同理。

本项目的 Windows 恢复环境已备有 uv 和 npm CLI。若系统找不到上述命令，请在产品目录使用以下命令启动。启动后保留此终端。

```powershell
$python = Get-ChildItem ../.restore-runtime/python/*/python.exe | Select-Object -First 1
& ../.restore-runtime/uv.exe sync --locked --python $python.FullName
node ../.restore-npm/bin/npm-cli.js ci --prefix frontend
node ../.restore-npm/bin/npm-cli.js run build --prefix frontend
.\start.ps1 -Instance demo-b4 -Port 8768
```

## 示例一 · 建立城市研究主库并重跑

1. 在「资产目录」选择 `examples/cda/authority.csv`，同时加载「字典与导入设置 JSON（可选）」中的 `examples/cda/authority.json`，点击「导入并封存」。模板要求 GDP 的单位为亿元，人口为万人。
2. 在「多格式导入」选择 `examples/research/f1-cities.jsonl`，资产名称填写 `F1 城市属性`，勾选虚构样本。填写来源说明，主键填写 `city_id`。点击「读取导入预览」和「Owner 确认并发布分析表」。
3. 打开「研究主库」，点「载入 F1 合并与滞后配方」。填写「研究主库名称」与「构造说明」。点「查找来源资产」，分别给 `main` 选择 F1 权威城市面板、给 `cities` 选择 F1 城市属性。每选一份都点「使用来源快照」。选择的是当前已发布快照。配方中会保留具体 ID。
4. 点「保存脚本候选」和「预演冻结配方」。核对匹配损失、逐键差异以及脚本、输入、环境和输出摘要。任何匹配损失都需单独确认。填写「发布说明」，点「Owner 确认发布主库」。刷新后用「查找脚本候选」找回记录。
5. 在「资产字典」打开 F1 权威表，记下 V1 快照 ID。前往「变更发布」，以「逐键补缺」填主键 `{"city_id":"C02","year":2022}`、字段 `gdp` 和新值 `220`。点「创建并预演」，在「发布前影响预览」核对下游字段、视图和历史运行，再点「Owner 确认并发布」。记下 V2 ID。
6. 回到「研究主库」重开已发布候选。在「变量血缘与重新分析」填权威表的 V1 与 V2 ID，点「比较版本影响」，再点「用新来源重建当前配方」。审阅新来源，重新保存、预演并发布。应只看到 C02/2022 的 GDP 与人均 GDP、C02/2023 的上年 GDP 三个业务值变化。若有多份来源推进，可在保存前显式更新配方中的每个来源。选择 `lag_gdp` 查询上一年 GDP 的来源和字段修订。
7. 点「使用此主库创建分析会话」，填写用途，创建会话。在所选列填 `city_id,year,gdp,group_flag`，授予 Owner「提交服务端计算」。转到「运行与回执」，选 Stata 的 GDP、`group_flag` 与 `city_id`，设置「正式重跑」并预览 do-file。提交后核对数据、代码和环境摘要，点「Owner 确认正式重跑」。应显示 30 项观测、5 簇。通过「查找已有运行」可重新打开回执。示例属于虚构数据，可验证正式流程，无法接纳为正式研究结论。

旧 D2 能查看血缘和回执，也可按原锁复算。对新正式运行，服务要求当前 D2 和全部权威来源仍为当前版本。

「比较版本影响」按已记录的字段依赖判断。Python 运行的 `values` 表示读值，`sample` 表示筛选样本，`mentions` 表示仅在说明中提到。缺少依赖声明且选取了变更字段时，结果显示「依赖未知，待复核」。Stata 取模板实际使用的因变量、解释变量和聚类字段。按列提示涉及的运行后，可用独立重跑核对数值变化。

## 示例二 · 从两波调查构造拟面板

在「多格式导入」发布 `examples/research/f2-waves.jsonl`，标记为虚构，主键填 `sample_id,wave`。在「研究主库」载入「F2 拟面板配方」，将发布后的快照选作 `survey`。保存和预演后核对四组各 2 条有效观测、每组权重和 4，再确认发布。

| 波次 | 群组 | 加权均值 |
|---|---|---:|
| 1 | X | 17.5 |
| 1 | Y | 7.0 |
| 2 | X | 27.5 |
| 2 | Y | 9.0 |

每波的样本号在波内唯一。同号可来自不同受访者，不能用两波的群组平均数推断个人变化。缺失观测计入总数并从有效加权项中排除，缺失、零或负权重会使构造失败。

## CLI、REST 与委托

运行服务后，在产品根目录的另一个终端使用同一实例。下例使用与工作台相同的 Script Data PR 合约。可从工作台「配方及来源 JSON」复制 `recipe` 和 `sources`，保存为 `recipe.json`，再加入 `kind:"script"`、`name`、`reason`。修订原主库时额外填写 `dataset_id` 和 `base_snapshot_id`。

```powershell
$py = '.\.venv\Scripts\python.exe'
$b4 = @('-m','argoism','--instance','demo-b4','--port','8768')
$change = & $py @b4 datapr create --body recipe.json | ConvertFrom-Json
$review = & $py @b4 datapr preview $change.candidate_id | ConvertFrom-Json
$review.report
$review.diff
@{expected_base=$review.base_snapshot_id; expected_hash=$review.bound_hash;
  accept_loss=$false; reason='已审阅来源、规则和差异'} |
    ConvertTo-Json | Set-Content -Encoding utf8 confirmation.json
$published = & $py @b4 datapr confirm $change.candidate_id --body confirmation.json | ConvertFrom-Json
& $py @b4 research candidates
& $py @b4 research lineage $published.snapshot_id lag_gdp
& $py @b4 research reconstruct $published.snapshot_id
& $py @b4 run results <运行ID>
```

比较同一资产的两个快照可用 `research impact`，声明截面、面板、重复截面或拟面板可用 `research structure <快照ID> --body structure.json`。面板声明示例为 `{"kind":"panel","entity":["city_id"],"wave":"year"}`。REST 使用 `/api/v1/changes` 创建、预演和确认，以及 `/api/v1/research/snapshots/{id}` 下的 `fields/{field}/lineage`、`impact?after={id}` 和 `reconstruct`。

有 `change` 权限的 MCP 委托可以调用 `datapr_create` 与 `datapr_preview`。每个输入需要自己的计算授权以及匹配的 `selector`，并绑定到同一会话。计算权限不会返回切片字节或可逆的配方差异。Owner 可以查看完整预演与确认。只授权某一年时，按年滞后会要求在会话中显式扩展前期范围。D3 继续分别授予下载和计算能力。Python 可在 RunSpec v1 的 `research_dependencies` 内按输入名声明参与取值、样本筛选或仅提及的字段，未知依赖会显示待复核。

## 离线恢复与支持范围

```powershell
$archive = & $py @b4 backup create | ConvertFrom-Json
& $py @b4 backup restore (Join-Path 'demo-b4' $archive.backup_path) demo-b4-restored
.\start.ps1 -Instance demo-b4-restored -Port 8769
```

恢复到空目录后，使用恢复目录的 Owner 凭证。读回两代主库及各自回执，也可以使用「按原锁重建」。环境锁及任何引用对象无法核对时，重建会报告错误。

本批输入为已发布的 D1 CSV 或有类型表。DTA 请先由 B3 转换成 D1，扩展缺失或 Stata 空字符串语义不能在 B4 保真时会定位拒绝。支持受控联接、选列改名、筛选、比值、单位换算、年度滞后及加权汇总，精确数值计算要求整数或精确十进制。每份配方最多 8 份来源、24 步，每份来源及输出数据文件上限各 16 MiB。表格上限为 50,000 行、128 列、250,000 个单元格。执行器在步骤间和输出时检查 25 秒预算。差异最多审阅 10,000 个变更单元格，预览表展示前 20 行。上游更新后由 Owner 选择来源、重新预演并确认。
