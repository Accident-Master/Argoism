"""Research protocol, evidence levels and local publication projections."""
import math
from .r61_statistics import simulation
import re
from . import research_assets as assets, research_runtime as rt
from .core import Problem, digest, canonical

COMMON="theory population sample keys variables missing limitations exposure deviations model".split()
SPEC=dict(empirical="identification standard_errors df robustness".split(),
          simulation="generator comparisons performance streams failures mcse".split())
FIELDS=set(COMMON+sum(SPEC.values(),[])+["proof_method","ai","summary"])
SCHEMA={"$schema":"https://json-schema.org/draft/2020-12/schema","type":"object",
    "required":["schema","kind","mode"],"additionalProperties":False,
    "properties":dict({k:dict(type="string",minLength=1,maxLength=4000) for k in sorted(FIELDS)},
                      schema=dict(const="research.protocol.v1"),kind=dict(enum=list(SPEC)),
                      mode=dict(enum=["exploration","locked","rerun","replication"]),
                      require_proof=dict(type="boolean"))}


def require(ok,msg):
    if not ok:raise Problem(422,"EVIDENCE",msg)


def proof(s,b,p):
    key=p.get("proof_method")
    if not key:return dict(verified=False,status="none")
    m=b.get("methods",{}).get(key)
    if not m:return dict(verified=False,status="unverified")
    ev=assets.evaluate_proof(s,m)
    binding=m.get("proof_binding") or {}
    lock=binding.get("lock") or {}
    if ev["verified"] and (not binding.get("checked") or re.search(r"\b(sorry|admit)\b",canonical(binding))
                           or key!=s.get(key,assets.METHOD)["id"]):
        ev=dict(verified=False,status="unverified")
    return dict(**ev,method=key,theorem=m.get("proof"),premises=m.get("assumptions"),lock=lock,
                receipt=binding.get("lean_attempt"),axioms=binding.get("checked"),
                scope="仅指原方法的数学引理，不证明本研究的识别或统计结论")


def protocol(s,b,p):
    require(isinstance(p,dict) and set(p)<=set(SCHEMA["properties"]) and
            p.get("schema")=="research.protocol.v1" and p.get("kind") in SPEC and
            p.get("mode") in SCHEMA["properties"]["mode"]["enum"] and
            type(p.get("require_proof",False)) is bool and
            all(isinstance(p[k],str) and 0<len(p[k].strip())<=4000 and len(p[k])<=4000 for k in FIELDS & p.keys()),
            "协议字段或版本无效")
    require(not p.get("proof_method") or p["proof_method"] in b["methods"],"未获准引用该方法")
    require(not p.get("require_proof") or proof(s,b,p)["verified"],"必要证明缺失或已过期")


def blocked(payload):
    return isinstance(payload,dict) and (payload.get("状态")=="blocked" or payload.get("status")=="blocked"
        or payload.get("核验通过") is False or payload.get("ok") is False)


def payload_ok(v,d=0):
    if d>12:return False
    if isinstance(v,dict):return len(v)<=2048 and all(isinstance(k,str) and payload_ok(k,d+1) and len(k)<=256 and payload_ok(x,d+1) for k,x in v.items())
    if isinstance(v,list):return len(v)<=10000 and all(payload_ok(x,d+1) for x in v)
    if isinstance(v,str):return len(v)<=64000 and not re.search('[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]',v)
    return v is None or (type(v) in (int,float,bool) and math.isfinite(v))


def process_facts(result):
    """A returned exit status is independent of the parsed output."""
    rc = result.get("exit")
    process = rc == 0 if type(rc) is int else None
    payload = result.get("payload")
    structure = None
    if "payload" in result:
        try:
            structure = (isinstance(payload, dict) and bool(payload) and payload_ok(payload)
                         and len(canonical(payload).encode()) <= 262144)
        except (ValueError, TypeError, OverflowError, RecursionError):
            structure = False
        if not structure:
            result = {k:result[k] for k in ("exit","command","program","input","environment") if k in result}
            result.update(success=False,diagnosis="空产物或结构超限")
    elif process is True:
        structure = False
    data = result.get("payload")
    veto = blocked(data)
    return result, dict(process_ok=process, structure_ok=structure, study_blocked=veto,
                        self_check="blocked" if veto else "reported" if structure and data.get("核验通过") is True else "unknown")


def reasons(a):
    result = a.get("result", {})
    check = simulation(result.get("payload")) or {}
    issues = list(check.get("errors", []))
    if blocked(result.get("payload")):
        issues.insert(0, "程序自检阻断")
    if a["status"] != "done" and not issues:
        issues.append(a.get("diagnostic") or "执行未确认")
    return issues


def export_mode(b):
    """Only finalized work or a stable dependency cut may be exported."""
    if b.get("pending") or not b.get("state") or b.get("questions") or b["phase"] in ("stopped","revoked"):
        return None
    states = b["state"]
    closed = {k for k,st in states.items() if st["status"] in ("failed","blocked","cancelled","skipped")}
    pending = {k for k,st in states.items() if st["status"]=="planned"}
    if any(st["status"] not in ("done","reused","failed","blocked","cancelled","skipped","planned")
           for st in states.values()):
        return None
    while pending:
        stalled = {k for k in pending if closed.intersection(b["plan"]["nodes"][k]["deps"])}
        if not stalled:
            return None
        pending -= stalled
        closed.update(stalled)
    if closed:
        return "audit"
    ids = {st.get("attempt") for st in states.values()}
    return "results" if any(a["id"] in ids and publication(a.get("result",{}).get("payload"))
                            for a in b["attempts"]) else "audit"


def node_sources(b):
    indexed = {a["id"]:a for a in b["attempts"]}
    sources = {}
    for k,st in b["state"].items():
        node = b["plan"]["nodes"][k]
        a = indexed.get(st.get("attempt"))
        deps = list(node["deps"])
        issues = reasons(a) if a else []
        if st["status"]=="planned":
            issues.append("等待受阻上游 "+", ".join(d for d in deps if b["state"][d]["status"] not in ("done","reused")))
        elif st["status"] in ("cancelled","skipped"):
            issues.append("研究员停止决定或未知尝试已隔离")
        elif st["status"]=="blocked" and not issues:
            issues.append("历史结果或上游核验受阻")
        sources[k] = dict(title=node["title"],status=st["status"],deps=deps,
                          revision=b["revision"],attempt=st.get("attempt"),
                          execution_revision=a and a["revision"],receipt=a and a.get("receipt"),
                          issues=issues)
    return sources


def observed_process(a):
    # Old R6.1 sometimes discarded the exit status while rejecting an artifact.
    # Never infer the process outcome from that stored success flag.
    result=a.get("result",{})
    return result["exit"] == 0 if type(result.get("exit")) is int else None


def attempt_record(a):
    result = a.get("result",{})
    record = {k:v for k,v in a.items() if k!="result"}
    if a["engine"]!="join":
        record.update(process_ok=observed_process(a),exit=result.get("exit"), command=result.get("command"),
                      consistency=simulation(result.get("payload")))
    return dict(record,log_digest=digest(result["log"]) if "log" in result else None,
                payload_digest=result.get("receipt"))


def publication(p):
    if not isinstance(p,dict) or blocked(p):return
    check=simulation(p)
    if check:
        if check["errors"]:return
        rows=p["结果表"]
        if not isinstance(rows,list) or not rows or len(rows)>100:return
        points=[]
        for i,row in enumerate(rows):
            if not isinstance(row,dict):return
            for name,label in [("ols","OLS"),("cluster","CR1")]:
                v,e=row.get(name+"_rate_pct"),row.get(name+"_mcse_pct")
                if not numbers(v,e) or e<0 or not 0<=v<=100:return
                points.append([str(i+1)+" "+label,v,v-e,v+e])
        return dict(title="模拟误拒率",unit="%",consistency=check,note=("缺少部分核验依据，未核验。 " if check["warnings"] else "")+"误差线为 ±1 MCSE。配对差及其区间以百分点计。",
                    rows=rows,points=points,context={k:p[k] for k in ("样本","口径","主比较","主比较判定","可审阅摘要","核验") if k in p})
    t=p.get("table")
    if not isinstance(t,dict) or not all(isinstance(t.get(k),str) and 0<len(t[k])<=500 for k in ("title","unit","note","sample")):return
    rows=t.get("rows")
    if not isinstance(rows,list) or not 1<=len(rows)<=100:return
    points=[]
    for x in rows:
        if not isinstance(x,dict) or not isinstance(x.get("label"),str) or not 1<=len(x["label"])<=60:return
        v,l,h=[x.get(k) for k in ("estimate","low","high")]
        if t.get("shape")=="point":
            if not numbers(v) or set(x)!={"label","estimate"}:return
            points.append([x["label"],v])
            continue
        if not numbers(v,l,h) or not l<=v<=h:return
        points.append([x["label"],v,l,h])
    return dict(title=t["title"],unit=t["unit"],note=t["note"],rows=rows,points=points,context={"样本":t["sample"]})


def numbers(*xs):
    return all(type(x) in (float,int) and math.isfinite(x) and abs(x)<1e100 for x in xs)


def packet(b):
    mode=export_mode(b)
    require(mode,"存在待审方案、活动任务或可继续的工作")
    sources=node_sources(b)
    tables=[]
    for k,st in b["state"].items():
        if st["status"] not in ("done","reused","blocked"):continue
        a=next(x for x in b["attempts"] if x["id"]==st["attempt"])
        if a["engine"]=="join":continue
        require(1<=a["revision"]<=len(b["changes"]),"修订不存在")
        change=b["changes"][a["revision"]-1]
        result=a["result"]
        data=result["payload"]
        require(result.get("success") and result["input"]==b["input"] and
                result["environment"]==change["plan"]["locks"].get(a["engine"]) and
                1<=a["revision"]<=b["revision"] and change["version"]==a["revision"] and
                a["engine"]==change["plan"]["nodes"][k]["engine"] and a["input"]==b["input"] and
                a["status"]=="done" and a["node"]==k and st["receipt"]==a["receipt"]==digest([a["id"],result]) and
                change["signatures"][k]==b["signatures"][k] and
                a["program"]==digest(change["plan"]["nodes"][k]["source"]) and
                result["receipt"]==digest(data),"回执或冻结绑定不符，或研究阻断")
        if st["status"]=="blocked" or reasons(a):
            mode="audit"
            continue
        t=publication(data)
        if t:tables.append(dict(**t,node=k,attempt=a["id"],revision=a["revision"],receipt=a["receipt"]))
    issues=[k+" · "+reason for k,v in sources.items() for reason in v["issues"]]
    if not tables:issues.append("没有可交付的结构化表，未生成图表")
    return dict(incomplete=mode=="audit",mode=mode,issues=issues,sources=sources,
        states={k:x["status"] for k,x in b["state"].items()},study=b["id"],revision=b["revision"],goal=b["goal"],snapshot=b["asset"]["snapshot_id"],
        input=b["input"],manifest=b["manifest"],selector=b["selector"],tables=tables,
        target=b["plan"]["target"],assumptions=b["plan"]["assumptions"],protocol=b["plan"].get("protocol"),
        decisions=[e for e in b["events"] if e["actor"]=="Owner"],
        attempts=[attempt_record(a) for a in b["attempts"]],
        plans=[dict(version=c["version"],proposer=c["by"],locks=c["plan"]["locks"],nodes=c["plan"]["nodes"],
                    protocol=c["plan"].get("protocol"),reason=c["reason"]) for c in b["changes"]])
