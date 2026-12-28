"""Durable, bounded publication attempts. No coordinator or estimator is dispatched here."""
from . import r5_contracts as c,r5_pilot as pilot,intent63,material62
from .core import digest,now,Problem,uid
from .mixed_records import Records
from .study_service import actor_for,require

KIND="pilot_publication64"


def live(ledger,s,b,p):
    grant=s.sql.execute("SELECT revoked_at,expires_at FROM data_grants WHERE id=?",(p["asset"]["grant_id"],)).fetchone()
    require(grant and not grant["revoked_at"] and min(grant["expires_at"],b["expires_at"])>now()
            and b["phase"]!="revoked","计算许可已失效",403)
    if p.get("admission_id"):
        row=c._latest_admission(s.sql,s.owner,p["admission_id"])
        require(row and not row["body"].get("revoked_at") and row["body"]["expires_at"]>now(),"准入已关闭",403)
    require(not (ledger.root/"r4_restored.json").exists(),"还原后需重新授权",403)


def status(s,b,p):
    if b["phase"]!="complete" or not p["disclosure"].get("materials"):
        return dict(state="off")
    job=s.latest(KIND,b["id"])
    if not job:return dict(state="queued",attempt=0)
    return job["body"]


def save(s,b,state,attempt,delay=0,reason=""):
    prev=s.latest(KIND,b["id"])
    body=dict(state=state,attempt=attempt,after=now(delay),reason=reason,at=now(),ticket=uid(),plan=b["plan_id"])
    s.append(KIND,body,stream=b["id"],previous=prev and prev["id"])
    return body


def process(ledger,oid,rid,kind):
    with ledger.connection() as sql:
        s=Records(sql,actor_for(sql,oid))
        b=s.latest(c.PILOT_RUN_KIND,rid)["body"]
        p=s.latest(c.PILOT_PLAN_KIND,b["plan_id"])["body"]
        if b["batch_kind"]!=kind or p["batch_kind"]!=kind or p.get("policy_test_only"):return
        job=status(s,b,p)
        if job["state"] not in ("queued","retry","running") or job.get("after","")>now():return
    with ledger.connection(write=True) as sql:
        s=Records(sql,actor_for(sql,oid))
        b=s.latest(c.PILOT_RUN_KIND,rid)["body"]
        if job!=status(s,b,p) or intent63.locked(s) or b.get("paused"):return
        try:
            live(ledger,s,b,p)
        except Problem:
            save(s,b,"closed",job["attempt"])
            return
        if job["attempt"]>=3:
            save(s,b,"failed",job["attempt"],reason="排版进程中断，请核对后重试")
            return
        n=job["attempt"]+1
        claim=save(s,b,"running",n,120)
    try:
        material62.produce(ledger,dict(type="pilot",id=rid,op="auto"),oid=oid)
        state,reason="done",""
    except Exception as exc:
        if isinstance(exc,Problem) and exc.code=="PAUSED":
            state,reason,n="queued","",n-1
        else:
            state="failed" if n>=3 else "retry"
            reason=type(exc).__name__+" · 请核对排版环境、冻结回执和许可"
    with ledger.connection(write=True) as sql:
        s=Records(sql,actor_for(sql,oid))
        if status(s,b,p)==claim:
            save(s,b,state,n,2*n if state=="retry" else 0,reason)
