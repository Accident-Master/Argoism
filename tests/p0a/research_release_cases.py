"""Exercising the real browser, CLI, delegated stdio and offline restoration."""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

from a10_cases import cli
from a2_cases import completed, freeze, put_script, run_payload, stdio
from a2_support import PURPOSE, delegation, grant, prepare_body, selector, session
from argoism.auth import identity
from argoism.core import Ledger
from argoism.datasets import for_actor
from conftest import start
from research_analysis_cases import python_run
from support import call, ok


def legacy_run(service, item, owner):
    active = session(service, item)
    scope = selector("C01")
    gid = grant(service, active, item, owner, scope)
    put_script(service, active)
    locked = freeze(service, active)
    body = run_payload(service, active, locked, prepare_body(active, item, gid, scope))
    return completed(service, call(service, "/runs", body))


def exercise_workbench(service, tmp_path, authority, dimension, master, evidence, build):
    owner = service.init()["owner_id"]
    from test_formats import import_format
    fixture = Path(__file__).resolve().parents[2] / "examples/research/f2-waves.jsonl"
    survey,_ = import_format(service,fixture.name,fixture.read_bytes(),{"key_fields":["sample_id","wave"]})
    original, cities = authority(service), dimension(service)
    active = call(service, "/sessions", {"purpose": PURPOSE, "bindings":[
        {name:item[name] for name in ("dataset_id","snapshot_id")} for item in (original,cities)]})
    issued=delegation(service,active["session_id"],["data","catalog","change"])
    token=issued["delegate_token"]
    source_scopes={"main":selector(columns=["city_id","year","gdp","population"]),
                   "cities":selector(columns=["city_id","group_flag"])}
    proposed=master(original,cities)
    proposed["session_id"]=active["session_id"]
    proposed["sources"]["main"].update(selector=source_scopes["main"],
        grant_id=grant(service,active,original,issued["principal_id"],source_scopes["main"]))
    denied=service.request("POST","/changes",json=proposed,token=token)
    assert denied.status_code in (403,404)
    proposed["sources"]["cities"].update(selector=source_scopes["cities"],
        grant_id=grant(service,active,cities,issued["principal_id"],source_scopes["cities"]))
    limited=deepcopy(proposed)
    selection=limited["sources"]["main"]["selector"]
    selection["key_filters"]=[{"field":"year","operator":"eq","value":2022}]
    late=grant(service,active,original,issued["principal_id"],selection)
    limited["sources"]["main"]["grant_id"]=late
    blocked=call(service,"/changes",limited,token=token)
    response=service.request("POST",f"/changes/{blocked['candidate_id']}/preview",json={},token=token)
    assert response.status_code==403 and response.json()["error_code"]=="CONSTRUCTION_SCOPE"
    tools,[drafted]=asyncio.run(stdio(service,token,[
        ("datapr_create",{"change":proposed,"idempotency_key":"restricted-create"},True)]))
    assert "datapr_confirm" not in tools
    identifier=drafted["candidate_id"]
    _,[reviewed]=asyncio.run(stdio(service,token,[
        ("datapr_preview",{"change_revision_id":identifier,"idempotency_key":"restricted-preview"},True)]))
    assert set(reviewed).isdisjoint({"script","diff","report","lock","request"}) and reviewed["row_count"]==30
    assert "research_impact" not in reviewed
    confirmation={"expected_base":None,"expected_hash":reviewed["bound_hash"],"reason":"Owner review"}
    denied_confirm=service.request("POST",f"/changes/{identifier}/confirm",json=confirmation,token=token)
    assert denied_confirm.status_code==403
    call(service,f"/grants/{proposed['sources']['main']['grant_id']}/revoke",{})
    denied_replay=service.request("POST",f"/changes/{identifier}/preview",json={},token=token,key="restricted-preview")
    assert denied_replay.status_code==403
    assert service.request("GET",f"/changes/{identifier}",token=token).status_code==403
    evidence(tmp_path,"restricted-mcp.json",{"tools":sorted(tools),"create":drafted,"preview":reviewed,
        "one_source_denied":{"status":denied.status_code,"response":denied.json()},
        "late_year_denied":{"status":response.status_code,"response":response.json()},
        "delegate_confirm":{"status":denied_confirm.status_code,"response":denied_confirm.json()},
        "revoked_preview":{"status":denied_replay.status_code,"response":denied_replay.json()}})

    evidence_path=tmp_path/"b4-evidence"
    from research_analysis_cases import column_sum
    prior,plan = build(service,master(original,cities))
    unit_run = column_sum(service,owner,prior,"gdp_pc")
    command=["node","frontend/research-e2e.mjs"]
    result=subprocess.run(command,check=False,capture_output=True,encoding="utf-8",timeout=170,env={
        **os.environ,"ARGOISM_URL":service.base,"ARGOISM_OWNER_TOKEN":service.token,
        "ARGOISM_REVISION":json.dumps({"candidate":plan["candidate_id"],"run":unit_run["run_id"]}),
        "ARGOISM_RESEARCH_SURVEY":survey["snapshot_id"],
        "ARGOISM_RESEARCH_EVIDENCE":str(evidence_path),"ARGOISM_RESEARCH_MAIN":json.dumps(original),
        "ARGOISM_RESEARCH_DIMENSION":cities["snapshot_id"]})
    (evidence_path/"browser.log").write_text((result.stdout+result.stderr).replace(service.token,"[REDACTED]"),encoding="utf-8")
    assert result.returncode==0,(result.stdout+result.stderr).replace(service.token,"[REDACTED]")
    browser=json.loads((evidence_path/"workbench.json").read_text(encoding="utf-8"))
    change = ok(service.request("GET","/changes/"+browser["unitCandidate"]))
    after = ok(service.request("GET",f"/research/snapshots/{prior['snapshot_id']}/impact",
                               params={"after":browser["unitVersion"]}))
    assert change["research_impact"]["runs"][0]["run_id"] == unit_run["run_id"]
    assert after == {**change["research_impact"],"after":browser["unitVersion"]}
    evidence(tmp_path,"workbench-unit-impact.json",{"preview":change["research_impact"],"comparison":after})
    from_cli=cli(service,"run","results",browser["formal"])
    from_rest=ok(service.request("GET",f"/runs/{browser['formal']}/results"))
    assert from_cli==from_rest and from_rest["result"]["observations"]==30
    assert browser["cohort_means"] == [17.5,27.5,7,9]
    sid=browser["v2"]
    via_cli=cli(service,"research","lineage",sid,"lag_gdp")
    assert via_cli==ok(service.request("GET",f"/research/snapshots/{sid}/fields/lag_gdp/lineage"))
    assert any(item["published_snapshot_id"]==sid for item in cli(service,"research","candidates")["candidates"])
    evidence(tmp_path,"workbench-cli-rest.json",{"run_id":browser["formal"],"match":from_rest,"lineage":via_cli,
                                                "browser_command":command,"browser_exit_code":result.returncode})


def exercise_recovery(tmp_path, baseline_fixture, dimension, master, build, change_gdp, snapshot, evidence):
    root, history, old_rows, old_result=baseline_fixture(tmp_path,run_old=True)
    owner_status=None
    for attempt in range(2):
        with start(root,tmp_path/f"upgrade-{attempt}.log") as service:
            owner_status=ok(service.request("GET","/identity"))
            assert [snapshot(service,item["snapshot_id"]) for item in history]==history
            with Ledger(root).connection() as sql:
                assert [tuple(row) for row in sql.execute(
                    "SELECT id,manifest_json,manifest_hash,dictionary_hash FROM dataset_snapshots ORDER BY id")]==old_rows
                assert sql.execute("PRAGMA foreign_key_check").fetchall()==[]
                assert sql.execute("SELECT count(*) FROM snapshot_columns").fetchone()[0]==sum(len(x["columns"]) for x in history)
                migration=sql.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                assert migration=="0006_team"
            assert completed(service,old_result)==old_result
    with start(root,tmp_path/"server.log") as service:
        city_table=dimension(service)
        f1=history[0]
        new_v1,p1=build(service,master(f1,city_table))
        first=python_run(service,owner_status["principal_id"],new_v1)
        newer=change_gdp(service,f1)
        new_v2,p2=build(service,master(newer,city_table,base=new_v1))
        second=python_run(service,owner_status["principal_id"],new_v2)
        previous=[snapshot(service,item["snapshot_id"]) for item in (new_v1,new_v2)]
        archive=call(service,"/backups",{})
    target=tmp_path/"restored"
    target.mkdir()
    cmd=[sys.executable,"-m","argoism","restore","--backup",str(root/archive["backup_path"]),"--destination",str(target)]
    outcome=subprocess.run(cmd,check=True,capture_output=True,text=True,encoding="utf-8",timeout=60)
    isolated=root.rename(tmp_path/"original-offline")
    locked=[]
    with start(target,tmp_path/"restored.log") as recovered:
        assert [snapshot(recovered,item["snapshot_id"]) for item in history]==history
        retained=completed(recovered,old_result)
        assert retained["receipt_hash"]==old_result["receipt_hash"] and retained["result"]==old_result["result"]
        repeat_legacy=legacy_run(recovered,f1,owner_status["principal_id"])
        assert repeat_legacy["run_id"]!=old_result["run_id"] and repeat_legacy["result"]==old_result["result"]
        assert completed(recovered,first)["receipt_hash"]==first["receipt_hash"]
        assert completed(recovered,second)==second
        for item, plan, old in zip((new_v1,new_v2),(p1,p2),previous,strict=True):
            identifier=item["snapshot_id"]
            assert snapshot(recovered,identifier)==old
            rebuilt=cli(recovered,"research","reconstruct",identifier)
            assert rebuilt["lock"]==plan["lock"] and rebuilt["content_hash"]==item["content_hash"]
            paths=ok(recovered.request("GET",f"/research/snapshots/{identifier}/fields/lag_gdp/lineage"))
            assert any(row["source_field"]=="gdp" for row in paths["upstream"])
            locked.append({"rebuild":rebuilt,"lineage":paths})
        rerun=python_run(recovered,owner_status["principal_id"],new_v2)
        assert rerun["result"]==second["result"] and rerun["run_id"]!=second["run_id"]
        historical=python_run(recovered,owner_status["principal_id"],new_v1,mode="exploration")
        assert historical["upstream_changed"] and historical["result"]==first["result"]
        sid=new_v1["snapshot_id"]
        with Ledger(target).connection() as sql:
            assert sql.execute("PRAGMA foreign_key_check").fetchall()==[]
            actor=identity(sql,"Bearer "+recovered.token)
            dvc=for_actor(Ledger(target),sql,actor)
        source_file=previous[0]["files"][0]["sha256"]
        missing=dvc.remote_blob(source_file)
        assert missing.is_file()
        missing.chmod(stat.S_IREAD | stat.S_IWRITE)
        missing.unlink()
        failure=recovered.request("POST",f"/research/snapshots/{sid}/reconstruct",json={})
        assert failure.status_code==409 and failure.json()["error_code"]=="STORAGE_INTEGRITY"
    evidence(tmp_path,"restored-research.json",{"migration":migration,"source_offline":isolated.name,
        "old_manifests":[{"snapshot":r[0],"manifest_hash":r[2],"dictionary_hash":r[3]} for r in old_rows],
        "old_run":old_result,"repeat_legacy":repeat_legacy,
        "restore":{"argv":cmd,"exit":outcome.returncode,"result":json.loads(outcome.stdout)},
        "two_generations":locked,"first":first,"second":second,"rerun":rerun,"historical_recalculation":historical,
        "missing_object":{"sha256":source_file,"response":failure.json(),"status":failure.status_code}})
