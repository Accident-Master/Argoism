"""Authorized D3 calculations and concrete impact evidence."""
import csv
from io import StringIO

from a2_cases import completed, freeze, put_script, run_payload
from a2_support import delegation, grant, prepare_body, selector, session
from argoism.core import Ledger, now
from support import call, ok
from test_stata import confirm_run


FIELDS = ["city_id","year","gdp","population","lag_gdp","group_flag"]


SCRIPT = b"""import csv
import json
import sys
with open(sys.argv[1], encoding='utf-8', newline='') as source:
    rows = list(csv.DictReader(source))
    gdp = [int(row['gdp']) for row in rows if row['gdp']]
    lag = [int(row['lag_gdp']) for row in rows if row['lag_gdp']]
with open(sys.argv[2], 'w', encoding='utf-8') as target:
    json.dump({'count':len(gdp),'sum':sum(gdp),'lag_n':len(lag),'lag_sum':sum(lag)}, target)
"""


def python_run(service, owner, version, *, mode="formal", prepare_only=False, scope=None, dependencies=None, script=SCRIPT):
    active=session(service,version)
    scope=scope or selector(columns=FIELDS)
    selected=grant(service,active,version,owner,scope)
    put_script(service,active).write_bytes(script)
    checkpoint=freeze(service,active)
    body=run_payload(service,active,checkpoint,prepare_body(active,version,selected,scope),mode)
    if dependencies is not None:
        body["research_dependencies"]={"table":dependencies}
    if prepare_only:
        return body
    run=call(service,"/runs",body)
    if mode=="formal":
        ok(confirm_run(service,run))
    return completed(service,run)


def test_impact(service,tmp_path,authority,dimension,master,build,change_gdp,evidence):
    owner=service.init()["owner_id"]
    f1,dims=authority(service),dimension(service)
    v1,_=build(service,master(f1,dims))
    lag_script=SCRIPT.replace(b"gdp = [int(row['gdp']) for row in rows if row['gdp']]",b"gdp = []")
    one=python_run(service,owner,v1,mode="exploration",dependencies={"values":["lag_gdp"]},script=lag_script)
    population=SCRIPT.replace(b"row['gdp']",b"row['population']").replace(
        b"lag = [int(row['lag_gdp']) for row in rows if row['lag_gdp']]",b"lag = []")
    unrelated=python_run(service,owner,v1,mode="exploration",
                         dependencies={"values":["population"]},script=population)
    mentioned=python_run(service,owner,v1,mode="exploration",
                         dependencies={"values":["population"],"mentions":["gdp"]},script=population)
    sampled=python_run(service,owner,v1,mode="exploration",
                       dependencies={"values":["population"],"sample":["gdp"]},
                       script=population.replace(b"if row['population']",b"if row['population'] and row['gdp']"))
    unknown=python_run(service,owner,v1,mode="exploration")
    from test_release import confirm, confirm_payload, draft, preview
    source_pr = draft(service,f1,"patch",patch_or_file_token=[
        {"key":{"city_id":"C02","year":2022},"column":"gdp","value":220}])
    proposed = preview(service,source_pr)
    forecast = proposed["research_impact"]
    assert forecast == ok(service.request("GET",f"/changes/{source_pr}"))["research_impact"]
    changed = {**ok(confirm(service,source_pr,confirm_payload(f1,proposed))),"dataset_id":f1["dataset_id"]}
    report=ok(service.request("GET",f"/research/snapshots/{f1['snapshot_id']}/impact",params={"after":changed["snapshot_id"]}))
    assert report["fields"]==[{"field":"gdp","values_changed":True,"definition_changed":False,"renamed":False}]
    assert {item["run_id"]:item["impact"] for item in report["runs"]}=={
        one["run_id"]:"affected",unrelated["run_id"]:"unaffected",mentioned["run_id"]:"mention_only",
        sampled["run_id"]:"affected",unknown["run_id"]:"unknown"}
    assert {path["field"] for path in report["paths"]}=={"gdp","lag_gdp","gdp_pc"}
    assert forecast["runs"] == report["runs"] and forecast["paths"] == report["paths"]
    assert all(p["source_revision"] == 1 and p["revision"] == 1 for p in report["paths"])
    downstream = ok(service.request("GET",f"/research/snapshots/{f1['snapshot_id']}/fields/gdp/lineage"))
    assert downstream["runs"] == report["runs"]
    assert len(downstream["views"]) == 5 and downstream["views"] == report["views"]
    assert next(r for r in report["runs"] if r["run_id"]==sampled["run_id"])["inputs"][0]["sample"] == ["gdp"]
    path=f"/research/snapshots/{v1['snapshot_id']}/fields/lag_gdp/lineage"
    upstream=ok(service.request("GET",path))
    assert {(x["source_field"],x["role"]) for x in upstream["upstream"]}=={
        ("gdp","value"),("city_id","time"),("year","time"),("city_id","join")}
    active=session(service,v1)
    member=delegation(service,active["session_id"])
    grant(service,active,v1,member["principal_id"],selector(columns=["city_id","year","lag_gdp"]),"download")
    redacted=ok(service.request("GET",path,token=member["delegate_token"]))
    assert redacted["upstream"]==[] and redacted["history"]==[]
    assert redacted["views"]==[] and redacted["runs"]==[]
    request=master(changed,dims,base=v1)
    fields=["city_id","year","gdp","population","group_flag","gdp_pc","lag_gdp"]
    request["recipe"]["steps"].append({"op":"select","columns":{name:("previous_gdp" if name=="lag_gdp" else name) for name in fields}})
    v2,_=build(service,request)
    renamed=ok(service.request("GET",f"/research/snapshots/{v2['snapshot_id']}/fields/previous_gdp/lineage"))
    assert renamed["field"]["variable_id"]==upstream["field"]["variable_id"]
    assert [x["field"] for x in renamed["history"]]==["lag_gdp","previous_gdp"]
    assert [x["revision"] for x in renamed["history"]]==[1,1]
    change=draft(service,changed,"metadata_only",columns_meta={"gdp":{"unit":"亿元","definition":"Reviewed GDP definition"}})
    newer={**ok(confirm(service,change,confirm_payload(changed,preview(service,change)))),"dataset_id":changed["dataset_id"]}
    meta=ok(service.request("GET",f"/research/snapshots/{changed['snapshot_id']}/impact",params={"after":newer["snapshot_id"]}))
    assert meta["fields"]==[{"field":"gdp","values_changed":False,"definition_changed":True,"renamed":False}]
    v3,_=build(service,master(newer,dims,base=v2))
    updated=ok(service.request("GET",f"/research/snapshots/{v3['snapshot_id']}/fields/gdp_pc/lineage"))
    assert [x["revision"] for x in updated["history"]]==[1,1,2]
    modified=master(newer,dims,base=v3)
    modified["recipe"]["steps"][1]["factor"]="20000"
    v4,_=build(service,modified)
    modified_lineage=ok(service.request("GET",f"/research/snapshots/{v4['snapshot_id']}/fields/gdp_pc/lineage"))
    assert [x["revision"] for x in modified_lineage["history"]]==[1,1,2,3]
    recovered=ok(service.request("GET",f"/runs/{one['run_id']}/results"))
    assert recovered["receipt_hash"]==one["receipt_hash"] and recovered["result"]==one["result"]
    evidence(tmp_path,"lineage-impact.json",{"forecast":forecast,"impact":report,"upstream":upstream,"renamed":renamed,
                                            "restricted":redacted,"historical_receipt":one["receipt_hash"],
                                            "metadata_only":meta,"formula_revisions":modified_lineage})
    return owner


def column_sum(service,owner,version,field,*,mentions=(),unknown=False):
    script = b"""import csv, json, sys
with open(sys.argv[1], encoding='utf-8', newline='') as stream:
    total = sum(float(row['COLUMN']) for row in csv.DictReader(stream) if row['COLUMN'])
with open(sys.argv[2], 'w', encoding='utf-8') as out:
    json.dump({'sum':total},out)
""".replace(b"COLUMN",field.encode())
    scope = selector(columns=["city_id","year",field,*mentions])
    dependencies = None if unknown else {"values":[field],"mentions":list(mentions)}
    return python_run(service,owner,version,scope=scope,dependencies=dependencies,script=script)


def paired_impact(service,tmp_path,owner,pair,build,evidence):
    first,_ = build(service,pair())
    names = ("peer_flag","own_flag")
    old = [column_sum(service,owner,first,name) for name in names]
    second,review = build(service,pair("alternative",first),loss=True)
    new = [column_sum(service,owner,second,name) for name in names]
    assert [[run["result"]["sum"] for run in runs] for runs in [old,new]] == [[2,2],[3,2]]
    report = ok(service.request("GET",f"/research/snapshots/{first['snapshot_id']}/impact",
                                params={"after":second["snapshot_id"]}))
    assert {r["run_id"]:r["impact"] for r in report["runs"]} == {
        old[0]["run_id"]:"affected",old[1]["run_id"]:"unaffected"}
    assert review["research_impact"]["runs"] == report["runs"]
    aliases = ("comparison","local")
    third,_ = build(service,pair("alternative",second,aliases),loss=True)
    histories = []
    for name,alias in zip(names,aliases,strict=True):
        history = ok(service.request("GET",f"/research/snapshots/{third['snapshot_id']}/fields/{alias}/lineage"))
        assert [h["field"] for h in history["history"]] == [name,name,alias]
        assert [h["revision"] for h in history["history"]] == ([1,2,2] if name=="peer_flag" else [1,1,1])
        assert {x["source_field"] for x in history["upstream"]} == (
            {"alternative","city_id","group_flag"} if name=="peer_flag" else {"city_id","group_flag"})
        histories.append(history)
    assert histories[0]["field"]["variable_id"] != histories[1]["field"]["variable_id"]
    for run in old:
        retained = ok(service.request("GET",f"/runs/{run['run_id']}/results"))
        assert retained["receipt_hash"] == run["receipt_hash"] and retained["result"] == run["result"]
    evidence(tmp_path,"paired-impact.json",{"before":old,"after":new,"review":review,
                                           "comparison":report,"histories":histories})


def test_formal(service,tmp_path,authority,dimension,master,build,change_gdp,evidence):
    owner=service.init()["owner_id"]
    f1,dims=authority(service),dimension(service)
    v1,_=build(service,master(f1,dims))
    active=session(service,v1)
    member=delegation(service,active["session_id"])
    token=member["delegate_token"]
    narrow=selector("C01")
    downloading=grant(service,active,v1,member["principal_id"],narrow,"download")
    running=grant(service,active,v1,member["principal_id"],narrow,"compute")
    download=call(service,"/inputs/prepare",prepare_body(active,v1,downloading,narrow),token=token)
    url=f"/inputs/{download['view_ref']}/download"
    raw=service.request("GET",url,token=token)
    rows=list(csv.DictReader(StringIO(raw.text)))
    assert len(rows)==6 and sum(int(row["gdp"]) for row in rows)==750
    compute=call(service,"/inputs/prepare",prepare_body(active,v1,running,narrow),token=token)
    assert service.request("GET",f"/inputs/{compute['view_ref']}/download",token=token).status_code==403
    call(service,f"/grants/{downloading}/revoke",{})
    assert service.request("GET",url,token=token).status_code==403
    with Ledger(service.root).connection(write=True) as sql:
        sql.execute("UPDATE data_grants SET valid_from=?,expires_at=? WHERE id=?",(now(-120),now(-1),running))
    assert service.request("POST","/inputs/prepare",json=prepare_body(active,v1,running,narrow),token=token).status_code==403

    first=python_run(service,owner,v1)
    assert first["result"]=={"count":29,"sum":9530,"lag_n":24,"lag_sum":7780}
    body=python_run(service,owner,v1,prepare_only=True)
    pending=call(service,"/runs",body)
    full_snapshot={"session_id":body["session_id"],"mode":"formal",**{
        name:body["inputs"][0][name] for name in ("snapshot_id","grant_id","selector")}}
    call(service,"/inputs/prepare",full_snapshot,key="formal-view-before-source-change")
    changed=change_gdp(service,f1)
    replay=service.request("POST","/inputs/prepare",json=full_snapshot,key="formal-view-before-source-change")
    assert replay.status_code==409 and replay.json()["error_code"]=="RESEARCH_SOURCE_STALE"
    refused=confirm_run(service,pending)
    assert refused.status_code==409 and refused.json()["error_code"]=="RESEARCH_SOURCE_STALE"
    assert service.request("POST","/runs",json=body).json()["error_code"]=="RESEARCH_SOURCE_STALE"
    historical=ok(service.request("GET",f"/runs/{first['run_id']}/results"))
    assert historical["receipt_hash"]==first["receipt_hash"] and historical["upstream_changed"]
    v2,review=build(service,master(changed,dims,base=v1))
    assert {(x["key"]["city_id"],x["key"]["year"],x["field"]):(x["before"],x["after"])
            for x in review["diff"]["cells"]}=={
        ("C02",2022,"gdp"):(None,220),("C02",2022,"gdp_pc"):(None,"100000.000000"),
        ("C02",2023,"lag_gdp"):(None,220)}
    second=python_run(service,owner,v2)
    assert second["result"]=={"count":30,"sum":9750,"lag_n":25,"lag_sum":8000}
    active=session(service,v2)
    scope=selector(columns=["city_id","year","gdp","group_flag"])
    gid=grant(service,active,v2,owner,scope)
    stata_request={**prepare_body(active,v2,gid,scope),"mode":"formal","outcome":"gdp",
                   "predictor":"group_flag","cluster":"city_id"}
    planned=call(service,"/stata/preview",stata_request)
    submitted=call(service,"/stata/runs",{**stata_request,"expected_preview_hash":planned["preview_hash"]})
    ok(confirm_run(service,submitted))
    stata=completed(service,submitted)
    assert stata["result"]["observations"]==30 and stata["result"]["clusters"]==5
    assert planned["data"]["input_rows"]==30
    assert planned["data"]["eligible_sample_keys_sha256"]==stata["result"]["sample_keys_sha256"]
    from argoism.core import digest
    expected_keys = [(f"C{i:02}",str(year)) for i in range(1,6) for year in range(2020,2026)]
    assert digest(expected_keys)==stata["result"]["sample_keys_sha256"]
    native=ok(service.request("GET",f"/runs/{stata['run_id']}/logs"))
    refused_accept=service.request("POST",f"/runs/{stata['run_id']}/accept",
                                   json={"expected_receipt_hash":stata["receipt_hash"],"decision":"accepted","reason":"demo"})
    assert refused_accept.status_code==403
    exact_input={**prepare_body(active,v2,gid,scope),"mode":"formal"}
    call(service,"/inputs/prepare",exact_input,key="formal-view-before-master-change")
    third=master(changed,dims,base=v2)
    third["recipe"]["steps"][1]["factor"]="20000"
    build(service,third)
    for key in ("fresh-key","formal-view-before-master-change"):
        obsolete=service.request("POST","/inputs/prepare",json=exact_input,key=key)
        assert obsolete.status_code==409 and obsolete.json()["error_code"]=="CANONICAL_REQUIRED"
    stata_obsolete=service.request("POST","/stata/preview",json=stata_request)
    assert stata_obsolete.status_code==409 and stata_obsolete.json()["error_code"]=="CANONICAL_REQUIRED"
    evidence(tmp_path,"formal-v1-v2.json",{"download":rows,"preview":review,"first":first,"second":second,
                                            "stale":refused.json(),"stale_view_replay":replay.json(),
                                            "stale_master":obsolete.json(),"stale_master_stata":stata_obsolete.json(),
                                            "stata":stata,"stata_locks":planned,"expected_sample_keys":expected_keys,
                                            "stata_logs":native,"acceptance":refused_accept.json()})
