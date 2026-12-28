"""Single-Hub scheduler. Immutable plans, monotone events and fenced, pure child jobs."""
import base64
from datetime import datetime
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from argoism.core import now, uid, digest
from argoism.mixed_records import Records
from argoism.study_service import append, actor_for, require
from argoism.harness_assets import PLAN, EVENT, RESULT, register
from argoism.harness_plan import invalid, report, summary
from argoism.harness_intent import metric_input, verify_metrics
from argoism import harness_local
from argoism.harness_clients import deepseek, isolated

LIVE={"running","pausing","cancelling"}


def event(s,r,b,verb,k="",note=""):
    return append(s,EVENT,r,dict(b,verb=verb,node=k,note=note,at=now()))


def approve(s,p):
    row=s.append(PLAN,p)
    r=row["id"]
    nodes={}
    for key,deps in p["dag"].items():
        kind="computation"
        if key=="dispatch":
            kind={"external":"delegate","managed":"rules","deepseek":"provider"}[p["mode"]]
        elif key.startswith("probe:"):
            kind="model"
        elif key in ("summary","review","report","synthesis"):
            kind={"summary":"provider","review":"human","report":"archive","synthesis":"merge"}[key]
        nodes[key]=dict(id=uid(),agent=uid(),kind=kind,parent=r,deps=deps,attempt=0,state="waiting",instructions=[])
    b=dict(nodes=nodes,phase="active",reserved=0,expires=now(p["limits"]["seconds"]))
    if p["mode"]=="external":
        nodes["dispatch"]["state"]="external"
    for action in ("preview_verified","frozen","approved"):
        event(s,r,b,action)
    return r


def end_segment(n):
    n["end"]=now()
    elapsed=(datetime.fromisoformat(n["end"])-datetime.fromisoformat(n["start"])).total_seconds()
    n["remaining"]=max(0,n["remaining"]-max(0,elapsed))


def change(s,r,k,action,note,decision=None):
    p=s.get(r,PLAN)["body"]
    b=s.latest(EVENT,r)["body"]
    require(b["phase"]=="active" and b["expires"]>now(),"当前研究已结束")
    if action=="revoke":
        b["phase"]="revoked"
        for n in b["nodes"].values():
            if n["state"] not in LIVE and n["state"]!="done":
                n["state"]="cancelled"
    else:
        n=b["nodes"][k]
        state=n["state"]
        require(isinstance(note,str) and len(note)<=1000,"指令过长")
        if action=="dispatch":
            require(state=="external" and p["mode"]=="external","已提交或未授权")
            artifact=s.append(RESULT,dict(node=k,run=r,result=dict(tool="run_plan",principal=s.actor.id)))
            n.update(state="done",attempt=1,artifact=artifact["id"],start=now(),end=now())
        elif action=="guide":
            require(note.strip() and state not in ("done","unknown"),"请填写指令")
            n["instructions"].append(note)
        elif action=="resolve":
            require(k=="review" and state=="blocked" and n.get("issue") and note.strip(),"仅可答复已提出的核对问题")
            require(decision in ("retain","revise"),"请明确选择保留排除或改口径")
            n["decision"]=dict(issue=n["issue"],lock=digest(p),run=r,node=n["id"],owner=s.actor.id,
                               choice=decision,reason=note,at=now())
            if decision=="retain":
                n.update(state="waiting",error="")
            else:
                n.update(state="revision",error="已要求更改口径，此版不再归档。请另建修订并重新批准")
        elif action=="direct":
            require(state in ("waiting","paused") and decision in p.get("directives",{}).get(k,[]),
                    "仅能在领取前指定已批准的分支操作")
            n["direction"]=dict(choice=decision,at=now(),actor=s.actor.id)
            note=decision
        elif action in ("cancel","pause"):
            require(not n.get("paid") and not (state=="paused" and action=="pause") and state in ("waiting","running","blocked","paused"),"分支状态已变化")
            n["state"]=("pausing" if action=="pause" else "cancelling") if state=="running" else (
                "paused" if action=="pause" else "cancelled")
        elif action in ("retry","resume"):
            if action=="retry":
                require(state in ("cancelled","failed") and n["attempt"]<p["limits"]["attempts"],
                        "不可重试，请新建修订")
                n["continuation"]=False
            else:
                require(state=="paused" and not n.get("paid"),"该分支不能安全恢复")
            n["state"]="blocked" if k=="review" and n.get("issue") and not n.get("decision") else "waiting"
        else:
            raise ValueError("未知操作")
    event(s,r,b,action,k,note)
    return r


def execute(p,k,nodes,results,cancel,emit):
    spec=p["spec"]
    if k.startswith("probe:"):
        return harness_local.diagnose(p,k,nodes[k],cancel,emit)
    if k=="synthesis":
        return harness_local.combine(p,results)
    if k=="report":
        return report(p,results,nodes)
    if k=="review":
        d=nodes[k]["decision"]
        require(d["choice"]=="retain" and d["lock"]==digest(p) and d["issue"]==nodes[k]["issue"],"未完成核对")
        return dict(status="保留排除 · "+d["reason"],decision=d)
    if k=="metrics":
        m=p["plugins"][p["intent"]["plugin"]]
        columns,scope=metric_input(p["intent"],spec["data"]["rows"])
        require(scope==p["input"]["metrics"] and m["id"]==scope["plugin"],"统计输入偏离已批准的范围")
        emit("tool_selected",m["id"]+"@"+m["version"])
        reply=isolated("harness_metric.py",dict(tool=m["tool"],columns=columns),cancel,emit)
        result=dict(reply,manifest=m,**scope)
        verify_metrics(scope,result,m)
        return result
    if k=="dispatch" and p["mode"]=="managed":
        payload=dict(tools=p["intent"]["discovery"],intent=p["intent"],dag=p["dag"],lock=digest(p),
                     input=p["input"],plugins=p["plugins"])
        result=isolated("harness_client.py",payload,cancel,emit)
        require(result["tool"]=="run_plan" and result["lock"]==digest(p) and
                result["selected"]==p["intent"]["plugin"] and result["route"]==p["intent"]["method"] and
                result["verified"]==sorted(p["dag"]),"工具回执不一致")
        return result
    if k in ("dispatch","summary"):
        return deepseek(p,results.get("dispatch"),summary(p,results) if k=="summary" else None,emit,cancel)
    command=dict(item=k,spec=spec,agent=nodes[k]["agent"],primary=results.get("weights:0"))
    if k=="python" and nodes[k].get("direction",{}).get("choice")=="vertices":
        command["verification"]="vertices"
        emit("tool_selected","python.verify_vertices")
    reply=isolated("harness_agent.py",command,cancel,emit)
    result=dict(reply["output"],receipt=reply["receipt"])
    if k=="python":
        require(result.get("status"),"独立核验失败")
    return result


def work(ledger,stop,who,r,k,cycle):
    def read(sql):
        s=Records(sql,actor_for(sql,who))
        b=s.latest(EVENT,r)["body"]
        return s,b,b["nodes"][k]
    def emit(verb,note):
        with ledger.connection(write=True) as sql:
            s,b,n=read(sql)
            if n["cycle"]==cycle and (n["state"]=="running" or verb=="exit"):
                event(s,r,b,verb,k,note)
    with ledger.connection() as sql:
        s,b,n=read(sql)
        p=s.get(r,PLAN)["body"]
        results={name:s.get(t["artifact"],RESULT)["body"]["result"] for name,t in b["nodes"].items()
                 if "artifact" in t and (name in n["deps"] or name=="dispatch")}
    attempt=n["attempt"]
    until=time.monotonic()+n["remaining"]-max(0,(datetime.fromisoformat(now())-datetime.fromisoformat(n["start"])).total_seconds())
    def cancel():
        if stop.is_set() or time.monotonic()>until:
            return True
        with ledger.connection() as sql:
            s,b,n=read(sql)
            return (n["state"]!="running" or b["phase"]!="active" or n["cycle"]!=cycle
                    or b["expires"]<=now() or p["principal"] and invalid(ledger,s,p))
    error=None
    retry=False
    try:
        if cancel():
            raise InterruptedError()
        value=execute(p,k,b["nodes"],results,cancel,emit)
    except Exception as exc:
        retry=isinstance(exc,(TimeoutError,OSError))
        error="单项超时" if time.monotonic()>until else str(exc)[:400] or "中断"
        if p["mode"]=="deepseek" and k in ("dispatch","summary") and not isinstance(exc,ValueError):
            error="服务调用中断，费用待核"
    with ledger.connection(write=True) as sql:
        s,b,n=read(sql)
        if n["cycle"]!=cycle or n["state"] not in LIVE:
            return
        end_segment(n)
        reason=invalid(ledger,s,p)
        if reason or b["phase"]!="active" or b["expires"]<=now():
            n.update(state="unknown" if n.get("paid") else "cancelled",error=reason or "授权已结束")
        elif n.get("paid") and (error or n["state"]!="running" or time.monotonic()>until):
            n.update(state="unknown",error=error or "对账前不允许重投")
        elif n["state"]!="running":
            n["state"]="paused" if n["state"]=="pausing" else "cancelled"
            n["continuation"]=n["state"]=="paused"
        elif error or time.monotonic()>until:
            if not error:
                error="超过单项累计时限"
            n.update(state="waiting" if retry and attempt<p["limits"]["attempts"] else "failed",error=error)
        else:
            artifact=s.append(RESULT,dict(node=k,run=r,result=value))
            n.update(state="done",artifact=artifact["id"],hash=artifact["fingerprint"])
            if k=="report":
                b["phase"]="complete"
                a=register(s,dict(type="成果",mime="text/plain",content=base64.b64encode(value["text"].encode()).decode(),
                    a0=True,title=p["goal"][:160],origin=r,collection="研究报告"),r)
                b["asset"]=a["id"]
        event(s,r,b,"auto_retry" if n["state"]=="waiting" else n["state"],k,n.get("error",""))


def tick(ledger,who,r,recover,free):
    jobs=[]
    with ledger.connection(write=True) as sql:
        s=Records(sql,actor_for(sql,who))
        b=s.latest(EVENT,r)["body"]
        if b["phase"]!="active":
            return jobs
        p=s.get(r,PLAN)["body"]
        nodes=b["nodes"]
        problem="授权已到期" if b["expires"]<=now() else invalid(ledger,s,p)
        if problem:
            b["phase"]="expired"
            for n in nodes.values():
                if n["state"]!="done":
                    n["state"]="unknown" if n.get("paid") else "cancelled"
            event(s,r,b,"stopped","",problem)
            return jobs
        limits=p["limits"]
        if recover:
            for k,n in nodes.items():
                if n["state"] in LIVE:
                    state={"cancelling":"cancelled","pausing":"paused"}.get(n["state"],"waiting")
                    end_segment(n)
                    n.update(state="unknown" if n.get("paid") else state,
                             continuation=state in ("waiting","paused"),error="服务重启，对账未发现已合并产物")
                    event(s,r,b,"reconcile",k,n["error"])
        from .intent63 import locked
        if locked(s):return jobs
        slots=min(free,limits["parallel"]-sum(n["state"] in LIVE for n in nodes.values()))
        for k,n in nodes.items():
            if slots<1 or n["state"]!="waiting" or any(nodes[d]["state"]!="done" for d in n["deps"]):
                continue
            if k=="review" and not n.get("decision"):
                n.update(state="blocked",issue=digest([r,digest(p),n["id"],p["spec"]["data"]["excluded"]]),
                         error="需核对可行性与排除。记录批注不会放行，请明确保留排除或要求修订")
                event(s,r,b,"blocked",k,n["error"])
                continue
            if p["provider"] and k in ("dispatch","summary"):
                cost=p["provider"]["per_call"]
                require(b["reserved"]+cost<=limits["micro_usd"],"超出费用上限")
                b["reserved"]+=cost
                n["paid"]=cost
            # Fencing uses a unique segment, not the retry budget. Paused pure work
            # restarts from immutable inputs within the same attempt and time allowance.
            if not n.pop("continuation",False):
                n.update(attempt=n["attempt"]+1,remaining=p["spec"]["config"]["seconds"])
            n.update(state="running",start=now(),end=None,error="",cycle=n.get("cycle",0)+1)
            event(s,r,b,"claimed",k)
            jobs.append((who,r,k,n["cycle"]))
            slots-=1
    return jobs


def start(ledger):
    stop=threading.Event()
    def loop():
        pending=[]
        known=set()
        with ThreadPoolExecutor(max_workers=6) as pool:
            while not stop.wait(.18):
                try:
                    with ledger.connection() as sql:
                        rows=sql.execute("""SELECT owner_id,stream FROM mixed_records e WHERE e.kind=?
                            AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
                            AND json_extract(e.body,'$.phase')='active'""",(EVENT,)).fetchall()
                    for future in list(pending):
                        if future.done():
                            pending.remove(future)
                            future.result()
                    for who,r in rows:
                        for args in tick(ledger,who,r,r not in known,6-len(pending)):
                            pending.append(pool.submit(work,ledger,stop,*args))
                        known.add(r)
                except Exception:
                    logging.exception("Harness scheduling interrupted")
    t=threading.Thread(target=loop,daemon=True)
    t.start()
    def close():
        stop.set()
        t.join(5)
    return close
