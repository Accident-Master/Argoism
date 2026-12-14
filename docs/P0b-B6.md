# Argoism 个人与课题组使用指南

适用 Windows、Python 3.12 和单 Node。只处理合法公开的 A0 或明确虚构材料。J2、真实敏感材料、多节点集群和自动外发均未开放。团队可按第 6 节显式配对一台远程计算机。课题组成员分别持有应用身份。工作台服务监听 127.0.0.1，适合受信工作站的多个独立窗口或多个本机会话。不支持让组员通过公网登录。

## 1　个人研究

在产品仓打开 PowerShell。已使用 B5 的环境可直接沿用。日常使用无须安装 PostgreSQL 或驱动。

1. 第一次用新环境时执行 `uv sync --locked --python 3.12`，然后进入 `frontend` 执行 `npm ci` 和 `node build.mjs`。已有依赖只需构建前端。
2. 回到产品仓。新建练习请运行 `.\start.ps1 -Instance instance-b6-personal -Port 8765`。打开 [个人工作台](http://127.0.0.1:8765/ui/)，在设置里初始化个人空间。使用该目录的 `owner.token` 作为本机凭证。
3. 在资产目录导入 [虚构面板](../tests/p0a/fixtures/cities.csv)，勾选虚构，选择面板，键为 `city_id,year`。C02 的 2021 年 GDP 为空。进入变更发布页补入 220，核对预演后确认。先前版本仍可打开。
4. 绑定会话，按需创建委托并分别授予计算或下载能力。正式分析须人工确认并重新计算。虚构结果可用于练习，不能接纳为研究证据。混合研究见[访谈与量化练习](P0b-B5.md)。
5. 已有库首次用新版启动会由 Alembic 升级。先用原版创建备份，恢复到另一个空目录验证后再决定是否切换。避免在唯一副本上试升级。此次工程没有打开您的个人库。

## 2　这台机器上的团队练习

本次交付在项目父目录 `.b6` 内准备了独立的 PostgreSQL 17.12、驱动和空白练习库。保留目录原位。在产品仓运行以下命令。

```powershell
.\tools\team-lab.ps1
```

脚本仅启动练习集群（127.0.0.1:56791）及工作台（8776）。不注册 Windows 服务。请勿把练习目录、数据库口令文件、Owner 或成员凭证加入 Git 或聊天。脚本在练习集群使用专用本地管理员，长期运行应按第 4 节单独配置数据库。

1. 打开[团队工作台](http://127.0.0.1:8776/ui/)。实例已初始化。负责人在设置和「团队协作」中分别使用项目父目录 `.b6\team-lab\node\owner.token` 的本机内容。点「读取团队空间」。
2. 用第 1 节的虚构面板创建资产。在「会话与委托」绑定该版本，用途填“复核城市统计口径”。团队成员请使用全新的浏览器窗口，避免与负责人的页面共享界面状态。
3. 创建研究成员甲、审核人员乙。复制各自的一次性成员凭证，通过课题组认可的方式分别交给本人。明文不会随历史查询再次返回。丢失凭证可重发，会终止原任务和全部委托。
4. 分别分派任务，选择相同会话。普通逐格更正演练为甲、乙明确选择同一版本的全部列和下载权限，筛选填 `[]`。只需计算时选择计算权限。按键限制的示例为 `[{"field":"city_id","operator":"eq","value":"C01"}]`。成员默认没有资料权限。
5. 甲在「团队协作」用成员凭证读取团队，点「进入任务」并保存人工任务凭证。点「查看获准版本」。如需 Agent，另点「委托我的 Agent」，只交付本次生成的 Agent 凭证。两种身份独立记账。
6. 展开「提出 Data PR」，从获准版本复制实际两个 ID，替换下方占位符，创建并预演。核对业务值，填写说明，提交成果。

```json
{
  "kind": "patch",
  "dataset_id": "替换为资产 ID",
  "base_snapshot_id": "替换为快照 ID",
  "reason": "补齐虚构案例",
  "patch_or_file_token": [
    {"key":{"city_id":"C02","year":2021},"column":"gdp","value":220}
  ]
}
```

7. 乙在独立窗口输入自己的成员凭证，查看送审内容和摘要，填意见并审核。负责人也可以审核。审核通过后，负责人在「变更发布」核对同一候选的摘要和基线，再确认发布。脚本候选在「研究主库」确认。若出现 `NEEDS_REBASE`，重新绑定新版本、分派任务，按新基线重做预演和审核。
8. 完成发布、回执确认和所需交接后再结束任务。结束、撤销或变更成员角色都会停用相应任务身份和委托。结束后需要新任务才能继续工作。审核同意不会自动发布、自动接纳结果或自动扩大数据权限。
9. 在启动终端按 Ctrl+C。脚本退出时会关闭本次启动的练习库。异常退出后先用 `pg_ctl status -D` 核对该练习目录。不要对其他数据库执行停机操作。

### 协作中的角色

| 身份 | 主要操作 | 限制 |
|---|---|---|
| 负责人 | 管成员、设任务、指定范围、审核、最终发布和正式批准 | 不得跳过正式重跑或接纳虚构结果 |
| 研究成员 | 查看获准版本、提交 PR、代码、分析和成果，委托 Agent | 无人类发布权 |
| 研究助理 | 任务内计算、代码交接、独立编码、提交成果、委托 Agent | 默认不能提 PR。负责人分派时可单独勾选允许助理及其 Agent 提出 PR，仍须人工审核 |
| 审核人员 | 查阅相同会话、相应下载范围内的送审内容，人工给出一次决定 | 不执行计算，不委托审核，不代替最终发布 |
| Agent | 继承所在任务的用途、有效期、行列、计算和下载边界 | 不得审核、发布、接纳、独立投票或再委托 |

一个实例对应一个课题组。会话用于固定研究用途与快照，任务用于固定成员和范围。审核人员的任务应覆盖作者每项授权对应的下载选择器，字段、筛选、用途和目的地一致。只做授权扩展申请时由负责人审核，再另建任务。申请滞后期或邻接城市不会自动加入前期数据或推断地理邻接关系。

### 研究代码、委托、混合研究

- 研究者可以在「交接 Python 代码」选择受支持的 UTF-8 Python 文件。系统校验文件并冻结到新 Git 工作区。提交说明后交给负责人。只接受现有研究脚本子集，最多 32 个文件，每个 64000 字节。不要给成员共享实例文件夹、数据库密码或 Owner 凭证。
- 负责人可通过 `GET /api/v1/checkpoints/{first}/compare/{second}` 比较代码和数据锁。带幂等键的 `POST /api/v1/checkpoints/{id}/restore` 在同一会话创建独立工作区，返回原锁和新锁。若已改绑，须核对两把锁。旧运行的代码和回执保持不变。
- Agent 使用个人任务发出的 Agent 密钥，放入当前子进程的 `ARGOISM_DELEGATE_TOKEN`。本机 stdio 入口为 `python -m argoism.mcp_server --url http://127.0.0.1:8776/api/v1 --team`。该目录有 32 个工具。先核对 `task_get` 与 `grants_list`。传入 `workspace_checkpoint` 的 `files` 映射、空 `workspace_id` 和固定的幂等键，可以创建独立代码检查点。分析使用计算授权，下载需独立授权。Stata 需要本机合法许可，支持产品内固定模板。
- CLI 可用 `python -m argoism --port 8776 team` 读看板，在当前进程配置 `ARGOISM_TEAM_TOKEN` 选择身份。操作用 `team --body 请求.json --key 唯一操作键`。同样的请求体供 REST `POST /api/v1/team` 使用，查询用 `GET /api/v1/team` 和任务身份的 `GET /api/v1/team/mine`。CLI、MCP、GUI 共用 HTTP 业务服务。端口和实例须对应当前环境。
- 两位不同研究成员或助理分别进入任务，负责人在「混合研究」重新读取研究记录，选择同一会话的两个人工身份，再分配引文。编码者用人工任务凭证打开独立编码页。Agent、旧式匿名委托和同一成员的两个凭证不能构成一轮独立编码。J1 的使用和披露仍由负责人分别批准，J3 不关联，J2 保持关闭。

## 3　个人资料选择性迁移

只向**全新团队实例**导入。已有团队日常补充资料请走导入与 Data PR。迁移不合并两个已在运行的账本，不将个人库自动公开。先关闭源服务，使用备份恢复出的独立副本，准备第 4 节的团队环境。

1. 记录资产、会话和质性记录的 ID。在产品仓外创建 `selection.json`，示例如下。三个数组均为明确选择，不接受通配符。

```json
{"datasets":["资产 ID"],"sessions":["会话 ID"],"records":[]}
```

2. 资产按整条版本链选择。选 D2 时也要显式列出用到的 D1、D0。选会话时要列出全部历史绑定的资产。选质性记录时需包含引用及其前版本。J3 和不参与发现的案例不迁入。依赖缺失会阻断，不会代选上游。
3. 预演列出资产、会话、质性记录、各表计数、字节量、授权数和选择摘要。核对后才传 `--confirm`。请把示例路径换成自己的隔离副本和空目标路径。

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python -m argoism team-transfer ..\personal-copy ..\new-team ..\selection.json
& $python -m argoism team-transfer ..\personal-copy ..\new-team ..\selection.json --confirm (Read-Host "粘贴预演摘要")
```

4. 用新目录启动服务。核对版本、字典、配方、检查点、运行与回执。仅迁移封存对象和已登记的研究记录。Git 按冻结源码新建工作树，保留历史提交 ID 和代码包，不复制原库完整 Git 历史、暂存文件、未提交修改或个人缓存。新 Git HEAD 与原提交不同会标为分叉。核对后可对账、重新冻结。
5. 个人 Owner 凭证和所有委托不转移。与历史运行相关的授权仅作已撤销记录。原 J1 计划须重新审批。负责人在新团队创建身份并重新分派任务。原个人库仍可独立使用。

## 4　自备 PostgreSQL

适用于已有独立测试或团队数据库的负责人。本轮验证 Windows x64、PostgreSQL 17.12、Python 3.12.16、psycopg 3.2.13。使用空的专用数据库和能在该库创建 schema 的独立账号。不要连接其他项目的数据库。

```powershell
$python = '.\.venv\Scripts\python.exe'
$driver = Join-Path $PWD.Path '..\team-driver'
uv pip install --python $python --target $driver --no-deps --require-hashes -r requirements-team.lock
$env:PYTHONPATH = $driver
$env:ARGOISM_DATABASE_URL = Read-Host -MaskInput '专用 PostgreSQL 连接 URL'
& $python -m argoism team-init --instance ..\group-node --name '城市研究组'
.\start.ps1 -Instance ..\group-node -Port 8776
```

连接格式为 `postgresql://账号:口令@127.0.0.1:端口/专用数据库`，特殊字符需 URL 编码。使用 PowerShell 7。迁移已有个人库时改用第 3 节，跳过 `team-init`。后续启动沿用原目录及同一数据库，重新设置本进程的驱动和连接环境。不要把口令写进 Git、截图、命令历史或备份说明。驱动使用单独的 Windows 锁文件，研究计算的 `uv.lock` 和旧环境指纹保持原样。

团队根目录的 `team.schema` 对应隔离数据库 schema，`team.ready` 标记初始化完成。运行期间数据库断线会暂停同步，健康检查返回可重试的 503。数据库恢复后后台自动重连并核对未完成任务，必要时再重启服务，不要手动删除标记或切换为 SQLite。记录储存在 PostgreSQL，数据对象、Git 和运行文件仍在本机。仅复制数据库不能还原完整实例。

## 5　备份与恢复

- 负责人停止新任务并等待运行结束，在设置中创建备份。SQLite 使用一致性副本。团队模式在同一个写事务内导出可验证账本，连同 DVC 数据、工作区、任务目录和校验清单一起备份。备份含 A0 资料和授权摘要，须限制访问。没有加密备份功能。
- 在独立路径离线保存整个备份目录。恢复命令为 `python -m argoism restore --backup 备份目录 --destination 新空目录`。团队恢复先按第 4 节设置数据库环境，将新建 schema。恢复会重新生成 Owner 凭证。普通灾备保留成员和有效委托，区别于从个人库迁入新团队。
- 验证旧回执、版本摘要、DVC 和配方重建后再切换。不要同时运行同一实例的多个服务。中断发布可用相同请求、相同幂等键重试。请求内容变化需新键。保留原版本，遇到冲突必须重新预演。本机计算中断后由服务重新启动时记录终态，复跑提交独立请求。审计事件和本机 Node 投递状态可在负责人看板核对。
- 应用授权不提供操作系统级的多租户隔离。没有对外服务网关、SSO、敏感资料处理、跨机构同步及分布式容灾。若后续需要这些能力，须另行决定部署与治理方案。

## 6　远程单计算节点（FR-18）

普通研究者在原工作台创建研究会话。负责人把一项计算授权明确指向已配对的节点，成员从 Hub 工作站提交研究脚本。负责人核对运行锁并确认后，可以关闭浏览器和提交终端。稍后用运行 ID 回来查结果和正式回执。管理员需要保持 Hub、数据库和 Node 在线。

**适用范围**　公开或虚构的 A0 团队 Python 分析。一个团队只启用一个受信 Node。用户登录、个人 SQLite 和普通团队服务继续仅监听回环。Stata 仍在原机使用自备许可。远程 Node 能读取该任务的冻结代码及获准视图，请事先确认这台机器允许接收这些内容。不要向 Node 交付团队数据库、整个工作区、实例目录、成员或 Owner 凭证。

### 6.1　管理员一次性准备

1. 在两台受信主机上准备同一版本的产品源码和字节一致的 `uv.lock`，保留仓库相对路径和 LF 行尾。两端 Python 的完整版本号必须相同。本次使用 3.12.16。Node 只需 Python 标准库、`uv.lock`、`argoism` 下的 `__init__.py`、`compute_node.py`、`remote_wire.py`、`python_profile.py`。无需安装 PostgreSQL、Stata 或 Hub 的服务依赖。
2. Hub 按第 4 节创建**新的隔离团队**，命名为 `..\fr18-team`，不启动普通服务。沿用对应的驱动、数据库连接和已构建前端。下例在产品仓的 PowerShell 7 执行。先配对，保留输出的 `node:` 加 64 位指纹。配对目录须全新并位于实例和仓库之外。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m argoism pair-node ..\fr18-pair
```

3. 通过课题组批准的私密渠道，仅将 `..\fr18-pair\node` 子目录交给指定计算机的管理员，放到该机的 `../fr18-node`。双方限制目录的读写权限。不要发送 `hub` 目录、在多台机器复制 Node 私钥或把密钥提交 Git。证书有效期一年。更换节点或证书前先处理完在途作业，停服务、新配对、重新分派授权。旧任务不会自动转给新节点。
4. 在 Hub 运行下列命令。用 Hub 实际的受控内网 IPv4 地址替换示例。只允许指定 Node 访问配对端口，不做公网映射，工作台仍用 [本机地址](http://127.0.0.1:8776/ui/)。未设置 `--node-pair` 时不会开设这个端口。

```powershell
& $py -m argoism serve --instance ..\fr18-team --port 8776 --node-pair ..\fr18-pair\hub --node-bind 192.168.20.10 --node-port 8778
```

5. 在 Node 的产品根目录启动计算进程。下例用 Linux。Windows 将 `python3.12` 换成对应版本的 Python 可执行文件。端口仅提供配对计算协议，双向 TLS 验证双方证书。Node 主动连接，无入站执行服务。

```sh
python3.12 -m argoism.compute_node --pair ../fr18-node --host 192.168.20.10 --port 8778
```

### 6.2　用四行虚构数据做一次正式练习

1. 负责人在 Hub 本机工作台导入[虚构城市表](../tests/p0a/fixtures/cities.csv)，选择虚构面板及主键 `city_id,year`。保留原始空值，不补缺。绑定此快照创建会话，用途准确填写 `FR18`。在团队协作页创建一名叫“远程练习”的研究成员，单独交付成员凭证。练习使用新建的空白团队，确保只有一个同名成员和同用途会话。
2. 负责人在 Hub 产品仓**另开** PowerShell 7，取得上述三个 ID 并分派。示例只授权计算 `city_id,year,gdp` 三列，两小时有效，不提供下载。提示输入凭证时使用该团队的 Owner 凭证。一般分派界面继续生成本机授权，只有本示例或 API 显式指定配对目的地才会交给 Node。

```powershell
$py = '.\.venv\Scripts\python.exe'
$header = @{ Authorization = 'Bearer ' + (Get-Content ..\fr18-team\owner.token -Raw).Trim() }
$api = 'http://127.0.0.1:8776/api/v1'
$who = (Invoke-RestMethod "$api/team" -Headers $header).members | Where-Object display_name -eq '远程练习'
$study = (Invoke-RestMethod "$api/sessions" -Headers $header).sessions | Where-Object purpose -eq 'FR18'
Remove-Variable header
$node = Read-Host '粘贴配对时输出的完整 node: 指纹'
& $py tools/remote_example.py assign $who.id $study.bindings[0].snapshot_id $study.session_id $node
$study.session_id
```

3. 研究成员在 Hub 本机另一个会话进入「团队协作」，用成员凭证读取团队，再点「进入任务」。在产品仓运行下列命令，输入负责人提供的会话 ID，然后在凭证提示处输入**人工任务凭证**。脚本会冻结[示例代码](../tests/p0a/fixtures/analyze.py)、准备视图并提交正式运行。保留输出的 `run_id`。不要重复提交以刷新状态。

```powershell
$py = '.\.venv\Scripts\python.exe'
$session = Read-Host '会话 ID'
& $py tools/remote_example.py submit $session
```

4. 负责人在「运行状态和结果」填入运行 ID，点「读取运行」。核对输入清单、视图、代码及环境摘要与提交记录，再点「Owner 确认正式重跑」。此时研究者可退出。任务授权的 Agent 也能代为提交，不能替负责人批准。
5. 稍后重新打开工作台，按同一 ID 读取。也可在 Hub 上用下列命令和原任务凭证或 Owner 凭证查看完整记录。应得到 3 个有效值、合计 410、`succeeded` 和 `receipt_hash`。查看 `remote` 中的任务、请求者与节点指纹，以及 `remote_runtime` 中的实际系统、Python 版本和依赖锁。虚构结果保持待人工处理，禁止接纳为真实证据。

```powershell
& .\.venv\Scripts\python.exe tools/remote_example.py read (Read-Host '运行 ID')
```

### 6.3　中断与恢复

- API 调用沿用 `POST /team` 的任务分派、`/team/checkpoints`、`/inputs/prepare`、`/runs` 和人工确认。分派的计算选择器与每份输入的 `destination` 必须同为配对目的地。提交、领取和写回均核验权限。未批准的正式任务保持 `awaiting_owner_confirmation`。已批准但 Node 离线时保持 `ready`，不会改用本机执行。
- 若连接中断，保持 Node 目录原位，使用相同命令重启。待发送记录可能含结果，应限制访问。领取响应丢失可继续领回同一冻结任务。结果已生成时只重投结果。发生中断且没有保存结果时报告 `node_interrupted`，不自动再计算。已领取后超过 300 秒未交回会记为 `node_delivery_timeout`。技术失败后须提交新运行并重新确认。取消或撤权可阻止写回，断线期间无法保证立即终止已在执行的进程。
- 仅允许受控 Python 子集。打包消息上限 64 MiB（含编码及元数据），脚本限时 20 秒，结果文件最多 1,000,000 字节。超过上限应先缩小授权范围。配对或锁不一致时排查两端版本、时间、指纹和目录。不要把旧任务的待交付文件拷贝到其他节点。强沙盒、敏感材料和多个远程节点均不在本期范围。
