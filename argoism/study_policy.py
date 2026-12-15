"""Versioned decisions and disclosure checks. Rebuild contacts from frozen rows, including R1."""
from datetime import date
from collections import defaultdict
from urllib.parse import urlsplit
import unicodedata

from argoism.core import digest

RULES = dict(stop="全部登记项各一次，失败保留",
             rule="预测集覆盖及大小，基线为全菜单",
             family="聚类回归截距与斜率（双侧）")
POLICY = dict(version=4, **RULES, denominator="所有完整有效留出菜单，每事件一次",
              tie="并列计集合覆盖，不计唯一正确", baseline="全菜单",
              multiple="Holm，失败成员保留族大小，不填补 p 值",
              prediction="误差仅用于拟合，预测按严格零容差求所有可能最优方案")
MISSING = {"", "未知", "不详", "未提供", "暂无", "未知来源", "无", "缺失", "待核", "不适用",
           "-", "—", "–", "?", "na", "n/a", "null", "none", "nan", "unknown", ".", "未核实"}


def norm(value):
    return unicodedata.normalize("NFKC",value).strip().casefold()


def absent(value):
    return norm(value) in MISSING


def traceable(value, demo):
    if absent(value) or any(c.isspace() for c in value):
        return False
    url=urlsplit(value)
    return bool((url.scheme in ("http","https") and url.hostname and not absent(url.hostname))
                or (demo and value.startswith("fixture:") and not absent(value[8:])))


def members(row, line=None):
    # Historical contacts retain the known part of malformed sets, without rewriting them.
    parts=[p.strip() for p in norm(row["成员"]).split(";")]
    known={p for p in parts if not absent(p)}
    if line is not None:
        if len(known)!=sum(not absent(p) for p in parts):
            raise ValueError(f"第 {line} 行组合成员重复")
        if len(known)!=len(parts):
            return ()
    return tuple(sorted(known))


def calendar_day(value, *, legacy=False):
    day=date.fromisoformat(value)
    if not legacy and day.isoformat()!=value:
        raise ValueError("日期请用 YYYY-MM-DD")
    return day


def contacts(rows):
    """Identity uses the whole menu, never a shared alternative or just the day."""
    events=defaultdict(list)
    for r in rows:
        events[r["事件"]].append(r)
    result={}
    for event,group in events.items():
        first=group[0]
        who=[norm(first[k]) for k in ("主体","层级")]
        menu=sorted(members(r) for r in group)
        identity=who+[calendar_day(first["日期"],legacy=True).isoformat(),norm(first["阶段"]),menu]
        basis={digest(identity):"同主体同层级、同日同阶段的完整组合菜单",
               digest([*who,"id",norm(event)]):"同主体同层级的事件编号"}
        if all(not absent(r["链接"]) for r in group):
            source=digest([*who,"source",sorted([r["链接"],r["位置"],members(r)] for r in group)])
            basis[source]="整组来源链接、位置及成员"
        result[event]=dict(keys=sorted(basis),basis=basis,signature=digest(identity),purpose=first["用途"],
                           known=any(r["选择"] in ("是","否") or not absent(r["严格依据"]) for r in group))
    return result


def comparison_contacts(rows, pairs):
    """One identity per complete fitted menu, never one per pair."""
    lines=defaultdict(set)
    for pair in pairs:
        for i,field in zip(pair["rows"],("chosen","other"),strict=True):
            if not 2<=i<=len(rows)+1:
                raise ValueError("历史比较行号越界，请复核")
            r=rows[i-2]
            if (r["事件"],r["方案"])!=(pair["event"],pair[field]):
                raise ValueError("比较与冻结行不符，请复核")
            lines[pair["event"]].add(i)
    result=contacts([rows[i-2] for group in lines.values() for i in sorted(group)])
    for e,x in result.items():
        x["rows"]=sorted(lines[e])
    return result


def menu_contacts(data):
    """Rebuild from immutable input, even when a legacy plan lacks an index."""
    result=contacts(data["rows"])
    effective=comparison_contacts(data["rows"],data.get("constraints",[]))
    for event,x in effective.items():
        raw=result[event]
        raw["effective"]=x
        raw["basis"].update({k:"有效比较 · "+v for k,v in x["basis"].items()})
        raw["keys"]=sorted(raw["basis"])
    return result


def check_partition(data, scenarios=()):
    events=menu_contacts(data)
    for option in scenarios:
        if option.get("kind")!="可行性":
            continue
        e=option["event"]
        pairs=[p for p in data["constraints"] if p["event"]==e and p["other"]!=option["other"]]
        if pairs:
            scenario=comparison_contacts(data["rows"],pairs)[e]
            events[e]["basis"].update({k:"可行性情景 · "+v for k,v in scenario["basis"].items()})
            events[e]["keys"]=sorted(events[e]["basis"])
    used={}
    for e,x in events.items():
        if x["purpose"] not in ("拟合","留出"):
            continue
        for k in x["keys"]:
            other=used.setdefault(k,e)
            if other!=e:
                why=events[other]["basis"][k] if events[other]["purpose"]=="拟合" else x["basis"][k]
                raise ValueError(f"{e} 与 {other} 菜单重叠或重复，{why}相同，请核对有效方案")
    return events


def exposure(store, data):
    """Preview and final reveal consult the same ledger, under the caller's transaction."""
    current=check_partition(data)
    targets={k:e for e in data["menus"] for k in current[e]["keys"]}
    reasons=[]
    blocked=[]
    if not targets:
        return dict(keys=[],history=[],known=False,blocked=[])

    def record(rev,event,keys,reason,stop=False):
        hits=sorted({targets[k] for k in keys if k in targets})
        if hits:
            basis=sorted({current[targets[k]]["basis"][k] for k in keys if k in targets})
            item=dict(revision=rev,event=event,reason=reason,holdout=hits,basis=basis)
            reasons.append(item)
            if stop:
                blocked.append(item)

    # Attempts are append-only snapshots. The last started snapshot includes prior receipts.
    started={}
    for r in store.history("v1_attempt"):
        body=r["body"]
        if body.get("started"):
            started[body["revision"]]=body
    revealed=defaultdict(list)
    for r in store.history("v1_validation"):
        revealed[r["body"]["revision"]].append(r["body"])

    revisions=store.history("v1_project")
    for revision in revisions:
        rev=revision["id"]
        spec=revision["body"]["spec"]
        prior=spec["data"]
        attempt=started.get(rev)
        try:
            events=menu_contacts(prior)
            fitted={e:set(x["keys"]) for e,x in events.items() if "effective" in x}
            if attempt:
                for log in attempt.get("log",[]):
                    if log.get("state")!="succeeded" or not log["item"].startswith(("weights:","scenario:")):
                        continue
                    result=attempt.get("results",{}).get(log["item"],{})
                    pairs=log.get("trace",{}).get("pairs") or result.get("constraints",[])
                    for e,x in comparison_contacts(prior["rows"],pairs).items():
                        fitted.setdefault(e,set()).update(x["keys"])
                if "constraints" not in prior and not fitted:
                    raise ValueError("缺少历史比较")
            for e,x in events.items():
                if x["known"] or (x["purpose"]=="留出" and spec["config"]["seen"]):
                    record(rev,e,x["keys"],"已有标签或声明看过")
            for validation in revealed[rev]:
                for row in validation["rows"]:
                    e=row["event"]
                    record(rev,e,events[e]["keys"],"已揭示",True)
            if attempt:
                for e,keys in fitted.items():
                    record(rev,e,keys,"曾参与拟合，事件编号、完整菜单或来源位置匹配",True)
        except (KeyError,IndexError,TypeError,ValueError):
            record(rev,"历史记录",targets,"历史菜单或比较行无法核实，请复核后另建修订",True)
    for rev in sorted((started.keys() | revealed.keys())-{r["id"] for r in revisions}):
        record(rev,"历史记录",targets,"缺少历史修订，请复核",True)
    return dict(keys=sorted(targets),history=reasons,known=bool(reasons),blocked=blocked)


def score(pred, menus, labels):
    if not pred or set(pred)!=set(labels):
        raise ValueError("须一次性提交全部已预测留出事件")
    rows=[]
    for e,r in pred.items():
        if labels[e] not in menus[e]:
            raise ValueError("实选不属于冻结菜单")
        possible=r["possible"]
        hit=labels[e] in possible
        rows.append(dict(event=e,label=labels[e],covered=hit,size=len(possible),
                         unique_correct=hit and len(possible)==1,ambiguous=len(possible)!=1,
                         baseline_size=len(menus[e]),baseline_covered=True))
    n=len(rows)
    hits=sum(r["covered"] for r in rows)
    unique=sum(r["unique_correct"] for r in rows)
    return dict(rows=rows,n=n,hits=hits,unique_hits=unique,coverage=hits/n,unique_rate=unique/n,
                mean_size=sum(r["size"] for r in rows)/n,ambiguous=sum(r["ambiguous"] for r in rows),
                baseline_hits=n,baseline_mean=sum(r["baseline_size"] for r in rows)/n)
