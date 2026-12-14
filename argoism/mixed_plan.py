"""Resolve geography and freeze eligible observations. No existence hints for J3/private cases."""
from collections import defaultdict

from argoism.access import active_binding, session_for
from argoism.core import denied, digest
from argoism.datasets import for_actor
from argoism.mixed_policy import candidates, linked, plan_for, reasons
from argoism.mixed_records import check
from argoism.research_structure import analytical_table, source_table


def mapping(store,cmd,body):
    case = store.get(cmd.case,"case")
    if case["body"]["policy"]!="J1":
        raise denied(404)
    city = store.get(cmd.city,"city")
    info = city["body"]
    year = case["body"]["year"]
    options = candidates(store.heads("city"),cmd.alias,year)
    check(store.current(city) and info["since"]<=year<=info["until"],"城市版本与资料年份不符")
    if options!=[cmd.city] or info["event"]!="stable" or cmd.previous:
        check(cmd.reason,"重名、区划调整、未知别名或重映射须人工核定并说明","MAPPING_REVIEW",409)
    body.update(options=options,city_id=info["city_id"],year=year)
    return store.append("mapping",body,cmd.case,cmd.previous)


def panel_rows(ledger,store,session_id,snapshot):
    session = session_for(store.sql,store.actor,session_id)
    if not active_binding(store.sql,session,snapshot) or linked(store.sql,snapshot):
        raise denied(404)
    _,record,manifest = source_table(ledger,store.sql,store.actor,snapshot)
    check(store.sql.execute("SELECT 1 FROM dataset_heads WHERE snapshot_id=?",(snapshot,)).fetchone(),
          "请绑定当前面板版本","MIXED_STALE",409)
    check(set(manifest.key_fields)=={"city_id","year"},"请选择以 city_id 和 year 为键的权威面板")
    data = analytical_table(for_actor(ledger,store.sql,store.actor),manifest)
    keys = [(row["city_id"],row["year"]) for row in data.select(["city_id","year"]).to_pylist()]
    check(keys and all(isinstance(c,str) and type(y)==int for c,y in keys) and len(keys)==len(set(keys)),
          "城市须为文本，年份须为整数，城市年度须唯一")
    check(not set(data.column_names)&{"mentioned","coded_n","sample_n"},"面板已有同名指标，请先消除歧义")
    return session,record,manifest,keys


def available(store,keys):
    cities = store.heads("city")
    matches = []
    sample = set(keys)
    for record in store.heads("mapping"):
        item = record["body"]
        case = store.get(item["case"],"case")["body"]
        if (case["policy"]=="J1" and (item["city_id"],item["year"]) in sample
                and store.current(store.get(item["city"],"city"))
                and item["options"]==candidates(cities,item["alias"],item["year"])):
            matches.append({"mapping":record["id"],"case":item["case"],"title":case["title"],
                            "city_id":item["city_id"],"year":item["year"]})
    return sorted(matches,key=lambda m:(m["city_id"],m["year"],m["case"]))


def indicator(groups):
    # Any yes suffices within one counted unit. A no requires every segment to be known.
    decisions = ["yes" if "yes" in v else "no" if set(v)=={"no"} else None for v in groups.values()]
    n = len(decisions)
    positives = decisions.count("yes")
    known = n-decisions.count(None)
    return dict(sample_n=n or None,coded_n=known if n else None,
                mentioned=positives if positives or (known and known==n) else None)


def plan(ledger,store,cmd):
    session,record,manifest,keys = panel_rows(ledger,store,cmd.session,cmd.panel)
    check(cmd.purpose==session["purpose"] and cmd.since<=cmd.until,"用途或年份不符")
    if cmd.previous_master:
        old = plan_for(store.sql,cmd.previous_master)
        check(old and linked(store.sql,cmd.previous_master)["role"]=="master"
              and old["owner_id"]==store.owner and old["body"]["panel_dataset"]==manifest.dataset_id
              and store.sql.execute("SELECT 1 FROM dataset_heads WHERE snapshot_id=?",(cmd.previous_master,)).fetchone(),
              "请选择同一面板当前的混合主库版本")
    options = {m["mapping"]:m for m in available(store,keys)}
    if not set(cmd.mappings)<=options.keys():
        raise denied(404)
    check(len(cmd.mappings)==len(set(cmd.mappings)),"不可重复选择映射")
    selected = {options[i]["case"]:options[i] for i in cmd.mappings}
    consensus = store.get(cmd.consensus,"consensus")
    rnd = store.get(consensus["body"]["round"],"round")
    check(rnd["body"]["session"]==cmd.session,"编码轮次须属于此绑定会话")
    book = store.get(rnd["body"]["book"],"book")
    deps = {cmd.consensus,rnd["id"],book["id"],*cmd.mappings}
    resolutions = []
    synthetic = manifest.synthetic
    for identifier in cmd.mappings:
        item = store.get(identifier,"mapping")["body"]
        check(cmd.since<=item["year"]<=cmd.until,"映射在批准时段外")
        deps.add(item["city"])
        resolutions.append(dict(alias=item["alias"],year=item["year"],options=item["options"]))
    represented = set()
    for key in consensus["body"]["choices"]:
        a = store.get(key,"anchor")["body"]
        if a["case"] not in selected:
            continue
        case = store.get(a["case"],"case")["body"]
        synthetic |= case["synthetic"]
        represented.add(a["case"])
        deps.add(a["case"])
        deps.add(key)
        doc = a["document"]
        while doc:
            deps.add(doc)
            doc = store.get(doc,"material")["body"]["source"]
    check(represented==set(selected),"每个选定案例都须有本轮编码单元")
    scope = cmd.model_dump(exclude={"kind"})
    body = dict(scope=scope,panel_dataset=manifest.dataset_id,panel_hash=record["manifest_hash"],
                binding_revision=session["data_binding_revision"],synthetic=synthetic,
                dependencies=sorted(deps),resolutions=resolutions,
                input_hashes={i:store.get(i)["fingerprint"] for i in sorted(deps)},
                code=rnd["body"]["code"],definition=book["body"]["codes"][rnd["body"]["code"]],
                rule="城市年度内同一计数单位只计一次，任一肯定计肯定，全否才计否。分母为已判定单位。无资料或无肯定且有未知时分子留空。",
                limit="仅描述所选引文，有部分缺失时肯定数为已知下界，不推断城市总体。")
    check(not reasons(store.sql,{"body":body,"owner_id":store.owner,"id":None}),
          "来源、手册、编码或映射已更新，请重新核定","JOINT_STALE",409)
    return store.append("plan",body)


def aggregate(ledger,store,proposal):
    """Only invoked inside an explicit, authorized disclosure transaction."""
    body = proposal["body"]
    scope = body["scope"]
    _,record,_,keys = panel_rows(ledger,store,scope["session"],scope["panel"])
    check(record["manifest_hash"]==body["panel_hash"] and
          all(store.get(i)["fingerprint"]==h for i,h in body["input_hashes"].items()),"联合锁已变化","JOINT_STALE",409)
    selected = {m["stream"]:m for m in (store.get(i,"mapping") for i in scope["mappings"])}
    decisions = store.get(scope["consensus"],"consensus")["body"]["choices"]
    cells = defaultdict(lambda:defaultdict(list))
    traces = []
    for key,value in decisions.items():
        a = store.get(key,"anchor")["body"]
        if a["case"] not in selected:
            continue
        case = store.get(a["case"],"case")["body"]
        mapping = selected[a["case"]]
        m = mapping["body"]
        group = {"case":a["case"],"segment":key,"respondent":case["respondent"]}[scope["unit"]]
        cells[m["city_id"],m["year"]][group].append(value)
        traces.append(dict(anchor=key,mapping=mapping["id"],city_id=m["city_id"],year=m["year"],value=value))
    return [dict(city_id=c,year=y,**indicator(cells[c,y])) for c,y in keys],traces
