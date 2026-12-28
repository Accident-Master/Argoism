"""Admin-scoped research intents use B6 checkpoints, RunSpec and authenticated Node delivery."""
import json
from typing import Literal

from fastapi import Request
from pydantic import Field
from . import team, runs, access
from .access_contracts import Prepare
from .auth import identity
from .contracts import StrictModel
from .core import Problem, audit, denied, journal, now, digest
from .dataset_routes import Authorization, Key
from .run_contracts import RunRequest


class RequestScope(StrictModel):
    session:str
    snapshot:str
    method:Literal["summary","correlation"]
    fields:list[str]=Field(min_length=1,max_length=2)
    purpose:str=Field(min_length=1,max_length=200)


def script(method,fields):
    return """import csv,json,sys,math
with open(sys.argv[1], encoding="utf-8", newline="") as source:
    rows=list(csv.DictReader(source))
fields="""+repr(fields)+"""
values=[[float(row[k]) for k in fields] for row in rows if all(row[k] for k in fields)]
n=len(values)
if n<3:
    result={"reason":"insufficient_sample"}
else:
    x=[v[0] for v in values]
    a=sum(x)/n
"""+("""    result={"count":n,"mean":a,"sum":sum(x)}
""" if method=="summary" else """    y=[v[1] for v in values]
    b=sum(y)/n
    den=sum((i-a)**2 for i in x)*sum((i-b)**2 for i in y)
    result={"count":n,"r":sum((v[0]-a)*(v[1]-b) for v in values)/math.sqrt(den)} if den else {"reason":"constant"}
""")+"""with open(sys.argv[2], "w", encoding="utf-8") as target:
    json.dump(result,target)
"""


def rule(task):
    scope=json.loads(task["scope_json"]) if task else None
    return scope.get("research") if isinstance(scope,dict) else None


def enforce(sql,actor,body,src):
    policy=rule(team.task_for(sql,actor.id))
    if not policy:return
    if len(body.inputs)!=1 or body.mode!="exploration" or body.entrypoint_script!="analysis.py":
        raise denied()
    item=body.inputs[0]
    share=json.loads(team.task_for(sql,actor.id)["scope_json"])["shares"][0]
    if item.snapshot_id!=share["snapshot_id"] or item.selector.model_dump()!=share["selector"]:
        raise denied()
    if not any(src==script(m,cols) for m,cols in policy["programs"]):
        raise denied()


def selection(sql,actor,body):
    task=team.task_for(sql,actor.id)
    scope=rule(task)
    if not scope or task["state"] not in ("open","submitted") or task["expires_at"]<=now():raise denied()
    g=sql.execute("""SELECT * FROM data_grants WHERE principal_id=? AND session_id=?
          AND capability='compute' AND revoked_at IS NULL AND expires_at>?""",(actor.id,task["session_id"],now())).fetchone()
    if not g:raise denied()
    if (task["session_id"]!=body.session or g["snapshot_id"]!=body.snapshot or
         g["purpose"]!=body.purpose or [body.method,body.fields] not in scope["programs"]):
        raise Problem(403,"SCOPE_DIFF","请向管理员申请不同的数据版本、用途、方法或字段")
    return dict(grant_id=g["id"],snapshot_id=g["snapshot_id"],selector=json.loads(g["selector_json"]))


@team.router.post("/research")
def research(request:Request,body:RequestScope,key:Key,authorization:Authorization=None):
    ledger=request.app.state.ledger
    if not ledger.team:raise denied(404)
    with ledger.connection() as sql:
        view=selection(sql,identity(sql,authorization),body)
    unique=digest([key,body.model_dump()])
    cp=team.submit_code(request,team.Bundle(files={"analysis.py":script(body.method,body.fields)}),unique,authorization)
    prepared=access.prepare_input(ledger,authorization,unique,Prepare(**view,session_id=body.session,mode="exploration"))
    run=RunRequest(schema_version=1,session_id=body.session,checkpoint_id=cp["checkpoint_id"],
        code_bundle_hash=cp["code_bundle_hash"],environment_lock=cp["environment_lock"],mode="exploration",
        entrypoint_script="analysis.py",requested_purpose=body.purpose,
        inputs=[dict(**view,name="table",view_hash=prepared["view_hash"],dictionary_hash=prepared["dictionary_hash"])],
        seed=None,output_paths=["result.json"],idempotency_key=key)
    return runs.submit(ledger,authorization,key,run)


@team.router.post("/request-scope")
def request_scope(request:Request,body:RequestScope,key:Key,authorization:Authorization=None):
    ledger=request.app.state.ledger
    if not ledger.team:raise denied(404)
    with ledger.connection(write=True) as sql:
        actor=identity(sql,authorization)
        try:selection(sql,actor,body)
        except Problem as error:
            if getattr(error,"code","")!="SCOPE_DIFF":raise
        else:raise Problem(409,"ALREADY_GRANTED","当前范围已经足够")
        task=team.task_for(sql,actor.id)
        def record(op):
            audit(sql,actor,"scope_requested",task["id"],op,{"request":digest(body.model_dump())})
            return {"task":task["id"],"requested":body.model_dump()}
        return journal(sql,actor.id,"team.scope_request",key,body.model_dump(),record)
