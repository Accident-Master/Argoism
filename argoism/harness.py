"""Single-Hub scheduler. Immutable plans, monotone events and fenced, pure child jobs."""
import base64
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from argoism.core import now, uid, digest
from argoism.mixed_records import Records
from argoism.study_service import append, actor_for, require
from argoism.harness_assets import PLAN, EVENT, RESULT, register
from argoism.harness_plan import invalid, report, summary
from argoism.harness_clients import deepseek, isolated

LIVE={"running","pausing","cancelling"}


def event(s,r,b,verb,k="",note=""):
    return append(s,EVENT,r,dict(b,verb=verb,node=k,note=note,at=now()))


def approve(s,p):
    row=s.append(PLAN,p)
    r=row["id"]
    nodes={}
    for key,deps in p["dag"].items():
        nodes[key]=dict(id=uid(),agent=uid(),parent=r,deps=deps,attempt=0,state="waiting",instructions=[])
    b=dict(nodes=nodes,phase="active",reserved=0,expires=now(p["limits"]["seconds"]))
    if p["mode"]=="external":
        nodes["dispatch"]["state"]="external"
    for action in ("preview_verified","frozen","approved"):
        event(s,r,b,action)
    return r


def change(s,r,k,action,note):
    p=s.get(r,PLAN)["body"]
    b=s.latest(EVENT,r)["body"]
    require(b["phase"]=="active","当前研究已结束")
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
            if state=="blocked":
                n["state"]="waiting"
        elif action in ("cancel","pause"):
            require(state in ("waiting","running","blocked","paused"),"分支状态已变化")
            n["state"]=("pausing" if action=="pause" else "cancelling") if state=="running" else (
                "paused" if action=="pause" else "cancelled")
        elif action in ("retry","resume"):
            require(state in (("cancelled","failed") if action=="retry" else ("paused",)) and
                    n["attempt"]<p["limits"]["attempts"],"不可重试，请新建修订")
            n["state"]="waiting"
        else:
            raise ValueError("未知操作")
    event(s,r,b,action,k,note)
    return r


def execute(p,k,nodes,results,cancel,emit):
    spec=p["spec"]
    if k=="report":
        return report(p,results,nodes)
    if k=="review":
        return dict(status="保留排除与解释 · "+nodes[k]["instructions"][-1])
    if k=="metrics":
        m=p["plugins"][p["request"]["plugin"]]
        columns=[[r[g["field"]] for r in spec["data"]["rows"] if r[g["field"]].strip()]
                 for g in spec["config"]["goals"]]
        require(all(columns),"缺少可计算的目标列")
        return dict(isolated("harness_metric.py",dict(tool=m["tool"],columns=columns),cancel,emit),manifest=m)
    if k=="dispatch" and p["mode"]=="managed":
        result=isolated("harness_client.py",dict(tools=["run_plan"],dag=p["dag"],lock=digest(p)),cancel,emit)
        require(result["tool"]=="run_plan" and result["lock"]==digest(p),"工具回执不一致")
        return result
    if k in ("dispatch","summary"):
        return deepseek(p,results.get("dispatch"),summary(p,results) if k=="summary" else None,emit,cancel)
    reply=isolated("harness_agent.py",dict(item=k,spec=spec,agent=nodes[k]["agent"],primary=results.get("weights:0")),cancel,emit)
    result=dict(reply["output"],receipt=reply["receipt"])
    if k=="python":
        require(result.get("status"),"独立核验失败")
    return result


def work(ledger,stop,who,r,k,attempt):
    def read(sql):
        s=Records(sql,actor_for(sql,who))
        b=s.latest(EVENT,r)["body"]
        return s,b,b["nodes"][k]
    def emit(verb,note):
        with ledger.connection(write=True) as sql:
            s,b,n=read(sql)
            if n["attempt"]==attempt and (n["state"]=="running" or verb=="exit"):
                event(s,r,b,verb,k,note)
    with ledger.connection() as sql:
        s,b,n=read(sql)
        p=s.get(r,PLAN)["body"]
        results={name:s.get(t["artifact"],RESULT)["body"]["result"] for name,t in b["nodes"].items()
                 if "artifact" in t and (name in n["deps"] or name=="dispatch")}
    until=time.monotonic()+p["spec"]["config"]["seconds"]
    def cancel():
        if stop.is_set() or time.monotonic()>until:
            return True
        with ledger.connection() as sql:
            s,b,n=read(sql)
            return (n["state"]!="running" or b["phase"]!="active" or n["attempt"]!=attempt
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
        if n["attempt"]!=attempt or n["state"] not in LIVE:
            return
        n["end"]=now()
        reason=invalid(ledger,s,p)
        if reason or b["phase"]!="active" or b["expires"]<=now():
            n.update(state="unknown" if n.get("paid") else "cancelled",error=reason or "授权已结束")
        elif n.get("paid") and (error or n["state"]!="running"):
            n.update(state="unknown",error=error or "对账前不允许重投")
        elif n["state"]!="running":
            n["state"]="paused" if n["state"]=="pausing" else "cancelled"
        elif error:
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
                    if n["attempt"]>=limits["attempts"] and state=="waiting":
                        state="failed"
                    n.update(state="unknown" if n.get("paid") else state,end=now(),error="服务重启，对账未发现已合并产物")
                    event(s,r,b,"reconcile",k,n["error"])
        slots=min(free,limits["parallel"]-sum(n["state"] in LIVE for n in nodes.values()))
        for k,n in nodes.items():
            if slots<1 or n["state"]!="waiting" or any(nodes[d]["state"]!="done" for d in n["deps"]):
                continue
            if k=="review" and not n["instructions"]:
                n.update(state="blocked",error="需说明可行性依据或缺失处理。已保留排除，追加解释可继续，改变口径须另建修订")
                event(s,r,b,"blocked",k,n["error"])
                continue
            if p["provider"] and k in ("dispatch","summary"):
                cost=p["provider"]["per_call"]
                require(b["reserved"]+cost<=limits["micro_usd"],"超出费用上限")
                b["reserved"]+=cost
                n["paid"]=cost
            n.update(state="running",start=now(),end=None,error="",attempt=n["attempt"]+1)
            event(s,r,b,"claimed",k)
            jobs.append((who,r,k,n["attempt"]))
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
