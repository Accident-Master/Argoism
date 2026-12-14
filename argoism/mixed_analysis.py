"""Generate a fixed, inspectable descriptive run, leaving formal confirmation to the Owner."""
from argoism.access import create_session, create_grant, prepare_input, workspace_path
from argoism.access_contracts import Session, Selector, Grant, Checkpoint, Prepare
from argoism.auth import identity, owner
from argoism.checkpoints import checkpoint
from argoism.core import denied, stable_id
from argoism.datasets import load_snapshot
from argoism.mixed_policy import linked, plan_for, reasons
from argoism.mixed_records import check
from argoism.run_contracts import RunRequest
from argoism.runs import submit

SCRIPT = """import csv, json, sys
with open(sys.argv[1], encoding="utf-8", newline="") as src:
    rows = list(csv.DictReader(src))
known = [r for r in rows if r["mentioned"] != ""]
result = {"rows":len(rows),"known":len(known),"unknown":len(rows)-len(known),
          "mentions":sum(int(r["mentioned"]) for r in known) if known else None,
          "observations":[{"city_id":r["city_id"],"year":r["year"],"mentions":int(r["mentioned"]),
                           "coded_n":int(r["coded_n"]),"sample_n":int(r["sample_n"]),
                           "measure":r.get("MEASURE")} for r in known]}
with open(sys.argv[2],"w",encoding="utf-8") as out:
    json.dump(result,out)
"""


def prepare(ledger,header,key,snapshot,expires,measure):
    with ledger.connection() as sql:
        actor = owner(identity(sql,header))
        link = linked(sql,snapshot)
        if not link or link["role"]!="master":
            raise denied(404)
        _,_,manifest = load_snapshot(sql,actor,snapshot)
        plan = plan_for(sql,snapshot)
        check(not reasons(sql,plan),"联合锁已失效","JOINT_STALE",409)
        purpose = plan["body"]["scope"]["purpose"]
        numeric = [col.physical_name for col in manifest.columns if col.physical_type in ("integer","decimal")]
        check(measure in numeric and measure.isidentifier() and measure not in ("mentioned","coded_n","sample_n","year"),
              "请选择定量面板中的数值列")
    prefix = stable_id("mixed-analysis",key,snapshot,measure)
    session = create_session(ledger,header,prefix,Session(purpose=purpose,bindings=[
        dict(snapshot_id=snapshot,dataset_id=manifest.dataset_id)]))
    sid = session["session_id"]
    columns = ["city_id","year","mentioned","coded_n","sample_n",measure]
    selector = Selector(columns=columns,purpose=purpose,destination="local")
    grant = create_grant(ledger,header,prefix,Grant(session_id=sid,principal_id=actor.id,snapshot_id=snapshot,
        capability="compute",selector=selector,purpose=purpose,destination="local",expires_at=expires))
    view = prepare_input(ledger,header,prefix,Prepare(session_id=sid,snapshot_id=snapshot,
        grant_id=grant["grant_id"],selector=selector,mode="formal"))
    path = workspace_path(ledger,session)/"mixed_summary.py"
    source = SCRIPT.replace("MEASURE",measure).encode()
    try:
        with path.open("xb") as file:
            file.write(source)
    except FileExistsError:
        check(path.read_bytes()==source,"脚本已有改动，请创建新的分析")
    frozen = checkpoint(ledger,header,prefix,Checkpoint(workspace_id=session["workspace_id"]))
    request = RunRequest(schema_version=1,session_id=sid,checkpoint_id=frozen["checkpoint_id"],
        code_bundle_hash=frozen["code_bundle_hash"],environment_lock=frozen["environment_lock"],
        entrypoint_script=path.name,mode="formal",requested_purpose=purpose,output_paths=["result.json"],
        seed=None,idempotency_key=prefix,inputs=[dict(name="table",snapshot_id=snapshot,
            grant_id=grant["grant_id"],selector=selector,view_hash=view["view_hash"],dictionary_hash=view["dictionary_hash"])],
        research_dependencies={"table":{"values":columns,"sample":["mentioned"]}})
    return {**submit(ledger,header,prefix,request),"script":source.decode()}
