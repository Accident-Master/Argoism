"""Independent use authorization and disclosure approval. Only approved D1 enters B4."""
from argoism.contracts import Column, Manifest, Source
from argoism.core import denied, now, stable_id, uid
from argoism.datasets import (authority_file, dictionary_hash, for_actor, insert_snapshot, load_snapshot,
                              register_object)
from argoism.format_service import register_initial
from argoism.mixed_policy import linked, reasons
from argoism.mixed_plan import aggregate
from argoism.mixed_records import check
from argoism.research_contracts import ScriptChange
from argoism.tabular import encode_csv

METRICS = {"mentioned":"已知肯定数","coded_n":"已判定单位数","sample_n":"选入单位数"}


def publish(ledger,store,proposal,observations):
    sql,actor = store.sql,store.actor
    plan = proposal["body"]
    scope = plan["scope"]
    prior = scope["previous_master"]
    target = {}
    dataset,version,parent = uid(),1,None
    if prior:
        master = load_snapshot(sql,actor,prior)[2]
        check(sql.execute("SELECT 1 FROM dataset_heads WHERE snapshot_id=?",(prior,)).fetchone(),
              "主库基线已变化","MIXED_STALE",409)
        target = dict(dataset_id=master.dataset_id,base_snapshot_id=prior)
        parent = next(ref.snapshot_id for ref in master.input_snapshot_refs if linked(sql,ref.snapshot_id))
        previous = load_snapshot(sql,actor,parent)[2]
        dataset,version = previous.dataset_id,previous.version+1
        check(previous.synthetic==plan["synthetic"],"资料类别变化请新建主库")
    rows = {(r["city_id"],r["year"]):r for r in observations}
    names = ["city_id","year",*METRICS]
    backend = for_actor(ledger,sql,actor)
    obj = authority_file(actor,"indicator.csv",backend.seal(encode_csv(names,rows)))
    register_object(sql,actor,obj)
    columns = []
    for name in names:
        info = (f'{plan["code"]} · {plan["definition"]} · {METRICS[name]} · {scope["unit"]}'
                if name in METRICS else None)
        columns.append(Column(variable_id=stable_id(dataset,name),physical_name=name,
                              physical_type="string" if name=="city_id" else "integer",
                              revision=version if info else 1,definition=info))
    snapshot = uid()
    manifest = Manifest(dataset_id=dataset,snapshot_id=snapshot,version=version,parent_id=parent,
        data_layer="D1",synthetic=plan["synthetic"],grain="panel",key_fields=names[:2],files=[obj],
        columns=columns,dictionary_hash=dictionary_hash(columns),transform_ref=proposal["fingerprint"],
        source_refs=[Source(source_id=proposal["id"],locator="mixed/plan",rights_note=plan["limit"])])
    if parent:
        insert_snapshot(sql,backend,manifest)
        check(sql.execute("UPDATE dataset_heads SET snapshot_id=?,updated_at=? WHERE dataset_id=? AND snapshot_id=?",
                          (snapshot,now(),dataset,parent)).rowcount,"指标版本已更新","MIXED_STALE",409)
    else:
        register_initial(sql,backend,actor,manifest,"J1 · "+plan["code"],"csv")
    grain = {"kind":"panel","entity":["city_id"],"wave":"year"}
    request = ScriptChange.model_validate(dict(kind="script",name="混合研究 · "+plan["code"],
        reason=scope["purpose"],sources={k:dict(snapshot_id=v,structure=grain)
            for k,v in (("panel",scope["panel"]),("indicators",snapshot))},
        recipe=dict(primary="panel",inputs=["panel","indicators"],output_structure=grain,steps=[
            dict(op="join",source="indicators",how="left",cardinality="1:1",left=names[:2],right=names[:2],
                 columns={k:k for k in METRICS})]),**target))
    return snapshot,request.model_dump(mode="json")


def decision(ledger,store,cmd,body):
    plan = store.get(cmd.plan,"plan")
    check(cmd.expected_hash==plan["fingerprint"],"请确认原始方案摘要","MIXED_STALE",409)
    if cmd.kind=="revoke":
        return store.append(cmd.kind,body,cmd.plan)
    check(not reasons(store.sql,plan),"输入或授权已变，须重新提交方案","JOINT_STALE",409)
    if cmd.kind=="authorize":
        return store.append(cmd.kind,body,cmd.plan)
    consent = store.latest("authorize",cmd.plan)
    if not consent:
        raise denied()
    rows,traces = aggregate(ledger,store,plan)
    snapshot,recipe = publish(ledger,store,plan,rows)
    result = store.append("disclose",{**body,"recipe":recipe,"indicator":snapshot,"authorization":consent["id"],
                                      "rows":rows,"traces":traces},cmd.plan)
    store.sql.execute("INSERT INTO mixed_outputs VALUES (?,?,?)",(snapshot,result["id"],"indicator"))
    return result
