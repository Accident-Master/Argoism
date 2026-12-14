# P0b-B1 两份数据对齐与正式重跑

从产品仓根目录运行。示例用独立实例，包含完整的 F1 虚构城市面板。

```powershell
uv --no-config sync --locked --python 3.12
npm ci --prefix frontend
npm run build --prefix frontend
.venv\Scripts\python.exe -m argoism serve --instance cda-demo
```

## 工作台

1. 打开 `http://127.0.0.1:8765/ui/`。在设置填入另一窗口用 `Get-Content .\cda-demo\owner.token` 读取的本机凭证，点「初始化个人空间」。
2. 在「资产目录」选 [authority.csv](../examples/cda/authority.csv) 和 [authority.json](../examples/cda/authority.json)，点「导入并封存」。返回目录，重复导入 [external.csv](../examples/cda/external.csv) 和 [external.json](../examples/cda/external.json)。JSON 会填写名称、主键、来源和字段字典。
3. 打开「CDA 对齐」，点「查找已发布快照」，选两份样表的 V1，按「授予两侧读取并提议映射」。检查 GDP 的万元换算和被拒的两种口径，填「确认依据」，点「Owner 确认映射并比较」。保留相对容差 `0.005` 和 C01 的 2020–2021 年人均 GDP 定义。可用「导出差异报告」保存带版本、授权范围与逐键结果的 JSON。
4. 点「提交外部探索」，在运行页点「读取运行」，检查最终结果 `observations=28`、人均 GDP 变化 **−100 元/人**。如需先核实未审批的新增观测不会进入正式分析，可回 CDA 页读取当前权威版本并提交 V1 正式重跑。完成后应为 29 项，有效年度截至 2025，变化为 **0**。
5. 回到「CDA 对齐」，在 GDP 差异里勾选 C02 / 2022 和 C01 / 2026，填修订理由，点「生成反向 Data PR」。确认预演中的补缺 **220 亿元** 和新增 **160 亿元**，再按「Owner 确认并发布」。资产字典可以查看 V1 和 V2。
6. 回到「CDA 对齐」，点「读取当前权威版本」和「提交权威 V2 正式重跑」。在运行页核对来源字段 `gdp`、`population` 及哈希，点「Owner 确认正式重跑」，再读取结果。V2 应有 **31 项有效观测**，有效年度截至 2026，C01 人均 GDP 变化为 **0**。虚构结果生成独立回执，正式证据接纳禁用。

比较的分母是有效的权威单元格数。零或低于近零阈值时，报告保留绝对差，标记相对差为未定义。政策年份用整数严格相等。报告与导出都重新核验两侧下载授权。正式重跑以选定的当前权威版本为唯一输入，沿用已确认的分析代码，从两列冻结输入重算人均 GDP。

## CLI

服务运行后，用现有 `file stage` 和 `dataset import` 导入两份样表。把暂存响应的 `file_token` 加进对应 JSON 后，交给 `dataset import --body`。以下为其后的命令顺序，均从产品仓根目录运行。将 `--instance cda-demo` 放在 `cda`、`datapr` 或 `run` 前。

| 命令 | 请求 JSON 所需内容 |
|---|---|
| `cda access --body pair.json` | `authority_snapshot_id` 和 `external_snapshot_id`。响应含会话 ID 和两项下载授权 ID。 |
| `cda suggest --body access.json` | 原样使用上一条的响应。 |
| `cda confirm --body mapping.json` | 在 access 响应中加入 `keys`、`measures`、`reason` 和可选 `analysis`。两组映射都提交 `authority_field` 与 `external_field`。指标还可提交 `policy` 和 `tolerance`，从候选中核对。 |
| `cda report ALIGNMENT_ID --body grants.json --output difference.json` | `session_id`、`authority_grant_id` 和 `external_grant_id`。省略 `--output` 时输出 JSON。 |
| `cda adopt ALIGNMENT_ID --body adoption.json` | 加入 `expected_report_hash`、`fill`、`add`、`reason`。GDP 补缺用 `"fill":[{"key":{"city_id":"C02","year":"2022"},"measure":"gdp"}]`，新增整行用 `"add":[{"city_id":"C01","year":"2026"}]`。发布来源分别记录补缺的键与指标、以及新增的行键。 |
| `datapr preview CANDIDATE_ID` 然后 `datapr confirm CANDIDATE_ID --body approval.json` | 确认请求填旧权威 `expected_base`、预演的 `expected_hash` 和理由。 |
| `cda run ALIGNMENT_ID --body analysis-run.json` | 在 grants JSON 中加入 `mode`、`expected_report_hash`、`expected_snapshot_id`。探索用外部 V1，formal 用当前权威发布版。 |
| `run confirm RUN_ID --body run-approval.json` 然后 `run results RUN_ID` | 正式确认使用提交响应的 `input_manifest_hash`、`code_hash` 和 `env_hash`，分别填入 `expected_input_hash`、`expected_code_hash` 和 `expected_env_hash`。 |

F1 的 `analysis` JSON 为 `{"numerator":"gdp","denominator":"population","city":"C01","from_year":2020,"to_year":2021}`。用 `python tools/build_f1_cda.py --check` 校验样表和字典的固定字节。各门禁的真实命令由 [B1 注册表](../../Argoism_Module1_v1.2/dev/p0b_b1_test_registry.json) 提供。
