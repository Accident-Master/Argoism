"""R6.1. Personal synthetic studies only. No new database or executor."""
from datetime import datetime, timedelta
from threading import Event, Thread
import logging
import time
from fastapi import BackgroundTasks
from . import r6 as r
from .core import now, digest, Problem
from .mixed_records import Records
from .study_service import actor_for

wake=Event()
SCHED="local:scheduler"


def grant(s,b):
    if "asset" in b:
        return s.sql.execute("SELECT * FROM data_grants WHERE id=?",(b["asset"]["grant_id"],)).fetchone()


def historical(s,b):
    g=grant(s,b)
    if not g or g["revoked_at"] or b["phase"]=="revoked" or g["principal_id"]!=s.owner:
        return False
    try:
        dataset,snap,_=r.access.load_snapshot(s.sql,s.actor,b["asset"]["snapshot_id"])
        return (dataset["owner_id"]==s.actor.id==s.owner and dataset["synthetic"]
                and dataset["access_tier"]=="A0" and snap["manifest_hash"]==b["manifest"])
    except Problem:
        return False


def elapsed(a,z):
    return int((datetime.fromisoformat(z)-datetime.fromisoformat(a)).total_seconds())


def clock(s,b):
    if "asset" not in b:return {}
    g=grant(s,b)
    ts=now()
    return dict(server=ts,data_until=g and g["expires_at"],generation=b.get("generation",0),
                proposal_until=b.get("proposal_until"),started=b.get("approved_at"),
                mode=b.get("dispatch","manual"),seconds=b["limits"]["seconds"],
                remaining=max(0,elapsed(ts,b["until"])),limited=bool(g and g["expires_at"]==b["until"]))


def preview(ledger,s,b,q,confirm=False):
    r.check(b["phase"] not in r.FINAL and not b.get("pending") and historical(s,b),"不可续期，请核对撤销、权限或待审版本")
    r.check(not (b["until"]<=now() and any(t["status"]=="running" for t in b["state"].values())),
            "在途执行未结算，请等候或先对账")
    old=grant(s,b)
    seconds=q["seconds"]
    r.check(type(seconds)==int and 1<=seconds<=86400 and isinstance(q["reason"],str)
            and 0<len(q["reason"].strip())<=500,"请填写有效时长和原因")
    ts=q["issued"] if confirm else now()
    r.check(now(-120)<=ts<=now(),"预演已过期")
    asset=dict(b["asset"])
    if q.get("grant") and q["grant"]!=old["id"]:
        r.check(old["expires_at"]<=now(),"仅自然过期的许可可换证")
        source=next((x for x in r.sources(ledger,s) if x["grant_id"]==q["grant"]),None)
        r.check(source and source["snapshot_id"]==asset["snapshot_id"],"请选择相同快照的有效许可")
        asset.update(session_id=source["session_id"],grant_id=q["grant"])
    g=r.access.effective_grant(s.sql,s.actor,asset["session_id"],asset["grant_id"],asset["snapshot_id"],"compute")
    r.check(g["destination"]=="local" and g["purpose"]==old["purpose"] and
            digest(g["selector_json"])==b["selector"],"用途或投影不等价")
    r.projection(ledger,s,dict(b,asset=asset))
    for engine,lock in b.get("plan",{}).get("locks",{}).items():
        r.check(r.rt.environment(ledger,r.rt.DEFAULTS[engine])==lock,"执行环境漂移")
    if b["revision"]:
        r.check(b["changes"][-1]["plan"]==b["plan"],"冻结计划已变")
    end=min(g["expires_at"],(datetime.fromisoformat(max(ts,b["until"]))+timedelta(seconds=seconds)).isoformat(timespec="microseconds"))
    r.check(end>max(now(),b["until"]),"底层许可不支持延长，请先核对许可")
    impact={k:x["status"] for k,x in b["state"].items()}
    mode=q.get("dispatch","manual")
    r.check(mode in ("auto","manual") and (mode!="auto" or b["phase"] in ("active","approved")),"当前状态不能自动接续")
    x=dict(id=b["id"],version=len(b["events"]),revision=b["revision"],generation=b.get("generation",0),
           issued=ts,seconds=seconds,actor=s.owner,agents=b["agents"],reason=q["reason"],previous=b["asset"],
           asset=asset,old=b["until"],until=end,impact=impact,dispatch=mode,spent=b["spent"],
           plan=digest(b.get("plan")),input=b["input"],manifest=b["manifest"],selector=b["selector"])
    return dict(x,digest=digest(x))


def renew(ledger,s,b,q):
    x=preview(ledger,s,b,q,True)
    r.check(q.get("confirm") is True and q["digest"]==x["digest"] and
            q["generation"]==x["generation"] and q["expected_revision"]==b["revision"],"请重新核对续期范围","STALE")
    b.setdefault("signature_asset",b["asset"])
    b.setdefault("renewals",[]).append(x)
    b.update(asset=x["asset"],generation=x["generation"]+1,until=x["until"],dispatch=x["dispatch"])
    if not b["revision"] and "proposal_until" in b:b["proposal_until"]=x["until"]
    for k,t in list(b["state"].items()):
        if t["status"]=="claimed":
            b["state"][k]=dict(status="planned",**({"repair_of":t["repair_of"]} if t.get("repair_of") else {}))
    if b["dispatch"]=="auto":b["phase"]="active"


def unknown(b):
    return [a["node"] for a in b["attempts"] if a["status"]=="running" and
            (a["id"] in b.get("interrupted",[]) or a["start"]<now(-60-b["limits"]["per_call"]))]


def brief(out):
    return {**{k:out[k] for k in ("id","version","revision","phase","clock","actor","next","retry","ready",
         "blocked","instructions","questions","spent","events","schema","unknown")},
         **{k:out[k] for k in ("clients","timing","can_read") if k in out},
         "nodes":{k:{i:v for i,v in t.items() if i in ("status","receipt","blocked","attempt","worker","expires")}
                 for k,t in out.get("state",{}).items()}}


def dispatch(ledger,oid,task):
    bg=BackgroundTasks()
    with ledger.connection(write=True) as sql:
        s=Records(sql,actor_for(sql,oid))
        rec=s.latest(r.K,task)
        b=rec["body"]
        from .intent63 import locked
        if locked(s) or b.get("suspended"):return
        if b.get("dispatch")!="auto" or b["phase"]!="active" or r.valid(s,b):return
        r.protect(b)
        for k,x in b["state"].items():
            if x["status"]=="claimed" and x["expires"]<=now():
                x.update(status="planned")
                rec=r.save(s,rec,b,"runtime","expired",k)
        if sum(x["status"] in r.LIVE for x in b["state"].values())>=b["limits"]["concurrency"]:return
        ready=r.ready(b)
        if not ready or unknown(b):return
        k=ready[0]
        r.mutate(ledger,s,rec,b,dict(op="claim",node=k),SCHED,bg)
        rec=s.latest(r.K,task)
        r.mutate(ledger,s,rec,b,dict(op="run",node=k,lease=b["state"][k]["lease"]),SCHED,bg)
    for job in bg.tasks:
        Thread(target=job.func,args=job.args,daemon=False).start()
    wake.set()


def start(ledger):
    stop=Event()
    # A service boot never redelivers an in-flight attempt. Preserve its
    # consumption and require reconciliation before unlocking the study.
    with ledger.connection(write=True) as sql:
        for row in sql.execute("SELECT DISTINCT owner_id FROM mixed_records WHERE kind=?",(r.K,)).fetchall():
            s=Records(sql,actor_for(sql,row[0]))
            for rec in s.heads(r.K):
                b=rec["body"]
                if b.get("intent") and any(t["status"]=="running" for t in b["state"].values()):
                    b["suspended"]=True
                    b["interrupted"]=[a["id"] for a in b["attempts"] if a["status"]=="running"]
                    r.save(s,rec,b,SCHED,"interrupted",note="中断时未取得回执，禁止重投")
    def loop():
        while not stop.is_set():
            wake.clear()
            try:
                with ledger.connection() as sql:
                    tasks=sql.execute("""SELECT owner_id,stream FROM mixed_records WHERE kind=?
                       GROUP BY owner_id,stream HAVING json_extract(body,'$.dispatch')='auto'
                       AND json_extract(body,'$.phase')='active' AND max(version)>0""",(r.K,)).fetchall()
                for t in tasks:
                    if stop.is_set():return
                    try:dispatch(ledger,t["owner_id"],t["stream"])
                    except Problem:
                        with ledger.connection(write=True) as sql:
                            s=Records(sql,actor_for(sql,t["owner_id"]))
                            rec=s.latest(r.K,t["stream"])
                            b=rec["body"]
                            if b.get("dispatch")=="auto" and b["phase"]=="active":
                                b["phase"]="paused"
                                r.save(s,rec,b,SCHED,"pause",note="执行预检失败，请核对授权、环境或依赖")
            except Exception:
                logging.exception("R61 scheduler")
            wake.wait(15)
    worker=Thread(target=loop,daemon=True)
    worker.start()
    def close():
        stop.set()
        wake.set()
        worker.join(5)
    return close


def timing(b):
    """First proposal cycle, then observed attempts. Parallel spans are merged."""
    events=b["events"]
    def first(action):
        return next((x["at"] for x in events if x["action"]==action),None)
    def diff(a,z):
        return round((datetime.fromisoformat(z)-datetime.fromisoformat(a)).total_seconds(),3) if a and z else None
    live=any(t["status"] in ("running","claimed","planned","waiting") for t in b["state"].values())
    spans=sorted((a["start"],a["end"]) for a in b["attempts"] if a["status"] in ("done","failed") and a.get("end") and a["engine"]!="join")
    merged=[]
    for start,end in spans:
        if merged and start<=merged[-1][1]:
            merged[-1][1]=max(merged[-1][1],end)
        else:
            merged.append([start,end])
    return dict(proposal=diff(first("bind"),first("request")),review=diff(first("request"),first("approve")),
                queue=diff(first("approve"),spans[0][0] if spans else None),
                engine_wall=round(sum(diff(a,z) for a,z in merged),3),
                wall=diff(first("goal"),max(z for _,z in spans) if spans and not live else now()))
