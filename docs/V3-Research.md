# Argoism V3 Research 本机试用

仅限独立、虚构的 A0 练习。此入口使用个人工作台和独立的本地计算许可。不要指向原实例、论文或真实 D02。无远程模型、自动发表或成果接纳。

## 启动与操作

在项目根目录打开新的 PowerShell 窗口。

```powershell
& .\.v3-research\product\tools\v3-lab.ps1
```

1. 访问控制台给出的回环地址，默认 http://127.0.0.1:8843/ui/ 。仅在本机读取新目录的 owner.token，填入「Owner 凭证」，点「初始化个人空间」，再进入工作台。每次启动脚本创建新目录。需要重开时用同一环境和同一实例路径运行下面的 serve 命令。
2. 扩展中心（支持「扩展管理」与「研究工作流」统一视图）：按 Skill、计算插件、验证插件筛选或检索；查看 Stata、Python、Lean 的实时探测状态与能力边界；一键导入固定版 Stata for Economists，或点击「选择本地受支持文件」导入本地 Skill 清单（`.json`）、SDK 3 运行/计算插件（`.json`）或 SDK 2 列统计清单（`.argo.json`）。导入前显示权限、依赖可用性与版本更新差异预览，可确认或取消；版本历史支持对照差异与回退。系统禁止执行导入包中的钩子（如 `hooks`/`scripts`），不支持直接安装任意未声明元数据的 `SKILL.md`。最小测试样例与说明见 `examples/extensions/`。
3. 研究空间 → 计量研究 → 导入虚构面板。此步单独同意导入合成 D1。两小时内选择双向固定效应，核对 TFP_LP 单因变量、企业与年份效应、企业聚类、估计规则与预算。点「冻结预演」，展开核对，再点「批准本机研究」。这是对本机合成子试验的一次批准。每批唯一一次受理，独立复算另计。hq 未执行。完成时由可信核验器按固定 Stata Skill 的 `No log, no claim` 规则对照执行日志行与结果表。
4. 进程图点击分支查看进度、操作、环境锁或日志。计算分支支持暂停与继续。取消研究或撤销许可后不能重新领取。重开浏览器可从研究记录返回。表格展示近似值，原始双精度值在分支产物中。复算不一致的结果应隔离。证明仅涉及有理残差向量的单变量斜率，不含 FWL 全定理、推断或外生性。
5. 在已完成研究下点「保存 Python 候选」，核对作者、来源、估计对象、反例与假设。到研究资产库 → 计量方法检索、修订、分支、停用或手工审阅。论文来源用 origin=paper 并填写出处和授权。审阅通过不代表结论成立。回到计量研究，选择候选，修改探索规格或沿用程序，预演并批准第二项独立研究。变更统计设计请使用「关联新规格」，不要借修复改口径。
6. 无对应核验器的程序只能输出本机探索结果。Stata 使用工作目录的 ../input.csv，写出 result.json 对象。Python 使用相同输入，标准输出仅写一个 JSON 对象。无命令行或网络权限委托。手动操作时请在预演前填入程序；受托提交时通过 API 绑定客户端。完成后结束批次并在控制台按 Ctrl+C。

## 环境与重开

本机复用原锁 Python 3.12.16 服务环境与已构建前端。运行器使用独立 .v3-research/python 目录，含同版本 CPython、NumPy 2.2.6、SciPy 1.15.3。运行前核对环境指纹。需要本机合法 Stata 18、Windows AppContainer 与 Job Object。默认固定 Lean 4.19.0，未配置可取消证明。上游只读克隆为 .v3-research/upstream，来源 https://github.com/maxwell2732/codex-stata-for-economists ，固定 89559254db74eaabb4e7b224c338c31454c2f027。仅提取知识与核验条件，完整参考资料未再分发。工具定位见 tools/v3-lab.ps1。

```powershell
# 在已加载启动脚本环境的项目根目录中重开，按控制台实际输出替换实例名
& .\argoism\.venv\Scripts\python.exe -m argoism serve --instance .\.v3-research\practice-实例名 --port 8843
```

## 接口与 SDK 3

在 /api/v1/research-v3 下，Owner 用 GET 根路径查询目录，POST /import 导入合成面板，POST /preview 预演。POST 根路径发送 action=approve、request 与预演返回的 expected。所有 POST 都需要 Idempotency-Key。同一请求重试复用原键。研究计划字段见工作台的冻结计划及本次证据 frozen.json，API request 使用 batch、method、skill、goal、mode、tools、design、seconds、attempts、lean，可选 programs、parent、delegate。探索设计至少含 sample、estimator、outcome、assumptions。使用空字符串覆盖某分支默认程序即可等待受托提交。

独立客户端用 sdk/research.py 的 credential() 在本机生成一次性凭证与其摘要。仅将摘要交给 Owner 填入 delegate。受托方只持对应令牌，GET /{研究ID} 查看允许的方法、程序工具、任务、列名与状态。委托仅限本批本机，最长两小时。不把 Owner 密钥放入插件、证据或脚本。程序执行采用独立 AppContainer，无网络能力、单进程、1536 MiB 作业内存、限时和单文件采集上限。系统公共可读资源仍可能可见，未提供独立虚拟机或磁盘配额。隔离能力不可用时不回落到宿主执行。

```python
from sdk.research import package, ResearchClient
manifest = package("UniqueCount", "1.0", """import csv,json
with open('../input.csv', encoding='utf8') as f:
    print(json.dumps({'n':len({row[PROGRAM] for row in csv.DictReader(f)})}))
""")
# Owner 在扩展中心安装该 manifest，或 POST {"action":"plugin","manifest":manifest}。
# 把插件返回的版本 ID 作为计划中的工具 ID，使用空程序批准后交给本地受托方。
client = ResearchClient("http://127.0.0.1:8843/api/v1", delegate_token, run_id)
job = client.prepare(plugin_id, "code")
client.execute(job)
client.replay(job)  # 同一受理回执
print(client.collect())
```

SDK 3 支持两类隔离插件：Python 隔离适配器（`package(...)`）与仓外独立运行提供者（`runtime_package(...)`）。独立运行提供者可声明自有引擎 ID、本地可执行文件定位方式、探测参数、程序文件名、命令行参数模板与结果收集方式，在 Windows AppContainer（零能力、无网络、Job Object 单进程与 1536 MiB 限额）内隔离运行，禁止登记壳程序或包管理器，不开放任意宿主执行。内置 Stata 与 Python 另有原生入口；新方法无需增加核心枚举。旧 RunSpec、SDK 2、正式运行确认及接纳流程沿用原入口。/preflight 仅检查已有授权快照的元数据和必要字段，真实执行与外部披露保持关闭。
