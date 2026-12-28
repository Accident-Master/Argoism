"""Owner-only plans, and a separate, deliberately narrow delegate projection."""
import io
import zipfile

from fastapi import APIRouter, Request, Response
from argoism.auth import identity,owner
from argoism.core import audit, canonical, digest, journal, now, sha
from argoism.dataset_routes import Authorization,Key
from argoism.mixed_records import Records, unpack
from argoism.study_routes import checked
from argoism.study_service import require
from argoism.harness_assets import PLAN, EVENT, RESULT, ASSET, addons, catalog, change, heads, register
from argoism.harness_plan import plan, invalid, CAPS
from argoism.harness_clients import configured
from argoism import harness

router=APIRouter(prefix="/api/v1/harness")


@router.get("")
def index(request:Request,authorization:Authorization=None):
    with request.app.state.ledger.connection() as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        runs=[]
        for r in heads(s,EVENT):
            p=s.get(r["stream"],PLAN)
            b=p["body"]
            runs.append(dict(id=r["stream"],phase=r["body"]["phase"],seq=r["version"],date=p["created_at"],
                             goal=b["goal"],mode=b["mode"],reference=b["reference"],project=b["project"],
                             previous=b["previous"],snapshot=b["spec"]["binding"]["snapshot"],
                             plugins=list((b.get("plugins") or {}).keys()),
                             addon_versions={k:v.get("version") for k,v in (b.get("plugins") or {}).items()}))
        return dict(runs=runs,plugins=[dict(v,expected=digest(v)) for v in addons(s).values()],
                    empty=digest(None),modes=CAPS,configured=configured())


@router.get("/assets")
def library(request:Request,authorization:Authorization=None):
    with request.app.state.ledger.connection() as sql:
        return catalog(Records(sql,owner(identity(sql,authorization))))


@router.get("/assets/{id}")
def asset(id:str,request:Request,authorization:Authorization=None):
    with request.app.state.ledger.connection() as sql:
        return Records(sql,owner(identity(sql,authorization))).get(id,ASSET)


@router.post("/preview")
def preview(body:dict,request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        p=checked(plan,ledger,Records(sql,owner(identity(sql,authorization))),body)
        return dict(plan={k:v for k,v in p.items() if k!="epoch"},expected=digest(p))


def authorized(ledger,s,r):
    p=s.get(r,PLAN)["body"]
    if s.actor.kind!="owner":
        require(s.actor.id==p["principal"] and "run" in s.actor.scopes and not invalid(ledger,s,p),
                "没有有效研究委托",403)
        b=s.latest(EVENT,r)["body"]
        require(b["phase"] in ("active","complete") and b["expires"]>now(),"授权结束",403)
    return p


@router.post("")
def write(body:dict,request:Request,key:Key,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor=identity(sql,authorization)
        s=Records(sql,actor)
        action=body.get("action")
        if action=="dispatch":
            require(actor.kind=="delegate" and body.get("node")=="dispatch","需要已绑定的受托客户端",403)
            authorized(ledger,s,body["run"])
        else:
            owner(actor)
        def apply(op):
            if action=="approve":
                p=plan(ledger,s,body["request"])
                require(body["expected"]==digest(p),"计划或依赖变化，请重新预演")
                r=harness.approve(s,p)
            elif action=="asset":
                r=register(s,body["asset"])["id"]
            elif action=="plugin":
                r=change(s,body["plugin"])["id"]
            else:
                if action in ("resolve","direct"):
                    r=body["run"]
                    p=s.get(r,PLAN)["body"]
                    require(body.get("lock")==digest(p) and not invalid(ledger,s,p),"授权或计划已变化")
                    node=s.latest(EVENT,r)["body"]["nodes"][body["node"]]
                    require(body.get("target")==node["id"],"分支不匹配")
                    if action=="resolve":
                        require(body.get("issue")==node.get("issue"),"核对问题已变更")
                r=harness.change(s,body["run"],body.get("node",""),action,body.get("note",""),body.get("choice"))
            audit(sql,actor,"harness."+action,r,op,dict(hash=digest(body)))
            return dict(id=r)
        return checked(journal,sql,actor.id,"harness.write",key,body,apply)


def snapshot(ledger,s,r,after):
    p=authorized(ledger,s,r)
    latest=s.latest(EVENT,r)
    b=latest["body"]
    if s.actor.kind!="owner":
        return dict(run=r,phase=b["phase"],tool="run_plan",dag=p["dag"],lock=digest(p),
                    evidence={k:dict(state=n["state"],hash=n.get("hash")) for k,n in b["nodes"].items()})
    events=[]
    for row in s.sql.execute("""SELECT * FROM mixed_records WHERE owner_id=? AND kind=? AND stream=?
                            AND version>? ORDER BY version""",(s.owner,EVENT,r,after)):
        e=unpack(row)
        a=e["body"]
        n=a["nodes"].get(a["node"],{})
        events.append(dict(seq=e["version"],at=a["at"],node=a["node"],verb=a["verb"],note=a["note"],
                           state=n.get("state"),attempt=n.get("attempt"),cycle=n.get("cycle"),artifact=n.get("artifact")))
    result=dict(id=r,seq=latest["version"],events=events)
    if events:
        result.update(state=b,results={k:s.get(n["artifact"],RESULT)["body"]["result"] for k,n in b["nodes"].items()
                                       if n.get("artifact") and (not after or any(e["artifact"]==n["artifact"] for e in events))})
    if not after:
        result.update(plan={k:v for k,v in p.items() if k!="epoch"},changed=invalid(ledger,s,p),lock=digest(p))
    return result


@router.get("/{run}")
def read(run:str,request:Request,after:int=0,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        return snapshot(ledger,Records(sql,identity(sql,authorization)),run,max(after,0))


@router.get("/{run}/bundle")
def export(run:str,request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        s=Records(sql,owner(identity(sql,authorization)))
        view=snapshot(ledger,s,run,0)
        files={"research.json":canonical(view),"source.csv":view["plan"]["spec"]["config"]["csv"],
               "events.jsonl":"".join(canonical(e)+"\n" for e in view["events"])}
        for k,n in view["state"]["nodes"].items():
            if n.get("artifact"):
                files[n["artifact"]+".json"]=canonical(s.get(n["artifact"],RESULT))
        if "report" in view["results"]:
            files["report.md"]=view["results"]["report"]["text"]
    data=io.BytesIO()
    with zipfile.ZipFile(data,"w",compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json",canonical({k:sha(v.encode()) for k,v in files.items()}))
        for k,v in files.items():
            z.writestr(k,v)
    return Response(data.getvalue(),media_type="application/zip")
