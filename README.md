<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/cover-dark.svg">
  <img src="docs/assets/readme/cover-light.svg" alt="Argoism — Research with a traceable chain of evidence" width="100%">
</picture>

<h1>AI-Native 科研工作台</h1>
<p>为经济学、管理学与社会科学研究而设计</p>

<p><em>“Wir müssen wissen, wir werden wissen”</em><br>
<strong>我们必须知道，我们必将知道</strong><br>
<sub>— <a href="https://www.swr.de/swrkultur/wissen/archivradio/david-hilbert-1930-radioansprache-102.html">David Hilbert · 1930</a></sub></p>

<p><code>R6.4-R1</code> &nbsp;·&nbsp; <code>Local-first</code> &nbsp;·&nbsp; <code>Model-agnostic</code> &nbsp;·&nbsp; <a href="LICENSE">MIT License</a></p>

<p><a href="#快速上手">快速上手</a> &nbsp;·&nbsp; <a href="#核心能力">核心能力</a> &nbsp;·&nbsp; <a href="#开源生态与致谢">开源生态</a> &nbsp;·&nbsp; <a href="#发展路线">发展路线</a></p>

</div>

---

**Argoism 是一个面向经管与社会科学研究者的开源 AI-Native 科研工作台。** 它把长期维护的科研数据、经济学理论、计量工具和 AI Agent 置于同一个可核对的研究过程中。

我们希望让每一个结论都能找回它所依赖的数据、假设、方法与计算证据。研究者负责提出问题、判断科学意义和接纳结论；软件与 Agent 承担繁琐、重复、可核验的工作。

<details>
<summary>English introduction</summary>

Argoism is an open-source, local-first, model-agnostic research workbench for empirical economics, management and the social sciences. It connects versioned research data, explicit research contracts, local computation, formal reasoning and scoped AI-agent collaboration. Its goal is to make the journey from data to evidence traceable without surrendering human scientific judgment.

The current public snapshot is an actively developed research prototype, with bounded methods and engineering checks on synthetic data.

</details>

## 为什么是 Argoism？

研究不是把一份数据交给 AI，再等一张结果表。真正困难的是回答：数据来自哪里？何时修改过？实际运行了什么？结果能否独立复核？

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/evidence-dark.svg">
  <img src="docs/assets/readme/evidence-light.svg" alt="虚构示例：C02 2021 GDP 在原版缺失，草稿补为 220，审批后发布 V2，V1 保持不变" width="100%">
</picture>

<sub>图 01 · 一格数据的修改，一条完整的可追溯证据链。为随仓虚构样例的示意图，并非真实研究结果或软件截图。</sub>

</div>

在这个[城市面板练习](docs/V3.md)中，研究者补填 C02 的 2021 年 GDP，先核对原版与草稿，再批准新版本。原版仍保持缺失，人口仍为原值 21。进一步通过[研究主库](docs/P0b-B4.md)，可以追溯下游衍生指标的变化，而不是在文件夹里猜测哪份数据才是最新版。

## 研究工作流

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/workflow-dark.svg">
  <img src="docs/assets/readme/workflow-light.svg" alt="研究流程：整理资料、冻结计划、研究者审批、受限本机计算、核对证据、人工接纳归档" width="100%">
</picture>

<sub>图 02 · 当前受支持路径中的研究过程。不同方法与部署模式有各自的约束；修改研究口径需按相应流程重新送审。</sub>

</div>

**已计算不等于已核验，已核验不等于已接纳。** Argoism 的设计重点不是让 Agent 自由地尝试所有回归，而是让研究计划、实际计算与最终材料之间保持可追踪的一致性。

## 核心能力

| 工作台 | 能力与研究价值 |
| :--- | :--- |
| **01 · Data Hub**<br>科研数据资产 | 管理资料、字典、主键、快照、来源及血缘；支持版本对照与研究主库。 [数据工作台](docs/V3.md) · [主库](docs/P0b-B4.md) |
| **02 · Research Contract**<br>研究契约 | 将研究意图落实为明确的输入、方法、范围、计划及授权。不能可靠执行的研究要求，应明确澄清或拒绝，而不是静默改变统计口径。 [研究项目](docs/V1.md) |
| **03 · Agent Collaboration**<br>人机科研协作 | 使用已有的外部 Agent 拟订研究方案、领取受限任务、查看进度、暂停和恢复。研究者保留批准与接纳权。 [协同研究](docs/R6.md) · [协议](docs/research.protocol.v1.json) |
| **04 · Empirical Research**<br>计量分析 | 在明确输入与运行记录下接入本机 Python、Stata。现有路径包括描述统计、部分 OLS 和特定的面板计量试验；不声称支持任意研究方法。 [计量试验](docs/R5.md) |
| **05 · Formal Reasoning**<br>形式化理论核验 | 可选 Lean 4 核验已形式化的特定数学性质（例如五个内置选择模型命题），区分理论推导正确与现实前提成立。 [理论研究](docs/V1.md) · [Lean 源码](argoism/Choice.lean) |
| **06 · Research Evidence**<br>研究证据与成果 | 保留程序、实际输入、回执、失败记录及研究材料。固定面板试验支持 Stata 主估计、Python 复算和独立 Stata 参考的逐对核对。 [核验器](argoism/r5_verify.py) · [固定试验规范](docs/R6.2-D02-Ready.md) |

同时支持[质性及混合研究](docs/P0b-B5.md)的独立编码与裁决练习，以及[个人与团队工作流](docs/P0b-B6.md)。通过 MCP、CLI、Python SDK 与业务接口接入受托客户端；基本本地练习不要求购买模型 API，外部客户端的费用按其各自服务规则计算。

## 快速上手

当前项目以 Windows 本机环境为主要试用入口。需要 Git、Python 3.12、uv、Node.js、npm。

**01 &nbsp;安装与构建**

```powershell
git clone https://github.com/Accident-Master/Argoism.git
cd Argoism

uv sync --locked --python 3.12
Push-Location frontend
npm ci
node build.mjs
Pop-Location
```

**02 &nbsp;启动独立练习实例**

```powershell
$trial = Join-Path $env:TEMP ("Argoism-V3-" + [guid]::NewGuid())
Write-Output $trial
.\start.ps1 -Instance $trial -Port 18765
```

打开 [http://127.0.0.1:18765/ui/](http://127.0.0.1:18765/ui/)。首次选择「初始化个人空间」，使用终端打印的练习目录中的 `owner.token` 登录。凭证只在本机使用，端口占用时可换为空闲端口。

**03 &nbsp;完成第一次研究练习**

导入[虚构城市面板](tests/p0a/fixtures/cities.csv)，主键为 `city_id,year`，体验缺失值修订、差异预演、发布与历史版本查询。进阶体验可进入研究项目、研究会话和受限委托。

[完整操作指南 →](docs/V3.md) &nbsp;·&nbsp; [经济学研究练习 →](docs/V1.md)

> 请使用全新练习实例。Lean、Stata、团队部署与专门的计量试验各有额外前提；真实数据、私人运行记录与专有 Stata 软件均未附在公开仓库中。

## 开源生态与致谢

Argoism 不重新造所有轮子。项目将成熟的开源组件与面向科研的原生治理、研究契约和验证逻辑结合。

| 开源项目 | 在 Argoism 中承担的职责 | 许可证 |
| :--- | :--- | :--- |
| [DVC](https://github.com/treeverse/dvc) | 封存数据快照对应的内容对象、管理数据版本基础能力 | Apache-2.0 |
| [Apache Arrow / PyArrow](https://github.com/apache/arrow) | 读写 Parquet 等数据格式，支持结构化分析表 | Apache-2.0 |
| [SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy) / [Alembic](https://github.com/sqlalchemy/alembic) | 数据库访问、数据库结构迁移 | MIT |
| [FastAPI](https://github.com/fastapi/fastapi) | 本机研究服务与业务接口 | MIT |
| [React](https://github.com/react/react) / [Dagre](https://github.com/dagrejs/dagre) | 桌面工作台交互及研究任务依赖图布局 | MIT |
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | 提供外部 Agent 的标准化、受控工具接口 | MIT |
| [python-docx](https://github.com/python-openxml/python-docx) | 生成可编辑的 Word 研究材料 | MIT |
| [Lean 4](https://github.com/leanprover/lean4) | 可选形式化工具，检查指定数学命题 | Apache-2.0 |
| [Playwright](https://github.com/microsoft/playwright) | 本地界面验证与自动化验收，不是运行时研究引擎 | Apache-2.0 |

**特别致谢**：[codex-stata-for-economists](https://github.com/maxwell2732/codex-stata-for-economists)（Chen Zhu）。Argoism 的 Stata 工程组织借鉴其独立作业目录、冻结脚本与可追踪结果的理念；适配程序及验收脚本由本项目实现。见 [B2 设计记录](docs/P0b-B2.md)。

其他第三方组件及许可可查阅 [R6.1 许可清单](docs/licenses-r61/) 和 [R6.2 许可清单](docs/licenses-r62/)。Stata 是用户自备的商业工具，WebView2 和外部模型服务不属于上述开源依赖；它们的授权分别适用。

## 发展路线

Argoism 的长远愿景，是把数据、证据与理论连接起来，让 AI 从数据分析进一步走向有约束的经济学科学发现。

<table>
<tr>
<td width="33%" valign="top"><strong>Data Assets</strong><br><br>真实世界的数据、来源、测量和持续维护。</td>
<td width="33%" valign="top"><strong>Evidence Assets</strong><br><br>研究规格、统计结果、失败实验、反例和独立复核。</td>
<td width="33%" valign="top"><strong>Theory Assets</strong><br><br>理论前提、形式化定义、可检验预测、竞争性解释。</td>
</tr>
</table>

以上是长期资产治理方向；当前工作台已经具备部分相关记录和机制，但尚未建立完整的自主科学发现系统。

| 研发方向 | 核心目标 |
| :--- | :--- |
| **实证发现引擎** | 从研究数据探索非线性、异质性、动态关系与候选因果结构，限制虚假发现。 |
| **理论推演引擎** | 将经济学理论的前提与观测变量关联，事前提出可检验预测，研究竞争解释与新理论。 |
| **科研知识资产** | 对数据、证据与理论建立机器可理解的关联及版本治理，沉淀支持与反例。 |
| **Benchmark** | 在真实论文数据和合成反例上，以盲测与受控对照评价复现、识别质量、虚假发现率与成本。 |

> **科学原则**：统计显著性不等于经济学意义；预测准确性不等于因果识别；形式化证明正确不等于理论符合现实。我们希望系统在证据不足时能够诚实地回答“不知道”。

## 当前状态

当前公开源码为 **R6.4-R1 工程快照**，处于持续开发与研究验证阶段。已完成固定试验的合成样本定向核验，包含三路计算结果中 50 项数值的 150 项逐对比较。此类工程核验不能证明真实研究结论成立。

真实研究数据的导入、计算及结果披露必须分别核实用途与许可；敏感数据、跨主机安全部署、生产级防护和完整自主理论生成不属于当前公开验收范围。

## 文档

| 开始这里 | 深入了解 |
| :--- | :--- |
| [V3 工作台快速上手](docs/V3.md) | [产品目标](PRODUCT.md) · [交互设计](DESIGN.md) |
| [V1 经济学与形式化练习](docs/V1.md) | [研究数据主库](docs/P0b-B4.md) · [混合研究](docs/P0b-B5.md) |
| [团队工作台](docs/P0b-B6.md) | [R6 Agent 协作](docs/R6.md) · [R6.3 本机研究](docs/R6.3.md) |
| [R5 固定试验](docs/R5.md) | [试验准备](docs/R6.2-D02-Ready.md) · [协议](docs/research.protocol.v1.json) |
| [全部技术文档](docs/) | [示例](examples/) · [源码](argoism/) |

## 参与项目

欢迎经济学、管理学、社会科学研究者，以及关注 AI for Science 和可复现科学的开发者参与讨论。请通过 [Issues](https://github.com/Accident-Master/Argoism/issues) 分享问题或可公开复现的案例，不要提交个人数据、密钥或未获许可的资料。

本项目以 [MIT License](LICENSE) 开源。

---

<div align="center">
  <img src="frontend/brand/argoism-logo.svg" width="48" alt="Argoism 帆船 Logo"><br>
  <sub>Built for research that can be questioned, traced, and reproduced.</sub>
</div>
