"""R6.3. No real source, model, external network or heavy estimates."""
import base64
import json
import time
import uuid
import secrets
from fastapi.testclient import TestClient

from argoism import intent63 as f, r6, r61
from argoism.api import create_app
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from tests import test_r5_r1_fixes as fixture


def invoke(client,auth,op,fail=False,**args):
    result=client.post("/api/v1/r6",headers=auth,json=dict(schema=r6.VERSION,op="flow."+op,**args))
    if fail:
        assert result.status_code in (401,403,409,422),op
        return
    assert result.is_success,(op,result.status_code,result.json().get("message"))
    return result.json()


def register(client,headers,raw,name,**q):
    return invoke(client,headers,"register",name=name,classification="synthetic_A0",
        content=base64.b64encode(raw).decode(),**q)


def test_fixed_queue_and_legacy(tmp_path):
    with fixture._make_env(tmp_path) as (ledger,client,t,oid,project):
        h=fixture._hdr(t)
        invoke(client,h,"pause_all",epoch=0)
        src=register(client,h,fixture._make_panel_csv(),"practice.csv",units=fixture.STANDARD_UNITS)
        args=dict(source=src["id"],project=project)
        item=invoke(client,h,"fixed",**args)
        assert item["phase"]=="active"
        rid=item["pilot_run_id"]
        assert invoke(client,h,"fixed",**args)["pilot_run_id"]==rid
        # An old unpaired intent is never promoted just because the service boots.
        token=secrets.token_hex()
        for message in [dict(op="connect",alias="Prev"),dict(op="goal",key="old",goal="Legacy",version=0)]:
            result=client.post("/api/v1/r6",headers={"X-R6":token},json=dict(message,schema=r6.VERSION))
            assert result.is_success
        old=result.json()["id"]
        print("fixed R5 -> R3 -> R2",rid,item["r3_task_id"],item["r2_run_id"])
    with TestClient(create_app(ledger.root)) as client:
        assert invoke(client,h,"catalog")["control"]["paused"]
        invoke(client,{"X-R6":token},"catalog",True)
        obj=client.get("/api/v1/r5/pilots/"+rid,headers=h).json()["run"]
        assert not any(obj["budget_used"].values()) and obj["phase"]=="active"
        with ledger.connection() as sql:
            s=Records(sql,actor_for(sql,oid))
            legacy=s.latest(r6.K,old)["body"]
            assert legacy["phase"]=="unpaired" and not legacy["attempts"]
            from argoism import r3_contracts as r3,research_flow
            assert s.latest(r3.TASK_KIND,item["r3_task_id"])["body"]["paused"]
            assert s.latest(research_flow.STATE,item["r2_run_id"])["body"]["phase"]=="held"
        print("restart, old client denied, fixed queued under global pause, estimator budget 0")


def test_safe_point_and_client_scope(tmp_path):
    with fixture._make_env(tmp_path) as (ledger,c,t,oid,project):
        h=fixture._hdr(t)
        raw=b"code,year,x,y\n1,2019,2,3\n2,2019,1,3\n"
        data=register(c,h,raw,"test.csv")
        token=secrets.token_hex()
        agent={"X-R6":token}
        actor=c.post("/api/v1/r6",headers=agent,json=dict(schema=r6.VERSION,op="connect",alias="Local")).json()["actor"]
        invoke(c,agent,"catalog",True)
        invoke(c,h,"bind_client",agent=actor,assets=[data["id"]])
        args=dict(goal="自定义诊断",source=data["id"],key="wait")
        task=invoke(c,agent,"submit",**args)
        assert "等待研究客户端" in task["stage"]
        assert invoke(c,agent,"submit",**args)["id"]==task["id"]
        invoke(c,agent,"submit",True,**dict(args,source="other",key="new"))
        a=f.node("check","检查","import time\ntime.sleep(2)\nimport json,csv;print(json.dumps(dict(rows=len(list(csv.DictReader(open('../input.csv')))))))")
        b=f.node("follow","校验","import json,csv;print(json.dumps(dict(rows=len(list(csv.DictReader(open('../input.csv')))))))",["check"])
        tid=task["id"]
        q=dict(id=tid,nodes=[a,b],version=task["version"],reason="独立程序",epoch=0)
        invoke(c,agent,"update",**q)
        def observe(want):
            for _ in range(110):
                obj=invoke(c,h,"task",id=tid)
                if want(obj):return obj
                time.sleep(.12)
            raise AssertionError(obj["stage"])
        running=observe(lambda d:d["running"])
        invoke(c,agent,"pause_all",epoch=0)
        assert invoke(c,h,"task",id=tid)["stage"]=="暂停中"
        closed=observe(lambda d:d["stage"]=="已暂停")
        assert closed["spent"]==1 and closed["state"]["check"]["receipt"]
        assert closed["state"]["follow"]["status"]=="planned"
        invoke(c,agent,"resume_all",True,epoch=1)
        invoke(c,h,"resume_all",epoch=1)
        done=observe(lambda d:d["finished"])
        assert done["spent"]==2 and done["state"]["check"]["receipt"]==closed["state"]["check"]["receipt"]
        invoke(c,agent,"update",True,**dict(q,version=done["version"]))
        b["source"]="print('{\"sample\":2}')"
        x=invoke(c,agent,"update",**dict(q,version=done["version"],epoch=2))
        updated=observe(lambda d:d["finished"] and d["revision"]==2)
        assert updated["spent"]==3 and updated["state"]["check"]["status"]=="reused"
        assert updated["state"]["follow"]["receipt"]!=done["state"]["follow"]["receipt"]
        invoke(c,h,"save_draft",id=tid,text="Private synthetic draft",node="follow")
        with ledger.connection() as sql:
            s=Records(sql,actor_for(sql,oid))
            assert "Private synthetic draft" not in json.dumps(s.heads(f.DRAFT))
        invoke(c,h,"unlink",agent=actor)
        invoke(c,agent,"task",True,id=tid)
        invoke(c,h,"read_draft",True,id=tid)
        assert "state" not in invoke(c,h,"task",id=tid)
        invoke(c,h,"bind_client",agent=actor,assets=[data["id"]])
        invoke(c,agent,"task",True,id=tid)
        print("PASS waiting, running -> draining -> paused, explicit resume, dependent reuse, stale epoch and revocation")


def test_reference_handover_and_expiry(tmp_path):
    with fixture._make_env(tmp_path) as (ledger,c,t,oid,project):
        h=fixture._hdr(t)
        raw=b"code,year,x,y\n1,2019,2,3\n2,2019,1,3\n"
        data=register(c,h,raw,"local.csv")
        ref={k:data[k] for k in ("snapshot_id","dataset_id")}
        scope="Synthetic reference"
        sid=f.access.create_session(ledger,"Bearer "+t,"ref",f.Session(purpose=scope,bindings=[ref]))["session_id"]
        gid=f.access.create_grant(ledger,"Bearer "+t,"ref",f.Grant(session_id=sid,principal_id=oid,
            snapshot_id=data["snapshot_id"],capability="compute",purpose=scope,destination="local",
            selector=dict(columns=["code","year","y"],purpose=scope,destination="local"),expires_at=f.now(300)))["grant_id"]
        assert any(x["grant"]==gid for x in invoke(c,h,"catalog")["references"])
        src=invoke(c,h,"reference",grant=gid)
        assert "x" not in src["fields"] and src==invoke(c,h,"reference",grant=gid)
        wait=invoke(c,h,"submit",source=src["id"],key="research",goal="定制分析")
        args=dict(id=wait["id"],version=wait["version"])
        agent={"X-R6":secrets.token_hex()}
        actor=c.post("/api/v1/r6",headers=agent,json=dict(schema=r6.VERSION,op="connect",alias="Local")).json()["actor"]
        invoke(c,h,"bind_client",agent=actor,assets=[data["id"]])
        invoke(c,h,"assign_client",True,agent=actor,**args)
        invoke(c,agent,"reference",True,grant=gid)
        invoke(c,h,"bind_client",agent=actor,assets=[src["id"]])
        assert "flow.fixed" not in invoke(c,agent,"catalog")["tools"]
        invoke(c,h,"assign_client",agent=actor,**args)
        invoke(c,h,"assign_client",True,agent=actor,**args)
        assert invoke(c,agent,"task",id=wait["id"])["spent"]==0
        with ledger.connection(write=True) as sql:
            sql.execute("UPDATE data_grants SET valid_from=?, expires_at=? WHERE id=?",(f.now(-301),f.now(-1),gid))
    with TestClient(create_app(ledger.root)) as restarted:
        invoke(restarted,agent,"task",True,id=wait["id"])
        invoke(restarted,h,"reference",True,grant=gid)
        r=restarted.post("/api/v1/r6",headers=h,json=dict(schema=r6.VERSION,op="status",id=wait["id"])).json()
        assert r["blocked"] and r["work"]["spent"]==0 and not r["attempts"] and "fields" not in r
        print("PASS reference projection, planning handoff, no stale assignment, expiry at restart, redacted")


def test_material_pause_boundary(tmp_path, request):
    from argoism import material62 as paper
    with fixture._make_env(tmp_path) as (ledger,c,t,oid,project):
        h=fixture._hdr(t)
        data=register(c,h,b"code,year,digital,tfp\n1,2019,1,2\n1,2020,2,4\n1,2021,3,8\n","years.csv")
        code="""import csv,json,time
time.sleep(2)
values=[int(r['tfp']) for r in csv.DictReader(open('../input.csv'))]
print(json.dumps({'table':{'title':'Mean','sample':str(len(values)),'unit':'Index','note':'Observed range',
'rows':[dict(label='Mean',estimate=sum(values)/len(values),low=min(values),high=max(values))]}}))"""
        tid=invoke(c,h,"submit",source=data["id"],key="mean",goal="练习均值",nodes=[f.node("mean","均值",code)])["id"]
        def observe(key):
            for _ in range(100):
                state=invoke(c,h,"task",id=tid)
                if state[key]:return state
                time.sleep(.18)
            raise AssertionError(state["stage"])
        observe("running")
        invoke(c,h,"pause_all",epoch=0)
        finished=observe("finished")
        assert not finished["materials"] and finished["stage"]=="已暂停"
        try:
            paper.produce(ledger,dict(type="study",id=tid,op="auto"),oid=oid)
        except f.Problem as e:
            assert e.code=="PAUSED"
        else:
            raise AssertionError("自动排版越过暂停")
        # The generic HTTP fixture has no desktop lifecycle. Start its real publication loop.
        request.addfinalizer(paper.start(ledger))
        time.sleep(2.3)
        assert not invoke(c,h,"task",id=tid)["materials"]
        invoke(c,h,"resume_all",epoch=1)
        result=observe("materials")
        assert result["spent"]==1 and result["state"]==finished["state"]
        assert invoke(c,h,"materials",id=tid)["edition"]==1
        print("PASS last node drained, no render under pause, resumed same version, one receipt and one paper")
