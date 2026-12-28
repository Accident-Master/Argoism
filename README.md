<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="frontend/brand/argoism-dark.svg">
    <img src="frontend/brand/argoism-light.svg" alt="Argoism" width="320">
  </picture>

  <h1>AI-Native 科研基础设施</h1>
  <p>为经济学、管理学与社会科学研究而设计</p>
  <p><em>From research data to verifiable scientific evidence.</em></p>

  <p>
    <code>R6.4-R1</code> · <code>Local-first</code> · <code>Model-agnostic</code> · <a href="LICENSE">MIT License</a>
  </p>

  <p>
    <a href="#快速上手">快速上手</a> ·
    <a href="#研究工作流">研究工作流</a> ·
    <a href="#核心能力">核心能力</a> ·
    <a href="#发展路线">发展路线</a> ·
    <a href="#文档导航">文档导航</a>
  </p>
</div>

---

> **让每一个研究结论，都能追溯到它所依据的数据、假设、方法与计算证据。**

Argoism 是一个面向经管与社会科学研究者的开源研究工作台。它把长期积累的数据资产、可检验的经济学理论、计量分析工具与可协作的 AI Agent 放进同一条研究工作流。

它不试图用大语言模型替代研究者，也不是一个仅仅能与数据聊天的 AI Notebook。Argoism 的目标是让研究者能够放心地将重复、繁琐、可核验的工作交给软件和 Agent，同时保留科研过程中最重要的判断权。

**项目正在积极开发中。** 当前公开源码包含 R6.4-R1 的工程修订；建议先在全新本机实例中使用随仓虚构样例体验。工程复审和合成样本验证不等同于真实经济学研究的验收。

<details>
<summary><strong>About Argoism (English)</strong></summary>

Argoism is an open-source, local-first research workbench for empirical economics, management and the social sciences. It connects versioned research data, explicit research contracts, local statistical computation and scoped AI-agent collaboration. Its goal is to make research evidence traceable and reproducible without surrendering human scientific judgment. Current capabilities are bounded by documented methods and approval controls; automated economic discovery and broader formal-theory reasoning are research directions, not claims of a finished system.

</details>

## 为什么做 Argoism？

经济学研究的困难，常常不仅在回归本身。

| 日常研究中的难题 | Argoism 的设计思路 |
| :--- | :--- |
| 数据散落在多个 Excel、Stata 文件与不同版本的文件夹中 | 以可持续维护的数据资产库管理原件、字典、快照与衍生数据 |
| 修改了一处数据，却不知道哪些指标、回归和结论受到影响 | 保留血缘、来源、版本差异与受影响的下游关系 |
| Agent 改了样本、变量或模型，却没有清晰说明 | 在预演、冻结、审批与运行中记录实际研究口径；不能可靠执行时明确阻断或澄清 |
| 课题组成员反复交接原始数据、代码和结果 | 按任务委托访问与计算，区分下载许可、计算许可和结果披露 |
| 同样的结论难以复算，更难追溯为什么成立 | 保存输入、程序、运行回执、失败尝试和可核对的研究材料 |

举个例子：修正某个城市某年的 GDP，不只是把一个数字改掉。人均 GDP、滞后项以及使用这些变量的研究也可能需要重新核对。Argoism 将这种变化作为有来源、有差异、有确认步骤的修订，而不是覆盖旧文件。可以在[城市面板练习](docs/V3.md)与[研究主库示例](docs/P0b-B4.md)中体验这种思路。

## 研究工作流

```mermaid
flowchart TD
    A["01 · 整理资料 / Data"] --> B["02 · 提出问题与假设 / Question"]
    B --> C["03 · 预演并冻结研究方案 / Plan"]
    C --> D{"研究者批准 / Review"}
    D -->|"退回或澄清"| C
    D -->|"批准"| E["04 · 受限本机计算 / Run"]
    E --> F["05 · 核对结果与证据 / Verify"]
    F -->|"冲突或证据不足"| G["保留失败与限制"]
    F -->|"人工接纳"| H["06 · 归档与导出 / Archive"]
    G -->|"修订后重新送审"| C
```

| 阶段 | 研究者与系统做什么 |
| :--- | :--- |
| **01　数据准备** | 导入资料、核对来源与变量定义，封存版本，选择研究所需的数据范围。 |
| **02　问题与理论** | 记录研究问题、理论前提、假设与可检验预测，明确尚不确定的内容。 |
| **03　研究计划** | 明确数据版本、样本、方法、字段、任务与预算。支持的路径可预演，正式运行须按授权和冻结的方案进行。 |
| **04　研究执行** | 使用本机 Python、Stata 等已配置工具；也可把合适的任务委托给外部 Agent。 |
| **05　验证与审查** | 对照实际输入、程序、计算结果、回执及限制；在固定试验中支持独立复核。 |
| **06　成果沉淀** | 保留版本、证据、失败记录和人工接纳状态，在支持的路径导出报告、表格与图表。 |

**已计算 ≠ 已核验 ≠ 已接纳。** 三个状态具有不同的科研含义。

## 核心能力

<table>
<tr>
<td width="50%" valign="top">
  <strong>01　Data Hub · 科研数据资产</strong><br><br>
  长期管理定量资料及质性材料；记录数据字典、主键、版本、来源与血缘。支持快照、修订对照、研究主库与可追踪的数据发布。<br><br>
  <a href="docs/V3.md">数据工作台</a> · <a href="docs/P0b-B4.md">研究主库</a>
</td>
<td width="50%" valign="top">
  <strong>02　Research Contract · 研究契约</strong><br><br>
  把研究意图转化为明确的输入范围、方法、执行计划和授权；预演、批准、冻结及修订留有记录，研究口径的变更不应被静默替代。<br><br>
  <a href="docs/V1.md">研究项目</a> · <a href="docs/V2.md">个人研究</a>
</td>
</tr>
<tr>
<td valign="top">
  <strong>03　Agent Collaboration · 人机科研协作</strong><br><br>
  研究者可发起任务、委托已有客户端拟订方案、查看依赖与进度，并进行暂停、审核及恢复。接口包括 MCP、CLI、Python SDK 和受控业务接口。<br><br>
  <a href="docs/R6.md">协同研究</a> · <a href="docs/research.protocol.v1.json">接口协议</a>
</td>
<td valign="top">
  <strong>04　Empirical Engine · 计量研究工具</strong><br><br>
  将 Python、Stata 与明确的研究输入和运行记录关联。已有有限的描述分析、OLS、结构化研究练习与专门固定规格的计量试验路径，并非任意模型的一键识别器。<br><br>
  <a href="docs/R2数据资产研究使用指南.md">研究使用指南</a> · <a href="docs/R5.md">计量试验</a>
</td>
</tr>
<tr>
<td valign="top">
  <strong>05　Formal Theory · 理论核验</strong><br><br>
  可选 Lean 4 核验已形式化的特定数学性质（例如选择模型的五个内置命题）；记录理论假设、数学对象和适用条件。允许研究者发现矛盾或证据不足，而不是为每个结果事后寻找解释。<br><br>
  <a href="docs/V1.md">理论研究指南</a> · <a href="argoism/Choice.lean">Lean 源码</a>
</td>
<td valign="top">
  <strong>06　Evidence &amp; Reproducibility · 研究证据</strong><br><br>
  记录研究修订、计算范围、原始精度、回执与人工审核。在 R6.4-R1 固定面板试验中，核对 Stata 主估计、Python 复算、独立 Stata 参考结果及样本口径；冲突不得作为已核验结果。<br><br>
  <a href="docs/R6.2-D02-Ready.md">固定试验规范</a> · <a href="argoism/r5_verify.py">证据核验器</a>
</td>
</tr>
</table>

此外，Argoism 支持[质性及混合研究的独立编码、裁决与关联练习](docs/P0b-B5.md)，以及[个人和团队工作台](docs/P0b-B6.md)。团队及受控执行是有明确部署与授权前提的路径，不能将练习环境直接视为生产安全环境。

## 系统设计

Argoism 希望做到模型独立、数据本地优先、计算可核对。UI 与外部 Agent 是不同入口，共用有明确边界的研究服务。

```mermaid
flowchart TB
    H["研究者 / Researcher"] --> UI["桌面研究工作台"]
    AI["外部 AI Agent"] --> API["MCP / CLI / SDK"]
    UI --> S["研究服务与授权"]
    API --> S
    S --> D["数据资产 · 快照 · 字典 · 血缘"]
    S --> P["研究计划 · 任务 · 版本 · 审批"]
    P --> X["本机 Python / Stata / 可选 Lean"]
    D --> X
    X --> E["运行回执 · 证据核对 · 研究材料"]
    E --> UI
    E -->|"仅获准摘要"| API
```

| 技术层 | 仓库中的技术与入口 |
| :--- | :--- |
| 桌面与交互 | React、WebView2、Windows 本地工作台 |
| 应用与接口 | Python 3.12、FastAPI、MCP、CLI、Python SDK |
| 数据与版本 | DVC、Git、SQLite；独立团队路径使用 PostgreSQL |
| 研究计算 | Python、用户自备 Stata；可选 Lean 4 |
| 研究材料 | 结构化证据、CSV、SVG，以及受支持流程的 Word 报告 |

不强制绑定某一个 LLM 提供商；基本本地练习不需要购买额外的模型 API。外部 Agent 自身的服务费用和许可，由所用客户端及服务决定。

## 快速上手

### 1. 准备环境

当前入口以 **Windows + PowerShell** 为主，需要 Git、Python 3.12、uv、Node.js、npm。先确保这些命令可在终端运行。

```powershell
git clone https://github.com/Accident-Master/Argoism.git
cd Argoism

uv sync --locked --python 3.12

Push-Location frontend
npm ci
node build.mjs
Pop-Location
```

### 2. 启动独立的练习空间

```powershell
$trial = Join-Path $env:TEMP ("Argoism-V3-" + [guid]::NewGuid())
Write-Output $trial
.\start.ps1 -Instance $trial -Port 18765
```

在本机浏览器打开 **[127.0.0.1:18765/ui/](http://127.0.0.1:18765/ui/)**。若端口被占用，换用空闲端口并修改地址。

首次选择「初始化个人空间」，使用上面打印的练习目录中的 `owner.token` 登录。凭证仅用于本机界面，不交给 Agent 或其他人。

### 3. 体验第一条研究路径

1. 导入随仓的[虚构城市面板](tests/p0a/fixtures/cities.csv)，指定主键 `city_id,year`。
2. 在数据工作台定位 C02、2021 年 GDP 的缺失值，试着补为 220。
3. 核对原版与草稿的差异、来源和影响，再批准发布新版本。
4. 回看历史版本，确认原版缺失仍被保留。继续体验研究会话、委托与运行记录。

[查看完整操作步骤](docs/V3.md) · [进一步体验经济学研究项目](docs/V1.md)

> 上述数字均为虚构练习值，不是经济学发现。进阶协同和固定计量试验另有专用部署、工具和授权要求，请遵循对应文档；不要将未核准的真实数据导入练习实例。

## 发展路线

Argoism 更长远的研究目标，是探索能否把实证分析与形式化经济学推演连接起来，使 Agent 不仅寻找统计关系，也能提出可检验的经济学解释。

```mermaid
flowchart LR
    T["理论与假设"] --> P["事前预测"]
    P --> X["实证检验"]
    X --> E["证据与反例"]
    E --> R["理论竞争与修订"]
    R --> T
```

以下是研发方向，不代表已完成的自动化能力：

| 研发方向 | 希望解决的问题 |
| :--- | :--- |
| **实证发现引擎** | 探索非线性、异质性、动态关系与候选因果结构，同时限制不受约束的显著性搜索。 |
| **理论推演引擎** | 将经济学理论的前提、形式化定义、可检验预测与现实观测变量关联，探索竞争理论与新的机制。 |
| **统一科研知识资产** | 让 Data Assets、Evidence Assets 和 Theory Assets 形成可追踪的联系，积累支持证据、反例与理论修订。 |
| **科学发现 Benchmark** | 用独立保管的真实论文及数据、合成反例和对照试验，评价识别质量、虚假发现率、复现能力及研究成本。 |
| **更易用的科研协作** | 降低研究者操作负担，改善 Agent 的受控执行、证据审阅与长期维护体验。 |

### 科学原则

- 统计显著性不等于经济学意义。
- 预测准确性不等于因果识别。
- Lean 可以核验给定前提下的数学推导，但不能凭形式化证明判断这些前提是否符合现实。
- 新理论及事后发现需要独立检验；证据不足时，应如实保留不确定性，而不是拼凑解释。

## 当前状态与边界

| 当前状态 | 说明 |
| :--- | :--- |
| **公开工程快照 R6.4-R1** | 已包含定向工程修订，基于合成样本的独立核对覆盖专门试验的 50 项数值及三对比较（150 项逐对核对）。 |
| **真实研究数据** | 本仓不附真实研究数据、私人运行记录或专有 Stata 程序。不能把公开工程及合成核验当作真实实证成果验收。 |
| **权限与生产部署** | 真实数据的导入、计算、结果披露须分别核实用途和授权。敏感数据、跨主机安全部署及生产级防护不属于本次公开工程验收范围。 |

## 文档导航

| 我想了解… | 从这里开始 |
| :--- | :--- |
| 产品目标与交互设计 | [PRODUCT.md](PRODUCT.md) · [DESIGN.md](DESIGN.md) |
| 安装、数据版本、编辑与审阅 | [V3 工作台](docs/V3.md) |
| 个人经济学研究及 Lean 可选验证 | [V1 研究项目](docs/V1.md) |
| 研究主库及混合研究 | [B4](docs/P0b-B4.md) · [B5](docs/P0b-B5.md) |
| 团队协作与权限 | [B6](docs/P0b-B6.md) |
| Agent 接入、研究流程及协议 | [R6](docs/R6.md) · [R6.3](docs/R6.3.md) · [research.v1](docs/research.protocol.v1.json) |
| 固定规格研究、独立核对 | [R5](docs/R5.md) · [试验准备](docs/R6.2-D02-Ready.md) |
| 其他文档、示例与源码 | [docs/](docs/) · [examples/](examples/) · [argoism/](argoism/) |

## 参与与许可

欢迎经济学、管理学、社会科学研究者，以及关注可复现科学与 AI for Science 的开发者提出问题、报告错误、探讨具体研究方法或提交改进。

提交问题时，请提供可公开的最小复现样例、使用的版本、期望行为与实际行为，避免附带私人数据、密钥或未获授权的资料。

- [问题反馈与讨论](https://github.com/Accident-Master/Argoism/issues)
- [源代码许可：MIT](LICENSE)

---

<div align="center">
  <sub>Argoism · Built for research that can be questioned, traced, and reproduced.</sub>
</div>
