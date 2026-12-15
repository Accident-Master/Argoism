"""One local API for the workbench, CLI and restricted coding clients."""
import base64
import json

from fastapi import APIRouter, Request

from argoism.auth import identity, owner
from argoism.contracts import StrictModel
from argoism.core import audit, denied, journal
from argoism.dataset_routes import Key, Authorization
from argoism.mixed_models import Command, Name
from argoism.mixed_records import Records, check
from argoism.mixed_plan import available, mapping, panel_rows, plan
from argoism.mixed_policy import linked, plan_for, reasons
from argoism.mixed_publish import decision
from argoism import qualitative as q

router = APIRouter(prefix="/api/v1/mixed")


def execute(ledger,store,cmd):
    body = cmd.model_dump(exclude={"kind"})
    if cmd.kind=="ballot":
        return q.ballot(store,cmd,body)
    owner(store.actor)
    if cmd.kind=="case":
        return store.append("case",body)
    if cmd.kind=="material":
        return q.material(ledger,store,cmd,body)
    if cmd.kind=="anchor":
        return q.anchor(ledger,store,cmd,body)
    if cmd.kind=="book":
        prior = store.get(cmd.previous,"book") if cmd.previous else None
        return store.append("book",body,prior and prior["stream"],cmd.previous)
    if cmd.kind=="round":
        return q.assignments(store,cmd,body,team=ledger.team)
    if cmd.kind=="consensus":
        return q.consensus(store,cmd,body)
    if cmd.kind=="city":
        check(cmd.since<=cmd.until,"区划有效期无效")
        for item in cmd.predecessors:
            store.get(item,"city")
        check(cmd.event not in ("merge","split") or cmd.predecessors,"请关联撤并或拆分前的实体版本")
        return store.append("city",body,cmd.city_id,cmd.previous)
    if cmd.kind=="mapping":
        return mapping(store,cmd,body)
    if cmd.kind=="plan":
        return plan(ledger,store,cmd)
    return decision(ledger,store,cmd,body)


@router.post("/records")
def write(request: Request, body: Command, key: Key, authorization: Authorization=None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = identity(sql,authorization)
        store = Records(sql,actor)
        def save(operation):
            record = execute(ledger,store,body)
            audit(sql,actor,"mixed."+record["kind"],record["id"],operation,{"hash":record["fingerprint"]})
            return {"record":record["id"]}
        ref = journal(sql,actor.id,"mixed."+body.kind,key,body.model_dump(),save)
        if body.kind=="disclose" and store.latest("revoke",body.plan):
            raise denied(404)
        return store.get(ref["record"],body.kind)


@router.get("/records")
def records(request: Request, authorization: Authorization=None):
    with request.app.state.ledger.connection() as sql:
        store = Records(sql,owner(identity(sql,authorization)))
        items = []
        for item in store.history():
            if item["kind"].startswith("v1_"):
                continue
            if item["kind"]=="ballot":
                continue
            if item["kind"]=="disclose" and store.latest("revoke",item["stream"]):
                item["body"] = {k:item["body"][k] for k in ("reason","plan","authorization","expected_hash")}
            if item["kind"]=="round":
                item["comparison"] = q.compare(store,item["id"])
            if item["kind"]=="plan":
                item["review"] = reasons(sql,item)
            items.append(item)
        panels = []
        for row in sql.execute("""SELECT h.snapshot_id,h.dataset_id,d.name FROM dataset_heads h
             JOIN datasets d ON d.id=h.dataset_id WHERE d.data_layer='D1' AND d.owner_id=? AND d.grain='panel'""",
             (store.owner,)):
            if not linked(sql,row["snapshot_id"]):
                panels.append(dict(row))
        masters = []
        for row in sql.execute("""SELECT m.snapshot_id,m.approval_id,s.dataset_id,s.version,s.manifest_json,
             c.id candidate FROM mixed_outputs m JOIN dataset_snapshots s ON s.id=m.snapshot_id
             JOIN research_candidates c ON c.published_snapshot_id=m.snapshot_id WHERE m.role='master' AND c.owner_id=?
             ORDER BY s.created_at,s.id""",(store.owner,)):
            master = dict(row)
            manifest = json.loads(master.pop("manifest_json"))
            master["numeric"] = [c["physical_name"] for c in manifest["columns"]
                if c["physical_type"] in ("integer","decimal") and c["physical_name"] not in ("year","sample_n","coded_n","mentioned")]
            master["runs"] = [dict(r) for r in sql.execute("""SELECT DISTINCT r.id,r.state FROM runs r
                JOIN run_inputs i ON i.run_id=r.id WHERE i.snapshot_id=? ORDER BY r.created_at""",(row["snapshot_id"],))]
            master["plan"] = plan_for(sql,row["snapshot_id"])["id"]
            masters.append(master)
        result = {"records":items,"panels":panels,"masters":masters}
        if request.app.state.ledger.team:
            from argoism.core import now
            result["team_coders"] = [dict(r) for r in sql.execute("""
                SELECT p.display_name,a.member_id,a.session_id AS session,t.principal_id,d.expires_at
                FROM task_identities t JOIN assignments a ON t.task_id=a.id
                JOIN principals p ON p.id=a.member_id JOIN members m ON m.id=p.id
                JOIN delegations d ON d.principal_id=t.principal_id
                WHERE t.kind='human' AND p.state='active' AND m.role IN ('assistant','researcher')
                AND a.state IN ('open','submitted') AND d.revoked_at IS NULL AND d.expires_at>?
                ORDER BY t.created_at DESC""",(now(),))]
        return result


@router.get("/tasks/{identifier}")
def task(request: Request,identifier:str,authorization:Authorization=None):
    with request.app.state.ledger.connection() as sql:
        return q.task(Records(sql,identity(sql,authorization)),identifier)


@router.get("/materials/{identifier}")
def read(request:Request,identifier:str,authorization:Authorization=None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        store = Records(sql,owner(identity(sql,authorization)))
        doc = store.get(identifier,"material")
        raw = q.content(ledger,store,doc)
        data = base64.b64encode(raw).decode() if doc["body"]["stage"]=="wav" else raw.decode()
        return {"document":doc,"content":data}


@router.get("/discover/{session}/{snapshot}")
def discover(request:Request,session:str,snapshot:str,authorization:Authorization=None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        store = Records(sql,owner(identity(sql,authorization)))
        *_,keys = panel_rows(ledger,store,session,snapshot)
        return {"matches":available(store,keys)}


@router.get("/trace/{snapshot}/{city}/{year}")
def trace(request:Request,snapshot:str,city:str,year:int,authorization:Authorization=None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        store = Records(sql,owner(identity(sql,authorization)))
        plan = plan_for(sql,snapshot)
        if not plan or plan["owner_id"]!=store.owner or store.latest("revoke",plan["id"]):
            raise denied(404)
        body = plan["body"]
        consensus = store.get(body["scope"]["consensus"],"consensus")
        rnd = store.get(consensus["body"]["round"],"round")
        quotes = []
        approval = store.get(linked(sql,snapshot)["approval_id"],"disclose")
        for item in approval["body"]["traces"]:
            if (item["city_id"],item["year"])!=(city,year):
                continue
            unit = store.get(item["anchor"],"anchor")
            a = unit["body"]
            document = store.get(a["document"],"material")
            text = q.content(ledger,store,document).decode()
            check(text[a["start"]:a["end"]]==a["quote"],"引文与原件不一致")
            quotes.append({**item,**a,"stage":document["body"]["stage"],"version":document["version"],
                           "votes":[store.get(b,"ballot")["body"]["votes"][item["anchor"]]
                                    for b in consensus["body"]["ballots"]]})
        if not quotes:
            raise denied(404)
        quotes.sort(key=lambda q:(q["case"],q["start_ms"],q["start"]))
        return {"quotes":quotes,"review":reasons(sql,plan),"approval":approval["id"],
                "consensus":consensus["id"],"reason":consensus["body"]["reason"],"round":rnd["id"],
                "book":rnd["body"]["book"],"code":body["code"],"definition":body["definition"]}


class Summary(StrictModel):
    expires_at: str
    measure: Name


@router.post("/summary/{snapshot}")
def summary(request:Request,snapshot:str,body:Summary,key:Key,authorization:Authorization=None):
    from argoism.mixed_analysis import prepare
    return prepare(request.app.state.ledger,authorization,key,snapshot,body.expires_at,body.measure)
