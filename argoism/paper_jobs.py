"""Publication has its own attempts. Never change the study or charge compute here."""
import subprocess
from .core import digest, now, Problem
from .mixed_records import Records
from .study_service import actor_for
from . import r6, intent63

KIND="r63.publication.v1"
LIMIT=3


def stream(b):
    return digest([b["id"],b["revision"]])


def current(s,b):
    return s.latest(KIND,stream(b))


def fence(s,b):
    pause=next((e["seq"] for e in reversed(b["events"]) if e["action"]=="pause_one"),0)
    return [b["revision"],intent63.policy(s)["epoch"],pause]


def eligible(s,b):
    return (b["phase"]=="active" and not b.get("suspended") and not intent63.locked(s)
            and not r6.valid(s,b) and b["state"] and not b.get("pending")
            and all(x["status"] in r6.SUCCESS for x in b["state"].values())
            and r6.ev.export_mode(b)=="results")


def save(s,b,old,state,count=0,**kw):
    body=dict(state=state,count=count,time=now(),**kw)
    if old:body.setdefault("retry_of",old["body"].get("retry_of"))
    return s.append(KIND,body,stream=stream(b),previous=old and old["id"])


def retry(s,b,ticket):
    job=current(s,b)
    r6.check(job and ticket,"未找到排版失败记录")
    if job["body"].get("retry_of")==ticket:return
    r6.check(job["id"]==ticket and job["body"]["state"]=="failed" and eligible(s,b),
             "状态已改变，请核对当前研究")
    save(s,b,job,"queued",retry_of=ticket)


def check_claim(s,b,ticket):
    job=current(s,b)
    r6.check(job and job["id"]==ticket and job["body"]["state"]=="running"
             and job["body"]["until"]>now() and job["body"]["fence"]==fence(s,b) and eligible(s,b),"排版期间状态改变","PAUSED")


def error_text(exc):
    if isinstance(exc,subprocess.TimeoutExpired):return "排版超时，请检查本机负载"
    if isinstance(exc,OSError):return "无法启动排版程序或读写文件，请检查本机环境"
    if isinstance(exc,Problem):return str(exc)[:120]
    return "无法生成稿件，请检查结果格式及排版环境"


def process(ledger,owner,task):
    from . import material62 as paper
    with ledger.connection(write=True) as sql:
        s=Records(sql,actor_for(sql,owner))
        b=s.latest(r6.K,task)["body"]
        if not eligible(s,b):return
        published=s.latest(paper.KIND,digest(["study",task]))
        if published and published["body"]["revision"]==b["revision"]:return
        prev=current(s,b)
        history=prev["body"] if prev else {}
        if history.get("state") in ("failed","done") or history.get("until","")>now():return
        count=history.get("count",0)
        if count>=LIMIT:
            save(s,b,prev,"failed",count,error="排版中断，请核对本机服务后重试")
            return
        job=save(s,b,prev,"running",count+1,fence=fence(s,b),until=now(90))
    try:
        paper.produce(ledger,dict(type="study",id=task,op="auto",ticket=job["id"]),oid=owner)
    except Exception as exc:
        # A failed delivery must never take down the loop for unrelated studies.
        with ledger.connection(write=True) as sql:
            s=Records(sql,actor_for(sql,owner))
            if current(s,b)["id"]!=job["id"]:return
            latest=s.latest(r6.K,task)["body"]
            if (job["body"]["fence"]!=fence(s,latest) or not eligible(s,latest)
                    or isinstance(exc,Problem) and exc.code=="PAUSED"):
                save(s,b,job,"queued",count)
            else:
                failed=count+1>=LIMIT
                save(s,b,job,"failed" if failed else "retrying",count+1,
                     error=error_text(exc),until=now(0 if failed else 2**(count+1)))
