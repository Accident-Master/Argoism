# Argoism SDK 2 · 本机列统计

将 argoism_sdk.py 单独复制到产品仓外。仅需 Python 3.12。执行下列命令会在调用目录生成 median.argo.json 和 skew.argo.json。

```powershell
python .\argoism_sdk.py
```

也可以自己组合计算。下面的程序为每列返回最大值与中位数之差。

```python
from argoism_sdk import build
build("top.argo.json", identifier="lab.top", title="上端距中位数",
      operation=["max","median","subtract"], version="1.0.0", view="bars")
```

在扩展中心选清单，安装。新建研究时展开「研究依据、扩展与执行上限」，选择附加分析。预演核对后批准。打开统计扩展节点检查 PID、返回值、版本与指纹，下载证据包。用澄江市样例核算，三列中位数为 2、3/2、3/2，极值中点与中位数之差为 1/2、1、1。

程序使用逆波兰记法。mean、median、min、max、range、sum、count 从每个目标字段的非空原始分数计算一个有理数，含拟合外行，未执行方向和尺度变换。add、subtract、midpoint 依次弹出右、左操作数，压回和、左减右或均值。每列最多 15 步且栈顶只能留下一个值。不能作为回归样本统计。空列或无效数值会中止分支。

清单只接受 api 2、metrics 依赖 1、scores.read、scores → metrics、sha256 证据及 bars 或 table 视图。ID 为小写字母开头的 3–64 位小写字母、数字、点或短线。一个版本只对应一份清单。换版本重装、回退、停用或卸载均写入历史。重新启用仅恢复已安装包。经济学证明是受信内置适配器，要求 Lean 4.19.0 和原 V1 依赖锁。

第三方交付物仅为声明式数据。客户端或 Hub 均不导入外部 Python。独立临时目录内的受信解释器仅接收指令和分数，没有 Hub 连接、用户令牌或模型密钥。进程本身没有操作系统沙箱，不能将此机制用于不可信通用代码。自定义网络、路径、原生库、任意脚本及额外权限均拒绝。集成验证见 tools/verify_harness.py 的 research 和 edges。
