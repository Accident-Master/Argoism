<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/cover-dark.svg">
  <img src="docs/assets/readme/cover-light.svg" width="100%" alt="Argoism · 从研究问题到可复核的证据。同一样本分别交给 Stata、Python 与独立 Stata 参考程序核验。">
</picture>

<p align="center">
  <strong>面向经济学、管理学与社会科学的 AI 研究工作台</strong><br>
  <sub>R6.4-R1　 · 　本地优先　 · 　研究原型　 · 　Windows</sub>
</p>
<p align="center">
  <a href="#快速上手">快速上手</a>　·　<a href="#核心能力">核心能力</a>　·　<a href="docs/R6.4-R1.md">三路核验</a>　·　<a href="#开源生态与致谢">开源生态</a>　·　<a href="LICENSE">MIT License</a>
</p>

**一张回归表里的系数，能追溯到哪一版数据、哪段程序、哪一次研究决定？**

Argoism 把数据版本、研究计划和计算回执放进同一个工作台。研究者确定问题、样本和预算，Agent 在获准范围内拟定任务、编写程序、跟进执行。需要改口径时，你可以暂停、查看修订差异，再决定是否继续。过去的结果仍指向当时实际运行的版本。

<details>
<summary>English overview</summary>

Argoism is a local-first research workbench for empirical economics and the social sciences. Researchers set the question and scope. Agents can propose task graphs and code through structured tools. The workbench tracks data revisions, execution receipts and the evidence behind a result.

The Windows source demo uses synthetic data and requires no paid model API. The fixed panel study compares Stata, Python and an independent Stata reference program. Optional Lean 4 checks cover specific formal claims. [Verification notes](docs/R6.4-R1.md) describe the scope of the public evidence.

</details>

## 从一格数据开始

在随仓的[城市面板](tests/p0a/fixtures/cities.csv)中，C02 的 2021 年 GDP 为空。输入 `220`，拖动分隔线比较原版与草稿。确认发布后，V2 只改这一格，人口仍为 21。切回 V1，原来的缺失值仍在。

[![Argoism 工作台实拍。左侧对照城市面板，右侧显示 GDP 从缺失到 220，下方展示数据完整度与版本演进。](docs/assets/readme/cities-compare.png)](docs/assets/readme/cities-compare.png)

<sub>本地浏览器工作台 · 虚构城市样本 · 点击图片查看原图。220 是练习指定值，实际研究应记录修订依据。</sub>

## 核心能力

| 研究环节 | 可以做什么 | 深入了解 |
| --- | --- | --- |
| **管理资料** | 维护面板、数据字典、访谈和编码记录。追踪源表变动对下游指标的影响。 | [研究主库](docs/P0b-B4.md) · [混合研究](docs/P0b-B5.md) |
| **委托 Agent** | 通过 CLI、MCP 或 SDK 提交计划和代码，按任务依赖并行执行。研究者查看进度、暂停或退回修订。 | [协同研究](docs/R6.md) · [SDK](sdk/README.md) |
| **估计与复算** | 在固定面板试验中，用同一份冻结样本比对 Stata 主估计、Python 复算和独立 Stata 参考程序。 | [核验方法](docs/R6.4-R1.md) |
| **检查理论** | 用可选的 Lean 4 核验特定命题，例如有限选择集上偏好关系与效用表示的条件。 | [选择理论](argoism/Choice.lean) · [残差命题](argoism/Residual.lean) |
| **交付成果** | 在支持的研究路径中生成 Word 草稿、矢量图、精确数值表和证据包。调整排版可另存新稿。 | [材料与版本](docs/R6.2.md) |

**协同的范围由研究路径决定。** 在自主研究中，Agent 可通过工具提交任务图和程序，无需模拟鼠标键盘。在受控面板试验中，研究者本人批准固定方案，获准跟随的助手只接收进度，不读取原表或估计值。

### 如何判断一次核验通过

在一次**合成企业面板**试验中，217 行记录经缺失和单例剔除后，留下 215 个观测、36 个企业簇。三路程序对 10 个变量的系数、标准误、双侧 p 值和置信区间上下限逐项比较，**150 对数值均在容差内**。

如果主表与摘要方向相反，或回执与批准时的输入不符，即便文件齐全，整体核验也会失败。R6.4-R1 的 39 个异常测试均按预期被拒绝。[查看测试范围和证据边界 →](docs/R6.4-R1.md)

> 计算一致性回答“同一设定能否得到相符的结果”。因果识别还需要研究设计与识别假设。Lean 证明只覆盖写入命题的前提和结论。

## 快速上手

先运行 **Windows 本地浏览器练习**。准备 Git、uv、Python 3.12 和带 npm 的 Node.js。这个练习无需 Stata、Lean 或付费模型。

**1 · 在 PowerShell 中安装和构建**

```powershell
git clone https://github.com/Accident-Master/Argoism.git
cd Argoism
uv sync --locked --python 3.12
npm ci --prefix frontend
npm run build --prefix frontend
```

**2 · 创建独立练习空间**

```powershell
$trial = Join-Path $env:TEMP ("Argoism-" + [guid]::NewGuid())
Write-Output $trial
.\start.ps1 -Instance $trial -Port 18765
```

保留终端，打开 [本机工作台](http://127.0.0.1:18765/ui/)。首次点击 **初始化个人空间**，从终端显示的练习目录打开 `owner.token`，将内容粘贴到本机的 **Owner 凭证**，点击 **进入工作台**。请勿提交或分享该文件。

**3 · 试一次版本对照**

1. 在 **工作台 → 导入资料** 展开 **导入 A0 数据**。名称填“城市年度面板”，选择 `tests/p0a/fixtures/cities.csv`。
2. 保留主键 `city_id,year`，点选 **虚构样本**，点击 **导入并封存**。从工作台打开刚发布的资产。
3. 点击 **定位缺失值**，输入 `220` 并回车。选择 **对照 → 查看变更预览 → 确认发布为 V2**。核对完整度由 93.75% 变为 100%。

按 Ctrl+C 停止本次服务。下次复用原目录即可查看历史，重新生成 `$trial` 会创建另一份练习空间。

<details>
<summary><strong>桌面研究、外部 Agent 与团队环境</strong></summary>

以上步骤启动浏览器版数据练习。原生工作区还需要 WebView2、对应运行环境和本机配置。仓库不附带预配置桌面包、真实研究数据、个人凭据或 Stata 授权。部分历史指南中的专用启动器只适用于已部署环境。

- [数据工作台](docs/V3.md) · [经济学研究练习](docs/V1.md) · [研究协议](docs/research.protocol.v1.json)
- [Agent 接入](docs/R6.md) · [本机研究](docs/R6.3.md) · [个人与团队](docs/P0b-B6.md)
- [受控面板研究](docs/R6.4-R1.md) · [示例](examples/) · [全部文档](docs/)

</details>

## 发展路线

我们希望把研究资料、实证证据和理论命题长期关联起来。下一步关注三个问题。

- **研究协同**　怎样让研究者随时介入，并在中断后回到同一个任务？
- **理论与数据**　怎样记录理论变量与观测指标之间的差距，让竞争解释可以比较？
- **自主研究评测**　怎样同时衡量复现质量、错误发现与成本，并保留失败、反向和不显著结果？

欢迎在 [Issues](https://github.com/Accident-Master/Argoism/issues) 分享能公开复现的案例。请使用虚构样本，避免附上私有数据、访问密钥或原始研究记录。

## 开源生态与致谢

<details>
<summary>依赖、许可证与研究工具</summary>

| 开源组件 | 在 Argoism 中的作用 | 许可 |
| :--- | :--- | :---: |
| [DVC](https://github.com/treeverse/dvc) | 封存快照对象、管理数据版本 | Apache-2.0 |
| [Apache Arrow](https://github.com/apache/arrow) | 读写 Parquet 等结构化分析表 | Apache-2.0 |
| [SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy) · [Alembic](https://github.com/sqlalchemy/alembic) | 数据库访问、表结构迁移 | MIT |
| [FastAPI](https://github.com/fastapi/fastapi) | 提供本机研究服务接口 | MIT |
| [React](https://github.com/react/react) · [Dagre](https://github.com/dagrejs/dagre) | 构建桌面交互、研究任务图 | MIT |
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | 向获准 Agent 提供工具接口 | MIT |
| [python-docx](https://github.com/python-openxml/python-docx) | 生成可编辑 Word 研究报告 | MIT |
| [Lean 4](https://github.com/leanprover/lean4) | 核验指定数学命题（可选） | Apache-2.0 |
| [Playwright](https://github.com/microsoft/playwright) | 验收本地界面（非研究运行时） | Apache-2.0 |

**特别致谢**　[codex-stata-for-economists](https://github.com/maxwell2732/codex-stata-for-economists)（Chen Zhu）。Argoism 的 Stata 工程组织借鉴其独立作业目录、冻结脚本与可追踪结果的理念；适配程序及验收脚本由本项目实现。见 [B2 设计记录](docs/P0b-B2.md)。

其他第三方组件及许可可查阅 [R6.1 许可清单](docs/licenses-r61/) 和 [R6.2 许可清单](docs/licenses-r62/)。Stata 是用户自备的商业工具，WebView2 和外部模型服务不属于上述开源依赖，各自适用相应的授权条款。

</details>

本项目采用 [MIT License](LICENSE)。第三方组件遵循各自的许可条款。

---

<div align="center">
  <em>“Wir müssen wissen, wir werden wissen”</em><br>
  我们必须知道，我们必将知道<br>
  <sub>— <a href="https://www.swr.de/swrkultur/wissen/archivradio/david-hilbert-1930-radioansprache-102.html">David Hilbert · 1930</a></sub>
</div>
