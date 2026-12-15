"""Frozen analytical choices, variable bindings and dependency graph."""
from copy import deepcopy
from fractions import Fraction as Q

from argoism.core import digest
from argoism.study_input import number, parse
from argoism.study_math import identify
from argoism.study_policy import RULES, absent

DEPS={"AF01":[],"AF02":[],"AF03":[],"AF04":["AF03"],"AF05":["AF03"]}
FIELDS={"AF01":["domain","function"],"AF02":["domain"],"AF03":["variables","parameter","function"],
        "AF04":["domain"],"AF05":["domain"]}


def registry(cfg, binding):
    if any(cfg.get(k)!=v for k,v in RULES.items()):
        raise ValueError("不支持该执行规则，请使用内置策略，其他文字仅可填写研究备注")
    for group,names in (("definitions","domain variables parameter function"),
                        ("hypothesis","question mechanism prediction target population sample restriction")):
        if any(absent(cfg[group][k]) for k in names.split()):
            raise ValueError("请补齐数学定义与研究假说")
    scope=cfg.get("scope",[]) if cfg["lean"] else []
    cert=cfg["lean"] and cfg["certificate"]
    if type(cfg["certificate"])!=bool or not isinstance(scope,list) or len(set(scope))!=len(scope):
        raise ValueError("无效证明范围")
    if cfg["lean"] and (not scope or set(scope)-DEPS.keys() or
            any(set(DEPS[k])-set(scope) for k in scope) or cert and ("AF03" not in scope or cfg.get("theory_only"))):
        raise ValueError("请选择必要命题，AF04、AF05 和端点见证均依赖 AF03，纯理论不能选端点")
    refs={}
    for k,parents in DEPS.items():
        refs[k]=dict(uses=parents,definitions=FIELDS[k],selected=k in scope,
            digest=digest([k,*[cfg["definitions"][v] for v in FIELDS[k]],*[refs[x]["digest"] for x in parents]]))
    columns={c["physical_name"]:c for c in binding.get("columns",[])}
    links=[]
    if not cfg.get("theory_only"):
        for i,g in enumerate(cfg["goals"],1):
            if absent(g["unit"]):
                raise ValueError("请明确目标单位，无量纲请明示")
            col=columns.get(g["field"],{})
            if col.get("unit") and col["unit"]!=g["unit"]:
                raise ValueError(g["field"]+" 单位不符，请核对字典 "+col["unit"])
            links.append(dict(g,symbol="x"+str(i),variable=col.get("variable_id",digest([binding["snapshot"],g["field"]])),
                definition=col.get("definition"),dictionary=binding["dictionary"],time="各方案信息日",
                measurement=g.get("measurement") or "按来源位置直接取值，代理有效性待审"))
    checks=cfg.get("checks",{})
    if set(checks)-{"authority","budget","unit","source","state"} or checks.get("state","待核") not in ("待核","存在争议","人工核对"):
        raise ValueError("核对权限、预算及来源字段")
    if checks.get("state")=="人工核对" and any(absent(checks.get(k,"")) for k in ("authority","budget","unit","source")):
        raise ValueError("标为人工核对须填写权限、预算口径、单位与来源位置")
    return dict(scope=scope,certificate=cert,dependencies=refs,mapping=links,mapping_digest=digest(links),
                checks=dict(state="待核") | checks,
                theory_digest=digest([cfg["definitions"],cfg["theory"]]),hypothesis_digest=digest(cfg["hypothesis"]))


def analysis(cfg,d):
    a=cfg.get("analysis",{})
    if set(a)-{"python","x","y","sample","model"} or a.get("model","ols_event_v1")!="ols_event_v1":
        raise ValueError("仅支持内置分析模板")
    fields=[g["field"] for g in cfg["goals"]]
    x,y=a.get("x") or fields[1],a.get("y") or fields[0]
    sample=a.get("sample","全部比较行")
    if x==y or {x,y}-set(fields) or sample not in ("全部比较行","仅实选") or type(a.get("python",False))!=bool:
        raise ValueError("请选择不同的分析字段和支持的样本")
    indices=sorted({i for r in d["constraints"] for i in r["rows"]})
    if sample=="仅实选":
        indices=[i for i in indices if d["rows"][i-2]["选择"]=="是"]
    keys=[[d["rows"][i-2][k] for k in ("事件","方案")] for i in indices]
    return dict(model="ols_event_v1",x=x,y=y,sample=sample,indices=indices,keys=keys,
                cluster="事件",direction="双侧",python=a.get("python",False))


def scenario(cfg,d,item):
    option=cfg.get("scenarios",[])[int(item.split(":")[1])]
    kind=option["kind"]
    if kind=="可行性":
        if set(option)!={"kind","event","other"}:
            raise ValueError("请选择排除的可行替代")
        rows=[r for r in d["constraints"] if (r["event"],r["other"])!=(option["event"],option["other"])]
        if len(rows)==len(d["constraints"]):
            raise ValueError("情景必须指定一个有效替代")
        return dict(d,constraints=rows)
    if kind not in ("尺度","成本") or set(option)!={"kind","field","value"}:
        raise ValueError("未知情景")
    goals=deepcopy(cfg["goals"])
    g=next((x for x in goals if x["field"]==option["field"]),None)
    factor=number(option["value"])
    if not g or factor<=0 or (kind=="成本" and g["sign"]!=-1):
        raise ValueError("尺度必须为正，成本倍率仅用于负向目标")
    g["scale"]=str(factor if kind=="尺度" else number(g["scale"])/factor)
    return parse(dict(cfg,goals=goals))


def calculate(cfg,data,item):
    is_case=item.startswith("scenario:")
    d=scenario(cfg,data,item) if is_case else data
    tol="0" if is_case else item.split(":")[1]
    solution=identify(len(cfg["goals"]),d["constraints"],{**d["menus"],**d["counter"]},tol)
    solution["counter"]={e:solution["predictions"].pop(e) for e in d["counter"] if e in solution["predictions"]}
    return solution


def regression(data,plan):
    pairs=[tuple(number(data["rows"][i-2][k]) for k in (plan["x"],plan["y"])) for i in plan["indices"]]
    n=len(pairs)
    if n<2:
        raise ValueError("拟合样本不足")
    xb,yb=[sum(xs)/n for xs in zip(*pairs)]
    total=sum((x-xb)**2 for x,y in pairs)
    if not total:
        raise ValueError("解释变量无变异")
    beta=sum((x-xb)*(y-yb) for x,y in pairs)/total
    alpha=yb-beta*xb
    return dict(n=n,slope=str(beta),intercept=str(alpha),keys=plan["keys"],
                rss=str(sum((y-alpha-beta*x)**2 for x,y in pairs)),method="Python 精确 OLS，仅描述，无推断")
