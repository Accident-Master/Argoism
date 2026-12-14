import csv
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tarfile

import pyarrow as pa
import pytest
import requests

from argoism.core import Ledger
from b3_workbench_cases import snapshot
from conftest import start
from support import call, dataset, import_request, ok, stage_file
from test_formats import import_format, parquet_bytes


BASELINE = "36d4b4572127a5aef06977e0398698bab1111bd1"
F1 = (Path(__file__).resolve().parents[2] / "examples/cda/authority.csv").read_bytes()
PANEL = {"kind":"panel", "entity":["city_id"], "wave":"year"}


def evidence(tmp_path, name, value):
    root = tmp_path / "b4-evidence"
    root.mkdir(exist_ok=True)
    (root / name).write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str)+"\n", encoding="utf-8")


def jsonl(rows):
    return b"".join((json.dumps(row)+"\n").encode() for row in rows)


def records():
    return [{**row, "year":int(row["year"])} for row in csv.DictReader(StringIO(F1.decode()))]


def construct_baseline(tmp_path, *, run_old=False):
    checkout = tmp_path / "baseline"
    checkout.mkdir()
    archive = tmp_path / "baseline.tar"
    subprocess.run(["git", "archive", f"--output={archive}", BASELINE], check=True, timeout=25)
    with tarfile.open(archive) as stream:
        stream.extractall(checkout, filter="data")
    root = tmp_path / "upgrade-instance"
    with start(root, tmp_path / "b3-server.log", cwd=checkout) as legacy:
        owner = legacy.init()["owner_id"]
        csv_source = authority(legacy)
        rows = [{"city_id":row["city_id"], "year":row["year"]} for row in records()]
        typed, _ = import_format(legacy, "historical.jsonl", jsonl(rows),
                                 {"key_fields":["city_id","year"],"partition_by":"year"})
        expected = [snapshot(legacy, item["snapshot_id"]) for item in (csv_source, typed)]
        with Ledger(root).connection() as sql:
            old_rows = [tuple(row) for row in sql.execute(
                "SELECT id,manifest_json,manifest_hash,dictionary_hash FROM dataset_snapshots ORDER BY id")]
            assert sql.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0002_run_termination"
            assert sql.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name!='alembic_version'").fetchone()[0] == 22
            assert sql.execute("PRAGMA foreign_key_check").fetchall() == []
        if run_old:
            from research_release_cases import legacy_run
            first = legacy_run(legacy, csv_source, owner)
            assert first["result"] == {"count":6,"sum":750}
            return root, expected, old_rows, first
    return root, expected, old_rows


def test_statistical_structure(tmp_path):
    root, expected, old_rows = construct_baseline(tmp_path)
    for attempt in range(2):
        with start(root, tmp_path / f"upgrade-{attempt}.log") as service:
            assert [snapshot(service,item["snapshot_id"]) for item in expected] == expected
            with Ledger(root).connection() as sql:
                assert [tuple(row) for row in sql.execute(
                    "SELECT id,manifest_json,manifest_hash,dictionary_hash FROM dataset_snapshots ORDER BY id")] == old_rows
                assert sql.execute("PRAGMA foreign_key_check").fetchall() == []
                assert sql.execute("SELECT count(*) FROM snapshot_columns").fetchone()[0] == sum(len(item["columns"]) for item in expected)
            full = call(service, f"/research/structures/{expected[0]['snapshot_id']}", PANEL, key="same")
    assert full["row_count"] == 30
    with start(root, tmp_path / "server.log") as service:
        short = dataset(service, b"\n".join(row for row in F1.splitlines() if not row.startswith(b"C05,2020"))+b"\n", name="Nonbalanced")
        nonbalanced = call(service,f"/research/structures/{short['snapshot_id']}",PANEL)
        assert nonbalanced["row_count"] == 29
        samples = [{"wave":wave,"sample":sample,"id":index} for index,(wave,sample) in enumerate([(1,"01"),(2,"01"),(2,"02")],1)]
        repeated, _ = import_format(service,"survey.jsonl",jsonl(samples),{"key_fields":["wave","sample"]})
        verified = call(service,f"/research/structures/{repeated['snapshot_id']}",
                        {"kind":"repeated_cross_section","entity":["sample"],"wave":"wave"})
        cross, _ = import_format(service,"cross.jsonl",jsonl(samples[:1]),{"key_fields":["sample"]})
        single = call(service,f"/research/structures/{cross['snapshot_id']}",{"kind":"cross_section","entity":["sample"]})
        assert single["row_count"] == 1
        panel_errors = []
        panel_rows = [{"id":1,"city_id":"C01","year":2020}, {"id":2,"city_id":"C01","year":2021}]
        for replacement in ({"year":2020}, {"city_id":""}, {"year":None}):
            rows = [panel_rows[0], {**panel_rows[1], **replacement}]
            artifact, _ = import_format(service,"bad-panel.jsonl",jsonl(rows),{"key_fields":["id"]})
            with Ledger(root).connection() as sql:
                before = sql.execute("SELECT count(*) FROM dataset_snapshots").fetchone()[0]
            refused = service.request("POST", f"/research/structures/{artifact['snapshot_id']}", json=PANEL)
            assert refused.status_code == 422 and refused.json()["location"]["row"] == 2
            with Ledger(root).connection() as sql:
                after = sql.execute("SELECT count(*) FROM dataset_snapshots").fetchone()[0]
                assert before == after
                assert not sql.execute("SELECT 1 FROM research_structures WHERE snapshot_id=?", (artifact["snapshot_id"],)).fetchone()
            panel_errors.append({"source":rows,"before":before,"after":after,"error":refused.json()})
        malformed = [samples+[{"wave":2,"sample":"01","id":4}], samples+[{"wave":None,"sample":"03","id":4}],
                     samples+[{"wave":2,"sample":"","id":4}]]
        errors = []
        for rows in malformed:
            source,_ = import_format(service,"irregular.jsonl",jsonl(rows),{"key_fields":["id"]})
            with Ledger(root).connection() as sql:
                prior = sql.execute("SELECT count(*) FROM dataset_snapshots").fetchone()[0]
            refusal=service.request("POST",f"/research/structures/{source['snapshot_id']}",
                                    json={"kind":"repeated_cross_section","entity":["sample"],"wave":"wave"})
            assert refusal.status_code==422 and refusal.json()["location"]["row"]==4
            with Ledger(root).connection() as sql:
                assert sql.execute("SELECT count(*) FROM dataset_snapshots").fetchone()[0]==prior
                assert sql.execute("SELECT count(*) FROM research_structures WHERE snapshot_id=?",
                                   (source["snapshot_id"],)).fetchone()[0]==0
            errors.append(refusal.json())
        wrong=service.request("POST",f"/research/structures/{repeated['snapshot_id']}",
                              json={"kind":"cross_section","entity":["id"]})
        assert wrong.status_code==422
    evidence(tmp_path,"structure-upgrade.json",{"legacy_commit":BASELINE,"unchanged_manifests":[r[2] for r in old_rows],
             "full":full,"nonbalanced":nonbalanced,"repeated":verified,"single":single,
             "invalid_panels":panel_errors,"errors":[*errors,wrong.json()]})


def recipe(sources, primary, steps, structure, *, base=None, name="Research master"):
    return {"kind":"script","name":name,"reason":"Frozen research specification",
            "sources":{k:{"snapshot_id":item["snapshot_id"],"structure":grain} for k,(item,grain) in sources.items()},
            "recipe":{"inputs":list(sources),"primary":primary,"steps":steps,"output_structure":structure},
            **({"base_snapshot_id":base["snapshot_id"],"dataset_id":base["dataset_id"]} if base else {})}


def draft(service, request, **options):
    return call(service,"/changes",request,**options)["candidate_id"]


def preview(service, candidate, **options):
    return service.request("POST",f"/changes/{candidate}/preview",json={},**options)


def body_for(value, *, loss=False):
    return {"expected_base":value["base_snapshot_id"],"expected_hash":value["bound_hash"],
            "accept_loss":loss,"reason":"I reviewed the lock and diff"}


def publish(service, candidate, body, **options):
    return service.request("POST",f"/changes/{candidate}/confirm",json=body,**options)


def build(service, request, *, loss=False):
    identifier=draft(service,request)
    proposed=ok(preview(service,identifier))
    result=ok(publish(service,identifier,body_for(proposed,loss=loss)))
    return result,proposed


def output(service, result):
    from argoism.auth import identity
    from argoism.datasets import for_actor, load_snapshot
    from argoism.format_service import load_data
    ledger=Ledger(service.root)
    with ledger.connection() as sql:
        actor=identity(sql,"Bearer "+service.token)
        _,_,manifest=load_snapshot(sql,actor,result["snapshot_id"])
        return load_data(for_actor(ledger,sql,actor),manifest)[0].to_pylist()


def authority(service, data=F1):
    token=ok(stage_file(service,data,"f1.csv"))["file_token"]
    request=import_request(token,name="F1 authority")
    request["columns_meta"]["population"]={"unit":"万人"}
    return call(service,"/datasets/import",request)


def dimension(service, cities=(1,2,3,4,5)):
    values=pa.table({"city_id":[f"C{i:02}" for i in cities],"group_flag":[int(i<3) for i in cities]})
    return import_format(service,"attributes.parquet",parquet_bytes(values),{"key_fields":["city_id"]})[0]


def master(f1, dims, *, base=None):
    cols={"group_flag":"group_flag"}
    steps=[{"op":"join","source":"cities","left":["city_id"],"right":["city_id"],"how":"left",
            "cardinality":"m:1","columns":cols},
           {"op":"ratio","field":"gdp","denominator":"population","from_unit":"亿元","denominator_unit":"万人",
            "output":"gdp_pc","unit":"元/人","factor":"10000"},
           {"op":"lag_year","field":"gdp","output":"lag_gdp","entity":["city_id"],"year":"year"}]
    return recipe({"main":(f1,PANEL),"cities":(dims,{"kind":"cross_section","entity":["city_id"]})},
                  "main",steps,PANEL,base=base)


def change_gdp(service, original):
    from test_release import confirm, confirm_payload, draft as legacy_draft, preview as legacy_preview
    identifier=legacy_draft(service,original,"patch",patch_or_file_token=[
        {"key":{"city_id":"C02","year":2022},"column":"gdp","value":220}])
    plan=legacy_preview(service,identifier)
    result=ok(confirm(service,identifier,confirm_payload(original,plan)))
    return {**result,"dataset_id":original["dataset_id"]}


def test_weighted_cohorts(service,tmp_path):
    service.init()
    values=[(1,"X",10,1),(1,"X",20,3),(1,"Y",5,2),(1,"Y",9,2),
            (2,"X",20,1),(2,"X",30,3),(2,"Y",7,2),(2,"Y",11,2)]
    rows=[{"wave":wave,"cohort":group,"sample_id":i%4+1,"value":value,"weight":weight}
          for i,(wave,group,value,weight) in enumerate(values)]
    def put(data):
        return import_format(service,"survey.jsonl",jsonl(data),{"key_fields":["sample_id","wave"]})[0]
    def construct(item):
        return recipe({"survey":(item,{"kind":"repeated_cross_section","entity":["sample_id"],"wave":"wave"})},
                      "survey",[{"op":"weighted","cohort":"cohort","wave":"wave","value":"value","cell_weight_col":"weight"}],
                      {"kind":"pseudo_panel","entity":["cohort"],"wave":"wave"})
    initial,locked=build(service,construct(put(rows)))
    read=output(service,initial)
    assert [(x["wave"],x["cohort"],x["weighted_mean"]) for x in sorted(read,key=lambda x:(x["wave"],x["cohort"]))]==[
        (1,"X",Decimal("17.5")),(1,"Y",Decimal("7")),(2,"X",Decimal("27.5")),(2,"Y",Decimal("9"))]
    assert all(x["n"]==x["valid_n"]==2 and x["sum_weight"]==4 for x in read)
    assert [Decimal(x["weighted_mean"]) for x in locked["sample"]] == [x["weighted_mean"] for x in read]
    zeros, _ = build(service,construct(put([{**rows[0],"value":0},*rows[1:]])))
    zero_cell = output(service,zeros)[0]
    assert zero_cell["weighted_mean"] == 15 and zero_cell["valid_n"] == 2 and zero_cell["sum_weight"] == 4
    permuted,_=build(service,construct(put(list(reversed(rows)))))
    assert permuted["content_hash"]==initial["content_hash"]
    changed,_=build(service,construct(put([rows[0],{**rows[1],"weight":1},*rows[2:]])))
    assert output(service,changed)[0]["weighted_mean"]==15
    exclusions=[]
    for replacements in [{1:{"value":None}},{0:{"value":None},1:{"value":None}}]:
        item,_=build(service,construct(put([{**row,**replacements.get(i,{})} for i,row in enumerate(rows)])))
        exclusions.append(output(service,item)[0])
    assert exclusions[0]["excluded_n"]==1 and exclusions[0]["weighted_mean"]==10
    assert exclusions[1]["valid_n"]==0 and exclusions[1]["weighted_mean"] is None and exclusions[1]["missing_reason"]
    errors=[]
    for invalid_cell in [{"weight":0},{"weight":-1},{"weight":None},{"cohort":None}]:
        result=preview(service,draft(service,construct(put([{**rows[0],**invalid_cell},*rows[1:]]))))
        assert result.status_code==422 and result.json()["location"]["row"]==1
        errors.append(result.json())
    from test_formats import stage_format, preview_format
    bad = stage_format(service,"nonfinite.jsonl",jsonl([{**rows[0],"weight":float("inf")},*rows[1:]]),
                       {"key_fields":["sample_id","wave"]})
    rejected = preview_format(service,bad)
    assert rejected.status_code == 422 and rejected.json()["location"]["field"] == "weight"
    evidence(tmp_path,"cohorts.json",{"rows":rows,"lock":locked,"read":read,"exclusions":exclusions,
             "zero":zero_cell,"equal_weights":output(service,changed)[0],"failures":[*errors,rejected.json()]})


def paired_fixture(service):
    sample = (b"city_id,year,gdp,population,peer,alternative\n"
              b"C01,2022,100,10,C03,C02\nC02,2022,200,20,C01,C01\nC03,2022,300,30,C02,C02\n")
    data, cities = authority(service,sample), dimension(service,(1,2,3))

    def request(key="peer", base=None, names=("peer_flag","own_flag")):
        steps = [dict(op="join", source="cities", left=[left], right=["city_id"],
                      how="left", cardinality="m:1", columns={"group_flag":alias})
                 for left,alias in zip((key,"city_id"),names,strict=True)]
        return recipe({"main":(data,PANEL),"cities":(cities,{"kind":"cross_section","entity":["city_id"]})},
                      "main",steps,PANEL,base=base,name="City roles")
    return request


def test_join_accounting(service,tmp_path):
    service.init()
    f1=authority(service)
    plan=master(f1,dimension(service,(1,2,3,4,99)))
    versions=[]
    for how,count in [("left",30),("inner",24)]:
        plan["recipe"]["steps"][0]["how"]=how
        identifier=draft(service,plan)
        inspected=ok(preview(service,identifier))
        stats=inspected["report"]["joins"][0]
        assert [stats[field] for field in ("left_rows","left_matched","left_only","right_only","output_rows")]==[30,24,6,1,count]
        assert publish(service,identifier,body_for(inspected)).json()["error_code"]=="MATCH_LOSS_REVIEW"
        published=ok(publish(service,identifier,body_for(inspected,loss=True)))
        rows=output(service,published)
        assert len(rows)==count and all(row["group_flag"] is None for row in rows if row["city_id"]=="C05")
        actual = {(r["city_id"],r["year"]):r["group_flag"] for r in rows}
        expected = {(f"C{i:02}",year):int(i<3) if i<5 else None
                    for i in range(1,6 if how=="left" else 5) for year in range(2020,2026)}
        assert actual == expected
        versions.append({"preview":inspected,"publication":published,"readback":rows})
    plan["recipe"]["steps"][0]["cardinality"]="1:1"
    assert preview(service,draft(service,plan)).status_code==422
    plan["recipe"]["steps"][0]["cardinality"]="m:1"
    plan["recipe"]["steps"][0]["columns"]={"group_flag":"gdp"}
    assert preview(service,draft(service,plan)).status_code==422
    yearly = [{"city_id":row["city_id"],"year":row["year"],"group_flag":1} for row in records()]
    annual,_=import_format(service,"annual.parquet",parquet_bytes(pa.Table.from_pylist(yearly)),{"key_fields":["city_id","year"]})
    plan=master(f1,annual)
    plan["sources"]["cities"]["structure"]=PANEL
    plan["recipe"]["steps"][0].update(left=["city_id","year"],right=["city_id","year"],cardinality="1:1")
    annual_d2,exact=build(service,plan)
    assert exact["report"]["joins"][0]["left_matched"]==30 and len(output(service,annual_d2))==30
    plan["recipe"]["steps"][0].update(left=["city_id"],right=["city_id"],cardinality="m:1")
    assert preview(service,draft(service,plan)).json()["location"]["row"]==2
    plan["recipe"]["steps"][0].update(left=["year"],right=["city_id"])
    incompatible=preview(service,draft(service,plan))
    assert incompatible.status_code==422 and incompatible.json()["location"]["field"]=="year"
    plan["recipe"]["steps"][0].update(left=["gdp"],right=["year"])
    empty=preview(service,draft(service,plan))
    assert empty.status_code==422 and "row" in empty.json()["location"]
    plan["recipe"]["steps"][0]["cardinality"]="m:m"
    assert service.request("POST","/changes",json=plan).status_code==422
    versions.append({"one_to_one":exact,"type_mismatch":incompatible.json(),"empty_key":empty.json()})
    evidence(tmp_path,"joins.json",versions)
    paired, review = build(service,paired_fixture(service)())
    rows = output(service,paired)
    assert [(r["city_id"],r["peer_flag"],r["own_flag"]) for r in rows] == [
        ("C01",0,1),("C02",1,1),("C03",1,0)]
    assert review["sample"] == rows
    assert [(j["left_matched"],j["left_only"],j["right_only"]) for j in review["report"]["joins"]] == [(3,0,0)]*2
    evidence(tmp_path,"paired-joins.json",{"preview":review,"published":paired,"readback":rows})


def test_locked_recipe(service,tmp_path):
    service.init()
    dims=dimension(service)
    data=authority(service)
    req=master(data,dims)
    dataset,proposed=build(service,req)
    view=output(service,dataset)
    assert view[0]["gdp_pc"]==100000 and view[0]["lag_gdp"] is None and view[1]["lag_gdp"]==100
    reads=[call(service,f"/research/snapshots/{dataset['snapshot_id']}/reconstruct",{}) for _ in range(2)]
    assert reads[0]==reads[1] and reads[0]["content_hash"]==dataset["content_hash"]
    req["recipe"]["steps"][1]["factor"]="20000"
    revised,new=build(service,req)
    assert output(service,revised)[0]["gdp_pc"]==200000 and proposed["definition_hash"]!=new["definition_hash"]
    fixture=F1.decode().splitlines()
    header=fixture[0].split(",")
    changed_rows=list(csv.DictReader(StringIO(F1.decode())))
    for row in changed_rows:
        if (row["city_id"],row["year"])==("C01","2020"):
            row["gdp"]="105"
        if (row["city_id"],row["year"])==("C02","2020"):
            row["population"]="0"
    changed_rows=[row for row in changed_rows if (row["city_id"],row["year"])!=("C01","2021")]
    modified=StringIO()
    writer=csv.DictWriter(modified,header)
    writer.writeheader()
    writer.writerows(changed_rows)
    varied,extra=build(service,master(authority(service,modified.getvalue().encode()),dims))
    rows=output(service,varied)
    assert rows[0]["gdp_pc"]==105000 and rows[1]["year"]==2022 and rows[1]["lag_gdp"] is None
    assert next(row for row in rows if row["city_id"]=="C02")["gdp_pc"] is None
    assert extra["report"]["diagnoses"][0]["zero_denominator"]==1
    req["recipe"]["steps"][1]["field"]="absent"
    assert preview(service,draft(service,req)).status_code==422
    filtered=master(data,dims)
    filtered["recipe"]["steps"].append({"op":"filter","field":"gdp","comparison":"not_null"})
    filtered_result, filtered_plan=build(service,filtered)
    assert len(output(service,filtered_result))==29 and filtered_plan["definition_hash"]!=proposed["definition_hash"]
    cycle=master(data,dims)
    cycle["recipe"]["steps"][1]["field"]="gdp_pc"
    assert preview(service,draft(service,cycle)).status_code==422
    overflow=master(data,dims)
    overflow["recipe"]["steps"][1]["factor"]="9"*40
    refused=preview(service,draft(service,overflow))
    assert refused.status_code==422 and "numeric range" in refused.json()["message"]
    overflow["recipe"]["steps"]*=9
    assert service.request("POST","/changes",json=overflow).status_code==422
    evidence(tmp_path,"construction.json",{"initial":proposed,"reconstruction":reads,"changed_definition":new,
              "variants":extra,"filter":filtered_plan,"overflow":refused.json()})


def test_script_change(service,tmp_path):
    service.init()
    source=authority(service)
    dims=dimension(service)
    identifier=draft(service,master(source,dims))
    plan=ok(preview(service,identifier))
    with Ledger(service.root).connection() as sql:
        assert sql.execute("SELECT 1 FROM datasets WHERE id=?",(plan["dataset_id"],)).fetchone() is None
    request=body_for(plan)
    other = draft(service,master(source,dims))
    duplicate = ok(preview(service,other))
    assert duplicate["bound_hash"] != plan["bound_hash"]
    assert publish(service,other,request).json()["error_code"] == "PREVIEW_MISMATCH"
    with Ledger(service.root).connection(write=True) as sql:
        altered = json.loads(sql.execute("SELECT preview_json FROM research_candidates WHERE id=?",(other,)).fetchone()[0])
        altered["script"] = altered["script"].replace("10000","20000")
        sql.execute("UPDATE research_candidates SET preview_json=? WHERE id=?", (json.dumps(altered),other))
    tampered = publish(service,other,body_for(duplicate))
    assert tampered.status_code == 409 and tampered.json()["error_code"] == "PREVIEW_MISMATCH"
    with Ledger(service.root).connection() as sql:
        assert not sql.execute("SELECT 1 FROM datasets WHERE data_layer='D2'").fetchone()
    assert publish(service,identifier,{**request,"expected_hash":"0"*64}).json()["error_code"]=="PREVIEW_MISMATCH"
    staged=service.root/"data"/"staging"/(identifier+".bin")
    original=staged.read_bytes()
    staged.write_bytes(b"corrupt draft")
    assert publish(service,identifier,request).json()["error_code"]=="PREVIEW_MISMATCH"
    staged.write_bytes(original)
    v1=ok(publish(service,identifier,request,key="same"))
    assert ok(publish(service,identifier,request,key="same"))==v1
    conflict=publish(service,identifier,{**request,"reason":"Different confirmation"},key="same")
    assert conflict.status_code==409 and conflict.json()["error_code"]=="IDEMPOTENCY_CONFLICT"
    v2,next_plan=build(service,master(change_gdp(service,source),dims,base=v1))
    assert v2["version"]==2 and len(next_plan["diff"]["cells"])==3
    crash_root=tmp_path/"crash"
    with start(crash_root,tmp_path/"race.log") as running:
        running.init()
        planned=draft(running,master(authority(running),dimension(running)))
        locked=ok(preview(running,planned))
    crash="""
from pathlib import Path
import os,sys,uvicorn
from argoism.api import create_app
def interrupted(event):
    os._exit(85)
uvicorn.run(create_app(Path(sys.argv[1]),before_publish_commit=interrupted),host="127.0.0.1",port=0,
            proxy_headers=False,access_log=False)
"""
    frozen=body_for(locked)
    with start(crash_root,tmp_path/"interrupted.log",command=[sys.executable,"-c",crash,str(crash_root)]) as running:
        with pytest.raises(requests.ConnectionError):
            publish(running,planned,frozen,key="interrupted")
        assert running.process.wait(timeout=12)==85
    with start(crash_root,tmp_path/"restarted.log") as restarted:
        with Ledger(crash_root).connection() as sql:
            assert sql.execute("SELECT count(*) FROM datasets WHERE data_layer='D2'").fetchone()[0]==0
        recovered=ok(publish(restarted,planned,frozen,key="interrupted"))
        assert ok(publish(restarted,planned,frozen,key="interrupted"))==recovered
        assert recovered["version"]==1
        with Ledger(crash_root).connection() as sql:
            audit_count=sql.execute("SELECT count(*) FROM audit_events WHERE event_type='research_published'").fetchone()[0]
            assert audit_count==1
    evidence(tmp_path,"script-pr.json",{"original":plan,"second":next_plan,"versions":[v1,v2],
             "script_tamper":tampered.json(),"exit":85,"recovered":recovered,"recovered_audit_count":audit_count})
    pair = paired_fixture(service)
    first, initial = build(service,pair())
    change = draft(service,pair("alternative",first))
    revised = ok(preview(service,change,key="role-preview"))
    assert ok(preview(service,change,key="role-preview")) == revised
    assert revised["report"]["joins"][0]["right_only_keys"] == [["C03"]]
    assert revised["diff"] == {"added":[],"removed":[],"cells":[
        {"key":{"city_id":"C01","year":2022},"field":"peer_flag","before":0,"after":1}]}
    assert publish(service,change,body_for(revised)).json()["error_code"] == "MATCH_LOSS_REVIEW"
    approval = body_for(revised,loss=True)
    second = ok(publish(service,change,approval,key="role-publish"))
    assert ok(publish(service,change,approval,key="role-publish")) == second
    rebuilt = []
    for version,plan in [(first,initial),(second,revised)]:
        result = call(service,f"/research/snapshots/{version['snapshot_id']}/reconstruct",{})
        assert result["lock"] == plan["lock"] and result["content_hash"] == version["content_hash"]
        rebuilt.append(result)
    evidence(tmp_path,"paired-replay.json",{"versions":[first,second],"review":revised,"reconstructed":rebuilt})


def test_semantic_rebase(service,tmp_path):
    service.init()
    f1,dims=authority(service),dimension(service)
    v1,_=build(service,master(f1,dims))
    pair=[draft(service,master(f1,dims,base=v1)) for _ in range(2)]
    payloads=[body_for(ok(preview(service,item))) for item in pair]
    changed_definition = master(f1,dims,base=v1)
    changed_definition["recipe"]["steps"][1]["factor"] = "20000"
    altered = draft(service,changed_definition)
    ok(preview(service,altered))
    stale = publish(service,altered,payloads[0])
    assert stale.status_code == 409 and stale.json()["error_code"] == "PREVIEW_MISMATCH"
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers=list(pool.map(lambda entry:publish(service,*entry),zip(pair,payloads)))
    assert sorted(reply.status_code for reply in answers)==[200,409]
    assert next(reply for reply in answers if not reply.ok).json()["error_code"]=="NEEDS_REBASE"
    current=next(reply for reply in answers if reply.ok).json()
    pending=draft(service,master(f1,dims,base=current))
    frozen=body_for(ok(preview(service,pending)))
    newer=change_gdp(service,f1)
    assert publish(service,pending,frozen).json()["error_code"]=="NEEDS_REBASE"
    assert ok(service.request("GET",f"/changes/{pending}"))["conflicts"][0]["current"]==newer["snapshot_id"]
    latest,_=build(service,master(newer,dims,base=current))
    assert latest["version"]==3
    from test_release import confirm,confirm_payload,draft as legacy_draft,preview as legacy_preview
    semantic=draft(service,master(newer,dims,base=latest))
    exact=body_for(ok(preview(service,semantic)))
    revision=legacy_draft(service,newer,"metadata_only",columns_meta={"gdp":{"unit":"亿元","definition":"Revised accounting scope"}})
    got=ok(confirm(service,revision,confirm_payload(newer,legacy_preview(service,revision))))
    assert snapshot(service,newer["snapshot_id"])["files"]==snapshot(service,got["snapshot_id"])["files"]
    rejected=publish(service,semantic,exact)
    assert rejected.status_code==409 and rejected.json()["error_code"]=="NEEDS_REBASE"
    evidence(tmp_path,"rebase.json",{"race":[reply.json() for reply in answers],"latest":latest,"old_approval":stale.json(),
                                     "semantic_rejection":rejected.json(),"source_after":got})


def test_variable_impact(service,tmp_path):
    from research_analysis_cases import test_impact, paired_impact
    owner = test_impact(service,tmp_path,authority,dimension,master,build,change_gdp,evidence)
    paired_impact(service,tmp_path,owner,paired_fixture(service),build,evidence)
    revision_impact(service,tmp_path,owner)


def revision_impact(service,tmp_path,owner):
    from research_analysis_cases import column_sum
    source,cities = authority(service),dimension(service)
    first,initial = build(service,master(source,cities))
    assert initial["research_impact"] == dict(before=None,fields=[],paths=[],views=[],runs=[])
    unit = column_sum(service,owner,first,"gdp_pc")
    population = column_sum(service,owner,first,"population")
    mention = column_sum(service,owner,first,"population",mentions=["gdp_pc"])
    unknown = column_sum(service,owner,first,"gdp_pc",unknown=True)
    assert unit["result"]["sum"] == 2900000
    records = {}

    def check(label,base,request,statuses):
        def state():
            with Ledger(service.root).connection() as sql:
                return [sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?",
                                    (base["dataset_id"],)).fetchone()[0],
                        *[sql.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                          for name in ("dataset_snapshots","runs","acceptance_receipts")]]
        before = state()
        identifier = draft(service,request)
        plan = ok(preview(service,identifier))
        forecast = plan["research_impact"]
        reopened = ok(service.request("GET",f"/changes/{identifier}"))
        assert reopened["research_impact"] == forecast and reopened["bound_hash"] == plan["bound_hash"]
        assert state() == before and forecast["before"] == base["snapshot_id"]
        assert {r["run_id"]:r["impact"] for r in forecast["runs"]} == statuses
        assert forecast["views"] and all(v["view_ref"] and v["fields"] for v in forecast["views"])
        result = ok(publish(service,identifier,body_for(plan)))
        comparison = ok(service.request("GET",f"/research/snapshots/{base['snapshot_id']}/impact",
                                        params={"after":result["snapshot_id"]}))
        assert comparison == {**forecast,"after":result["snapshot_id"]}
        assert state()[2:] == before[2:]
        records[label] = dict(candidate=identifier,preview=forecast,reopened=reopened["research_impact"],
                              diff=plan["diff"],comparison=comparison,before=before)
        return result,plan

    def converted(base,unit_name):
        request = master(source,cities,base=base)
        request["recipe"]["steps"][1].update(unit=unit_name,factor="1")
        return request

    second,plan = check("units",first,converted(first,"万元/人"),{
        unit["run_id"]:"affected",population["run_id"]:"unaffected",
        mention["run_id"]:"mention_only",unknown["run_id"]:"unknown"})
    assert len(plan["diff"]["cells"]) == 29
    assert all(c["field"]=="gdp_pc" and Decimal(c["before"])==100000 and Decimal(c["after"])==10
               for c in plan["diff"]["cells"])
    assert next(r for r in plan["research_impact"]["runs"] if r["run_id"]==unit["run_id"])["inputs"][0]["values"] == ["gdp_pc"]
    converted_sum = column_sum(service,owner,second,"gdp_pc")
    assert converted_sum["result"]["sum"] == 290
    third,meta = check("definition",second,converted(second,"万元/人（常住人口）"),
                       {converted_sum["run_id"]:"affected"})
    assert meta["diff"] == {"added":[],"removed":[],"cells":[]}
    field, = meta["research_impact"]["fields"]
    assert field["field"] == "gdp_pc" and field["definition_changed"] and not field["values_changed"]
    pop = column_sum(service,owner,third,"population")
    filtered = converted(third,"万元/人（常住人口）")
    filtered["recipe"]["steps"].append({"op":"filter","field":"gdp","comparison":"not_null"})
    _,sample = check("filter",third,filtered,{pop["run_id"]:"affected"})
    assert sample["diff"]["removed"] == [{"city_id":"C02","year":2022}]
    assert any(f["field"]=="population" and f["sample_changed"] for f in sample["research_impact"]["fields"])
    for old in (unit,population,mention,unknown,converted_sum,pop):
        actual = ok(service.request("GET",f"/runs/{old['run_id']}/results"))
        assert actual["receipt_hash"] == old["receipt_hash"] and actual["result"] == old["result"]
    records["receipts"] = {r["run_id"]:r["receipt_hash"] for r in (unit,population,mention,unknown,converted_sum,pop)}
    evidence(tmp_path,"revision-impact.json",records)


def test_research_formal(service,tmp_path):
    from research_analysis_cases import test_formal
    test_formal(service,tmp_path,authority,dimension,master,build,change_gdp,evidence)


def test_research_workbench(service,tmp_path):
    from research_release_cases import exercise_workbench
    exercise_workbench(service,tmp_path,authority,dimension,master,evidence,build)


def test_research_recovery(tmp_path):
    from research_release_cases import exercise_recovery
    exercise_recovery(tmp_path,construct_baseline,dimension,master,build,change_gdp,snapshot,evidence)
