"""Owner preparation checkpoints and deliberately content-free, opt-in local observation."""
import secrets
from fastapi import APIRouter,Header,Request,HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import (account62, access, datasets, intent63, r4_projects, r5_contracts as c,
               r5_preflight, r5_routes as routes, r5_pilot as pilot, pilot_jobs)
from .access_contracts import Session,Grant
from .contracts import ImportDataset
from .auth import identity,owner
from .core import digest,now,Problem
from .dataset_routes import Authorization,Key
from .mixed_records import Records
from .study_service import actor_for,require
from .r6_client import protect
from .storage import atomic_write

router=APIRouter(prefix="/api/v1/panel")
DECL="declaration64"
READY="prepared64"
LINK="follow64"
PURPOSE="SPEC-01/TFP_LP-PILOT"


def context(request,sql,auth):
    actor=owner(identity(sql,auth))
    require(account62.bound(sql) and actor.id==request.app.state.owner64,"请先完成本机账号登录",403)
    return Records(sql,actor)


def attach(app,cfg):
    m=cfg["desktop64"]
    app.state.workspace64=m["kind"]
    app.state.owner64=m["owner"]
    app.state.real_enabled=m["kind"]=="real_public_a0"
    app.include_router(router)
    token=secrets.token_hex()
    atomic_write(cfg["state_dir"]/"observer.dpapi",protect(token.encode(),True),replace=True)

    @app.get("/observe64")
    def observe(run:str="",x_observer:str=Header("")):
        if not secrets.compare_digest(x_observer,token):raise HTTPException(403)
        ledger=app.state.ledger
        with ledger.connection() as sql:
            if not account62.bound(sql):return dict(state="account_required",next="本人在窗口建立账号")
            s=Records(sql,actor_for(sql,m["owner"]))
            links=sorted((x["body"] for x in s.heads(LINK)),key=lambda x:x["at"],reverse=True)
            link=next((x for x in links if not run or x["id"]==run),None)
            if not link or not link["allowed"]:
                return dict(state="not_shared",terminal=bool(run),next="等待本人批准并允许跟随状态")
            b=s.latest(c.PILOT_RUN_KIND,link["id"])["body"]
            p=s.latest(c.PILOT_PLAN_KIND,b["plan_id"])["body"]
            try:
                require(p["batch_kind"]==m["kind"] and b["expires_at"]>now(),"范围已关闭",403)
                pilot_jobs.live(ledger,s,b,p)
            except Problem:
                return dict(state="closed",terminal=True)
            phase="paused" if b.get("paused") or intent63.locked(s) else b["phase"]
            paper=pilot_jobs.status(s,b,p)["state"]
            return dict(id=b["id"],state=phase,materials=paper,
                        steps={k:v["state"] for k,v in b["nodes"].items()},
                        terminal=phase not in ("active","awaiting_delegate","paused") and paper not in ("queued","running","retry"))


@router.get("")
def board(request:Request,authorization:Authorization=None):
    with request.app.state.ledger.connection() as sql:
        s=context(request,sql,authorization)
        return dict(projects=r4_projects.list_projects(s),kind=request.app.state.workspace64,
            paused=intent63.locked(s),runs=[{k:r[k] for k in ("id","project_id","phase","created_at")}
                for r in c.list_pilot_runs(s) if r["batch_kind"]==request.app.state.workspace64],
            prepared=[{k:x["body"][k] for k in ("id","project","expires","at")} for x in s.heads(READY)
                      if x["body"]["expires"]>now()])


@router.post("/declare")
def declare(q:dict,request:Request,key:Key,authorization:Authorization=None):
    with request.app.state.ledger.connection(write=True) as sql:
        s=context(request,sql,authorization)
        require(any(p["id"]==q.get("project") for p in r4_projects.list_projects(s)),"请选择本人项目",422)
        kind=request.app.state.workspace64
        require(q.get("kind")==kind and q.get("confirmed") is True,"请确认当前工作区和数据范围",403)
        source=None
        if kind=="real_public_a0":
            require(request.app.state.real_enabled and q.get("source",{}).get("access_tier")=="A0","未确认公开 A0",403)
            source=c.validate_source_verification(q["source"])
        for k in ("display","materials","export","follow"):
            require(type(q.get(k)) is bool,"请明确各项用途",422)
        require((not q["materials"] or q["display"]) and (not q["export"] or q["materials"]),"范围不一致",422)
        stamp=digest([q,key])
        if not s.latest(DECL,stamp):
            s.append(DECL,dict(id=stamp,kind=kind,source=source,project=q["project"],expires=now(5400),
                **{k:q[k] for k in ("display","materials","export","follow")}),stream=stamp)
        return dict(id=stamp)


def declaration(request,sql,auth,stamp):
    s=context(request,sql,auth)
    row=s.latest(DECL,stamp)
    require(row and row["body"]["expires"]>now() and row["body"]["kind"]==request.app.state.workspace64,
            "声明已失效，请重新确认",403)
    return s,row["body"]


@router.post("/prepare/{stamp}")
async def prepare(stamp:str,request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        declaration(request,sql,authorization,stamp)
    async with request.form(max_files=1,max_fields=0) as form:
        file=form.get("file")
        require(isinstance(file,UploadFile) and file.filename.lower().endswith(".csv"),"请选择 CSV",422)
        raw=await file.read(c.DEFAULT_PILOT_MAX_UPLOAD_BYTES+1)
    return await run_in_threadpool(connect,request,authorization,stamp,raw)


def connect(request,auth,stamp,raw):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        s,d=declaration(request,sql,auth,stamp)
        oid=s.owner
    pf=r5_preflight.inspect_csv_bytes(raw)
    require(pf["ok"],"；".join(pf["issues"][:4]),422)
    token=digest([stamp,pf["file_sha256"]])
    def key(step):return digest([token,step])
    real=d["kind"]=="real_public_a0"
    spec=dict(batch_kind=d["kind"],allow_materials=d["materials"],allow_export=d["export"],
              allow_owner_display=d["display"],allow_delegate_summary=False,execution_trigger="owner_immediate")
    name="Panel-"+token[:12]
    body=dict(name=name,data_layer="D1",access_tier="A0",grain="panel",synthetic=not real,
              key_spec=dict(key_fields=["code","year"]))
    if real:
        src=d["source"]
        adm=routes.create_admission(dict(source_verification=src,label=src["source_name"],purpose=PURPOSE,
            file_sha256=pf["file_sha256"],allow_import=True,allow_compute=True,allow_owner_display=d["display"],
            allow_delegate_summary=False,ttl_seconds=5400),request,key("admission"),auth)
        aid=spec["admission_id"]=adm["id"]
        with ledger.connection() as sql:
            snap=c._latest_admission(sql,oid,aid)["body"]
            require(not snap.get("revoked_at") and snap["expires_at"]>now(),"准入已失效",403)
        if not snap.get("snapshot_id"):
            staged=routes.stage_checked(ledger,auth,key("stage"),aid,name+".csv",raw)
            body.update(file_token=staged["file_token"],source_note=" | ".join(src[k] for k in ("source_name","license_basis","origin_ref")))
            snap=routes.import_admitted_csv(aid,body,request,key("import"),auth)
    else:
        staged=datasets.stage(ledger,auth,key("stage"),name+".csv",raw,True)
        snap=datasets.import_dataset(ledger,auth,key("import"),ImportDataset(**body,
            file_token=staged["file_token"],source_note="虚构 A0 面板练习"))
    sid=snap["snapshot_id"]
    session=access.create_session(ledger,auth,key("session"),Session(purpose=PURPOSE,
        bindings=[dict(dataset_id=snap["dataset_id"],snapshot_id=sid)]))
    grant=access.create_grant(ledger,auth,key("grant"),Grant(session_id=session["session_id"],
        principal_id=oid,snapshot_id=sid,capability="compute",purpose=PURPOSE,destination="local",
        selector=dict(columns=c.ALLOWED_13,purpose=PURPOSE,destination="local"),expires_at=d["expires"]))
    spec["grant_id"]=grant["grant_id"]
    with ledger.connection(write=True) as sql:
        s,d=declaration(request,sql,auth,stamp)
        if not s.latest(READY,token):
            s.append(READY,dict(id=token,project=d["project"],at=now(),expires=d["expires"],
                                request=spec,follow=d["follow"]),stream=token)
    return dict(id=token)


def prepared(request,auth,token):
    with request.app.state.ledger.connection() as sql:
        rec=context(request,sql,auth).latest(READY,token)
        require(rec and rec["body"]["expires"]>now(),"准备单已失效",403)
        return rec["body"]


@router.get("/preview/{token}")
def preview(token:str,request:Request,authorization:Authorization=None):
    item=prepared(request,authorization,token)
    return dict(item,preview=routes.preview_project_pilot(item["project"],item["request"],request,authorization))


@router.post("/approve/{token}")
def approve(token:str,q:dict,request:Request,authorization:Authorization=None):
    item=prepared(request,authorization,token)
    result=routes.approve_project_pilot(item["project"],dict(request=item["request"],expected=q.get("expected")),
                                        request,digest(["approve64",token]),authorization)
    rid=result["pilot_run_id"]
    with request.app.state.ledger.connection(write=True) as sql:
        s=context(request,sql,authorization)
        if not s.latest(LINK,rid):
            s.append(LINK,dict(id=rid,at=now(),allowed=item["follow"]),stream=rid)
    return result

def lookup(s,rid,kind):
    rec=s.latest(c.PILOT_RUN_KIND,rid)
    require(rec and rec["body"]["batch_kind"]==kind,"当前工作区无此研究",404)
    b=rec["body"]
    return b,s.latest(c.PILOT_PLAN_KIND,b["plan_id"])["body"]


@router.get("/state/{rid}")
def state(rid:str,request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        s=context(request,sql,authorization)
        b,p=lookup(s,rid,request.app.state.workspace64)
        can=pilot.evaluate_owner_display(ledger,sql,s.owner,b,p)["results_readable"]
        link=s.latest(LINK,rid)
        out=dict(id=rid,project=b["project_id"],phase=b["phase"],paused=b["paused"],accepted=b["accepted"],
                 steps={k:v["state"] for k,v in b["nodes"].items()},expires=b["expires_at"],
                 shared=bool(link and link["body"]["allowed"]),paper=dict(state="off"))
        try:
            pilot_jobs.live(ledger,s,b,p)
        except Problem:
            return dict(out,closed=True,shared=False)
        if can:
            out.update(snapshot=p["asset"]["snapshot_id"],policy=p["disclosure"],admission=p.get("admission_id"),
                       paper=pilot_jobs.status(s,b,p),reason=b.get("terminal_reason"))
            if b["phase"]=="complete":
                tw=b["three_way"]
                passed=pilot.result_valid(sql,s.owner,b,p) and not pilot._check_frozen_digests(p)
                out.update(verified=passed,comparison=tw if passed else None)
        return out


@router.post("/action/{rid}")
def action(rid:str,q:dict,request:Request,authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection(write=True) as sql:
        s=context(request,sql,authorization)
        b,p=lookup(s,rid,request.app.state.workspace64)
        if q.get("op")=="unshare":
            link=s.latest(LINK,rid)
            if link and link["body"]["allowed"]:
                s.append(LINK,dict(link["body"],allowed=False),stream=rid,previous=link["id"])
            return dict(shared=False)
        pilot_jobs.live(ledger,s,b,p)
        job=pilot_jobs.status(s,b,p)
        require(q.get("op")=="retry" and job["state"]=="failed" and q.get("ticket")==job["ticket"]
                and pilot.evaluate_owner_display(ledger,sql,s.owner,b,p)["results_readable"],"当前不能重试排版")
        return pilot_jobs.save(s,b,"queued",0)
