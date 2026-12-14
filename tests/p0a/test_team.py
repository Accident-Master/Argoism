"""Real PostgreSQL cases. Requires a dedicated test URL and fresh schema per case."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import json
import os

import pytest

from argoism.core import Ledger, now
from argoism.postgres import configure
from conftest import start
from support import call, dataset, ok


def session(client, data, purpose="team"):
    return call(client,"/sessions",dict(purpose=purpose,bindings=[
        {k:data[k] for k in ("dataset_id","snapshot_id")}]))


def share(data, purpose="team", capability="download"):
    return dict(snapshot_id=data["snapshot_id"],capability=capability,selector=dict(
        columns=["city_id","year","gdp","population"],purpose=purpose,destination="local"))


def assign(c, s, shares, role, name):
    who = call(c,"/team",dict(action="invite",name=name,role=role))
    task = call(c,"/team",dict(action="assign",session=s["session_id"],member=who["member"],title=name,
                               expires_at=now(3600),shares=shares))
    def activate(kind):
        return call(c,"/team",dict(action=kind,task=task["task"]),token=who["token"])
    return who,activate("human"),activate("agent") if role!="reviewer" else None


@pytest.fixture
def team(tmp_path):
    assert os.environ["ARGOISM_DATABASE_URL"]
    root=tmp_path/"team"
    configure(root)
    with start(root,tmp_path/"pg.log") as c:
        c.init()
        yield c


def test_team_cas(team):
    c=team
    d=dataset(c)
    s=session(c,d)
    shares=[share(d)]
    first,a,ag=assign(c,s,shares,"researcher","甲")
    second,b,bg=assign(c,s,shares,"researcher","乙")
    review,_,_=assign(c,s,shares,"reviewer","丙")
    assistant,h,_=assign(c,s,shares,"assistant","丁")
    candidates=[]
    for i,who in enumerate((ag,b)):
        token=who["token"]
        change=dict(dataset_id=d["dataset_id"],base_snapshot_id=d["snapshot_id"],kind="patch",reason="更正",
                    patch_or_file_token=[dict(key=dict(city_id="C02",year=2021),column="gdp",value=231+i)])
        assert c.request("POST","/changes",json=change,token=h["token"]).status_code==403
        ident=call(c,"/changes",change,token=token)["candidate_id"]
        route=f"/changes/{ident}"
        bound=call(c,route+"/preview",{},token=token)["bound_hash"]
        body=dict(expected_base=d["snapshot_id"],expected_hash=bound,reason="审核")
        assert c.request("POST",route+"/confirm",json=body,token=token).status_code==403
        assert c.request("POST",route+"/confirm",json=body).status_code==409
        submit=dict(action="submit",kind="change",target=ident,note="核对")
        record=call(c,"/team",submit,token=token,key="submit")
        assert call(c,"/team",submit,token=token,key="submit")==record
        assert c.request("POST","/team",json={**submit,"note":"out"},token=token,key="submit").status_code==409
        decision=dict(action="review",**record,decision="approved",reason="核对通过")
        assert c.request("POST","/team",json=decision,token=token).status_code==404
        assert ok(c.request("GET","/team",token=review["token"]))["work"][-1]["preview"]["cells"]
        call(c,"/team",decision,token=review["token"])
        assert c.request("POST","/team",json=decision).status_code==409
        candidates.append((route+"/confirm",body))
    barrier=Barrier(2)
    def publish(i):
        barrier.wait()
        route,body=candidates[i]
        return c.request("POST",route,json=body,key=f"publish{i}")
    with ThreadPoolExecutor(2) as pool:
        responses=list(pool.map(publish,[0,1]))
    codes=[r.status_code for r in responses]
    assert sorted(codes)==[200,409],codes
    assert responses[codes.index(409)].json()["error_code"]=="NEEDS_REBASE"
    win=codes.index(200)
    assert call(c,*candidates[win],key=f"publish{win}")==responses[win].json()
    call(c,"/team",dict(action="revoke",target=first["member"]))
    for item in (first,a,ag):
        assert c.request("GET","/team",token=item["token"]).status_code==401
    assert c.request("GET","/team",token=bg["token"]).status_code==200
    with Ledger(c.root).connection() as db:
        assert db.execute("SELECT count(*) FROM dataset_snapshots").fetchone()[0]==2
        assert db.execute("SELECT count(*) FROM change_revisions WHERE state='needs_rebase'").fetchone()[0]==1
        print("B6 CAS",codes,"principals",db.execute("SELECT count(*) FROM principals").fetchone()[0],
              "postgres",db.execute("SHOW server_version").fetchone()[0])


def test_select_restore(tmp_path,service):
    from argoism.transfer import transfer
    from argoism.backups import restore_instance
    from argoism.core import Problem
    from test_research_data import authority, dimension, master, build
    from research_analysis_cases import python_run
    from argoism.delivery import deliver
    owner=service.init()["owner_id"]
    hidden=dataset(service,name="never-share")
    main,dim=authority(service),dimension(service)
    table,_=build(service,master(main,dim))
    result=python_run(service,owner,table)
    assert result["result"]["sum"]==9530
    with Ledger(service.root).connection() as db:
        row=db.execute("SELECT * FROM runs WHERE id=?",(result["run_id"],)).fetchone()
        session_id=row["session_id"]
        old=db.execute("SELECT manifest_hash FROM dataset_snapshots WHERE id=?",(table["snapshot_id"],)).fetchone()[0]
    dest=tmp_path/"new"
    selection=dict(datasets=[main["dataset_id"],table["dataset_id"]],sessions=[session_id])
    with pytest.raises(Problem):
        transfer(service.root,dest,selection)
    with Ledger(service.root).connection() as db:
        original=db.execute("SELECT id FROM datasets WHERE data_layer='D0'").fetchone()[0]
    selection["datasets"].extend([dim["dataset_id"],original])
    plan=transfer(service.root,dest,selection)
    with pytest.raises(Problem):
        transfer(service.root,dest,selection,"stale")
    receipt=transfer(service.root,dest,selection,plan["selection_hash"])
    assert receipt["imported"] and receipt["active_imported_grants"]==0
    ledger=Ledger(dest)
    with pytest.raises(RuntimeError),ledger.connection(write=True) as db:
        deliver(db,lambda _: (_ for _ in ()).throw(RuntimeError("interrupt")))
    with ledger.connection(write=True) as db:
        assert deliver(db)==1 and deliver(db)==0
        assert db.execute("SELECT count(*) FROM node_inbox").fetchone()[0]==1
        assert not db.execute("SELECT 1 FROM datasets WHERE id=?",(hidden["dataset_id"],)).fetchone()
        assert not db.execute("SELECT 1 FROM data_grants WHERE revoked_at IS NULL").fetchone()
        assert db.execute("SELECT manifest_hash FROM dataset_snapshots WHERE id=?",(table["snapshot_id"],)).fetchone()[0]==old
        assert db.execute("SELECT count(*) FROM lineage_edges").fetchone()[0]>0
    with start(dest,tmp_path/"team.log") as c:
        assert c.request("GET","/identity",token=service.token).status_code==401
        sid=table["snapshot_id"]
        call(c,"/research/snapshots/"+sid+"/reconstruct",{})
        checkpoint=row["checkpoint_id"]
        new=call(c,f"/checkpoints/{checkpoint}/restore",{})
        assert ok(c.request("GET",f"/checkpoints/{checkpoint}/compare/"+new["checkpoint_id"]))["files"]=={}
        archive=call(c,"/backups",{})
    restored=tmp_path/"restored"
    verification=restore_instance(dest/archive["backup_path"],restored)
    dest.rename(tmp_path/"offline")
    with start(restored,tmp_path/"restore.log") as c:
        actual=ok(c.request("GET","/runs/"+row["id"]+"/results"))
        assert actual["result"]==result["result"] and actual["receipt_hash"]==result["receipt_hash"]
        call(c,"/research/snapshots/"+sid+"/reconstruct",{})
    print("B6 transfer",receipt["counts"],"restored",verification,"formal",result["result"])



def test_team_research(team):
    from test_research_data import authority, recipe, PANEL, draft, preview, body_for, publish
    from a2_cases import put_script, freeze, run_payload, completed
    from a2_support import PURPOSE,prepare_body
    from test_stata import confirm_run
    c=team
    d=authority(c)
    s=session(c,d,PURPOSE)
    access=share(d,PURPOSE,"compute")
    first,human,agent=assign(c,s,[access],"researcher","甲")
    token=agent["token"]
    gid=agent["grants"][0]["grant_id"]
    view=prepare_body(s,d,gid,access["selector"])
    put_script(c,s)
    cp=freeze(c,s,token=token)
    payload=run_payload(c,s,cp,view,"formal",token=token)
    run=call(c,"/runs",payload,token=token)
    assert confirm_run(c,run,token=token).status_code==403
    ok(confirm_run(c,run))
    result=completed(c,run,token=token)
    assert result["result"]=={"count":29,"sum":9530}
    record=call(c,"/team",dict(action="submit",kind="run",target=run["run_id"],note="统计"),token=token)
    call(c,"/team",dict(action="review",**record,decision="approved",reason="checked"))
    script=recipe({"main":(d,PANEL)},"main",[dict(op="lag_year",field="gdp",output="lag_gdp",
                  entity=["city_id"],year="year")],PANEL)
    script["session_id"]=s["session_id"]
    script["sources"]["main"].update(grant_id=gid,selector=access["selector"])
    cid=draft(c,script,token=token)
    frozen=ok(preview(c,cid,token=token))
    record=call(c,"/team",dict(action="submit",kind="script",target=cid,note="年度滞后"),token=token)
    call(c,"/team",dict(action="review",**record,decision="approved",reason="checked"))
    body=body_for(frozen)
    assert publish(c,cid,body,token=token).status_code==403
    published=ok(publish(c,cid,body))
    rebuilt=call(c,"/research/snapshots/"+published["snapshot_id"]+"/reconstruct",{})
    print("B6 Python",result["result"],"master",rebuilt["content_hash"])


def test_team_stata(team):
    from test_stata import load_panel,PANEL_COLUMNS
    from a2_support import PURPOSE,prepare_body,selector
    from a2_cases import completed
    c=team
    _,d=load_panel(c)
    s=session(c,d,PURPOSE)
    access=share(d,PURPOSE,"compute")
    access["selector"]=selector(columns=PANEL_COLUMNS)
    _,_,ag=assign(c,s,[access],"researcher","Stata")
    token=ag["token"]
    body=prepare_body(s,d,ag["grants"][0]["grant_id"],access["selector"])
    body.update(outcome="resident_population",predictor="post2020",cluster="area_id")
    preview=call(c,"/stata/preview",body,token=token)
    run=call(c,"/stata/runs",dict(**body,expected_preview_hash=preview["preview_hash"]),token=token)
    result=completed(c,run,token=token)["result"]
    assert result["observations"]>0 and result["clusters"]>1
    print("B6 Stata",result["observations"],result["clusters"])


def test_team_coding(team):
    import base64
    from test_mixed import SAMPLES, VOTES, vote, assert_f3
    c=team
    d=dataset(c)
    s=session(c,d)
    a,h1,agent=assign(c,s,[],"assistant","甲")
    b,h2,_=assign(c,s,[],"assistant","乙")

    def send(kind,token=True,**kw):
        return call(c,"/mixed/records",dict(kind=kind,**kw),token=token)["id"]

    units=[]
    for city in ("C01","C02"):
        case=send("case",title=city,respondent=city,year=2022,policy="J1",access_tier="A0",rights="虚构",synthetic=True)
        raw=base64.b64encode((SAMPLES/f"{city}.wav").read_bytes()).decode()
        audio=send("material",case=case,stage="wav",content=raw,note="wav")
        text=(SAMPLES/f"{city}.txt").read_text(encoding="utf8")
        doc=send("material",case=case,stage="draft",source=audio,content=text,note="draft")
        for pos,line in enumerate(text.splitlines()):
            index=text.index(line)
            units.append(send("anchor",document=doc,start=index,end=index+len(line),quote=line,
                              start_ms=pos*2000,end_ms=pos*2000+1900))
    book=send("book",title="执行",codes={"实施":"报告执行行动"})
    base=dict(book=book,code="实施",anchors=units,session=s["session_id"])
    assert c.request("POST","/mixed/records",json=dict(kind="round",**base,
                coders=[h1["principal_id"],agent["principal_id"]])).status_code==422
    listed=ok(c.request("GET","/mixed/records"))["team_coders"]
    assert {v["principal_id"] for v in listed}=={h1["principal_id"],h2["principal_id"]}
    from a2_support import delegation
    legacy=delegation(c,s["session_id"],["catalog"])
    assert c.request("POST","/mixed/records",json=dict(kind="round",**base,
           coders=[h1["principal_id"],legacy["principal_id"]])).status_code==403
    rid=send("round",**base,coders=[h1["principal_id"],h2["principal_id"]])
    assert c.request("GET","/mixed/tasks/"+rid,token=agent["token"]).status_code==404
    for i,person in enumerate((h1,h2)):
        assert "votes" not in ok(c.request("GET","/mixed/tasks/"+rid,token=person["token"]))
        send("ballot",person["token"],round=rid,votes={u:vote(x) for u,x in zip(units,VOTES[i],strict=True)})
    comparison=next(x for x in ok(c.request("GET","/mixed/records"))["records"] if x["id"]==rid)["comparison"]
    assert_f3(comparison["metrics"])
    print("B6 two-member coding",comparison["metrics"]["counts"])



def test_team_interfaces(team,tmp_path):
    import asyncio
    import subprocess
    import sys
    import mcp
    c=team
    d=dataset(c)
    s=session(c,d)
    _,_,agent=assign(c,s,[share(d)],"researcher","MCP")
    async def tools():
        client=mcp.StdioServerParameters(command=sys.executable,
          args=["-m","argoism.mcp_server","--team","--url",c.base],
          env={"ARGOISM_DELEGATE_TOKEN":agent["token"]})
        async with mcp.Client(client,read_timeout_seconds=40) as conn:
            names=[t.name for t in (await conn.list_tools()).tools]
            assert len(names)==len(set(names))==32 and not any("approve" in n or "confirm" in n for n in names)
            for name in ("task_get","identity_get","grants_list","operations_recent","runs_list","datapr_list",
                         "environment_get","submissions_list","workspace_checkpoints"):
                assert not (await conn.call_tool(name,{})).is_error
            from support import fixture
            from uuid import uuid4
            async def check(name, **kw):
                response=await conn.call_tool(name,kw)
                assert not response.is_error,name
                return response.structured_content or json.loads(response.content[0].text)
            columns=await check("dataset_describe",snapshot_id=d["snapshot_id"])
            history=await check("variable_history",variable_id=columns["columns"][0]["variable_id"])
            assert len(history["revisions"])==1
            assert len((await check("grant_versions",dataset_id=d["dataset_id"]))["versions"])==1
            cp=await check("workspace_checkpoint",workspace_id="",idempotency_key="upload",
                           files={"analysis.py":fixture("analyze.py").decode("utf8")})
            cid=cp["checkpoint_id"]
            assert not (await check("checkpoint_compare",first=cid,second=cid))["code_changed"]
            await check("handoff_submit",checkpoint_id=cid,note="冻结源码",idempotency_key="handoff")
            await check("scope_request",requested_range="增加 C01",justification="核对年份",idempotency_key="request")
            prepared=await check("dataset_prepare_input",session_id=s["session_id"],
                    grant_id=agent["grants"][0]["grant_id"],snapshot_id=d["snapshot_id"],
                    selector=share(d)["selector"],idempotency_key="fetch")
            assert (await check("input_download",view_ref=prepared["view_ref"]))["content"]==prepared["csv"]
            missing=str(uuid4())
            for name,args in (("run_logs",{"run_id":missing}),("run_cancel",{"run_id":missing,"idempotency_key":"cancel"}),
                    ("receipt_submit",{"run_id":missing,"note":"none","idempotency_key":"absent-run"}),
                    ("change_submit",{"candidate_id":missing,"note":"none","idempotency_key":"absent-draft"}),
                    ("construction_submit",{"candidate_id":missing,"note":"none","idempotency_key":"absent-script"})):
                assert (await conn.call_tool(name,args)).is_error,name
            return names
    names=asyncio.run(tools())
    out=tmp_path/"b6-evidence"
    out.mkdir()
    (out/"mcp.json").write_text(json.dumps(names))
    cli=subprocess.check_output([sys.executable,"-m","argoism","--port",c.base.split(":")[-1].split("/")[0],"team"],
                    env={**os.environ,"ARGOISM_TEAM_TOKEN":agent["token"]},timeout=30)
    assert json.loads(cli)["role"]=="agent"
    proc=subprocess.run(["node","frontend/team-e2e.mjs"],capture_output=True,text=True,timeout=120,
                env={**os.environ,"TEAM_URL":c.base.removesuffix("/api/v1")+"/ui/",
                     "TEAM_OWNER":c.token,"TEAM_OUT":str(out)})
    assert proc.returncode==0,proc.stderr[-1200:]
    print("B6 CLI, MCP",len(names),"Chrome",json.loads((out/"chrome.json").read_text()))


def test_pg_integrity(team):
    import psycopg
    from argoism.portable import TABLES
    from argoism.core import uid
    db=Ledger(team.root)
    with db.connection() as sql:
        assert set(TABLES)|{"alembic_version"}=={r[0] for r in sql.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname=current_schema()")}
        assert sql.execute("SELECT count(*) FROM audit_events").fetchone()[0]==1
    with pytest.raises(psycopg.errors.RaiseException),db.connection(write=True) as sql:
        sql.execute("UPDATE audit_events SET outcome='bad'")
    with pytest.raises(psycopg.errors.ForeignKeyViolation),db.connection(write=True) as sql:
        sql.execute("INSERT INTO dataset_heads VALUES (?,?,?,?)",(uid(),uid(),now(),now()))
    with pytest.raises(psycopg.errors.CheckViolation),db.connection(write=True) as sql:
        sql.execute("INSERT INTO principals VALUES (?,?,?,?,?,?,?,?)",
                    (uid(),uid(),"delegate","bad","inactive",None,None,now()))
    print("B6 PG FK, CHECK, audit immutable and exact table set",len(TABLES))



def test_pg_recovery(tmp_path):
    import requests
    import sys
    from test_release import patch, preview, confirm
    root=tmp_path/"recover"
    configure(root)
    with start(root,tmp_path/"new.log") as c:
        c.init()
        d=dataset(c)
        candidate=patch(c,d)
        item=preview(c,candidate)
        body=dict(expected_base=d["snapshot_id"],expected_hash=item["bound_hash"],reason="commit retry")
    code="""import os,sys,uvicorn
from argoism.api import create_app
uvicorn.run(create_app(sys.argv[1],before_publish_commit=lambda _:os._exit(85)),
            host="127.0.0.1",port=0,proxy_headers=False,access_log=False)
"""
    with start(root,tmp_path/"interrupted.log",command=[sys.executable,"-c",code,str(root)]) as c:
        with pytest.raises(requests.ConnectionError):
            confirm(c,candidate,body,key="retry")
        assert c.process.wait(timeout=10)==85
    with start(root,tmp_path/"restored.log") as c:
        with Ledger(root).connection() as db:
            assert db.execute("SELECT count(*) FROM dataset_snapshots").fetchone()[0]==1
            assert db.execute("SELECT state FROM operation_journal WHERE idempotency_key='retry'").fetchone()[0]=="pending"
        approved=ok(confirm(c,candidate,body,key="retry"))
        assert approved["version"]==2 and ok(confirm(c,candidate,body,key="retry"))==approved
        with Ledger(root).connection() as db:
            assert db.execute("SELECT count(*) FROM review_decisions").fetchone()[0]==1
            assert db.execute("SELECT count(*) FROM dataset_snapshots").fetchone()[0]==2
    print("B6 PostgreSQL killed before commit, retry once, version 2 and one decision")


def test_b5_transfer_git(tmp_path):
    """Real approved B5 export, interrupted Git/SQL checkpoint and explicit content transfer."""
    import sqlite3
    import subprocess
    import tarfile
    from argoism.transfer import transfer
    from argoism.core import Problem
    from a2_cases import put_script,freeze
    from test_release import patch,preview,confirm,confirm_payload
    original=tmp_path/"b5"
    original.mkdir()
    archive=tmp_path/"baseline.tar"
    base="36213a9abac17fb31e57c5dbbcd344a43a57b365"
    subprocess.run(["git","archive","--output="+str(archive),base],check=True)
    with tarfile.open(archive) as bundle:
        bundle.extractall(original,filter="data")
    source=tmp_path/"private"
    with start(source,tmp_path/"b5.log",cwd=original) as old:
        old.init()
        d=dataset(old)
        change=patch(old,d)
        release=ok(confirm(old,change,confirm_payload(d,preview(old,change))))
        s=session(old,{**d,**release})
        cases=[]
        for policy in ("J1","J3","private"):
            cases.append(call(old,"/mixed/records",dict(kind="case",title=policy,respondent="demo",
                   year=2022,policy=policy,access_tier="A0",rights="A0 only",synthetic=True))["id"])
        with Ledger(source).connection() as sql:
            assert sql.execute("SELECT version_num FROM alembic_version").fetchone()[0]=="0005_mixed"
            hashes=sql.execute("SELECT manifest_hash,dictionary_hash FROM dataset_snapshots ORDER BY version").fetchall()
    with start(source,tmp_path/"server.log") as current:
        instance=Ledger(source)
        with instance.connection(write=True) as sql:
            assert sql.execute("SELECT version_num FROM alembic_version").fetchone()[0]=="0006_team"
            assert sql.execute("SELECT manifest_hash,dictionary_hash FROM dataset_snapshots ORDER BY version").fetchall()==hashes
            sql.execute("""CREATE TRIGGER fail_checkpoint BEFORE INSERT ON workspace_checkpoints
                             BEGIN SELECT RAISE(ABORT, 'interrupted checkpoint'); END""")
        script=put_script(current,s)
        path="/workspaces/checkpoints"
        payload=dict(workspace_id=s["workspace_id"])
        assert current.request("POST",path,key="git-after",json=payload).status_code==500
        head=subprocess.check_output(["git","-C",script.parent,"rev-parse","HEAD"],text=True).strip()
        with instance.connection(write=True) as sql:
            assert sql.execute("SELECT count(*) FROM workspace_checkpoints").fetchone()[0]==0
            sql.execute("DROP TRIGGER fail_checkpoint")
        cp=call(current,path,payload,key="git-after")
        assert cp==call(current,path,payload,key="git-after") and cp["commit_id"]==head
        assert subprocess.check_output(["git","-C",script.parent,"rev-list","--count","HEAD"],text=True).strip()=="1"
    target=tmp_path/"transferred"
    for blocked in cases[1:]:
        with pytest.raises(Problem):
            transfer(source,target,dict(records=[blocked]))
    selected=dict(records=cases[:1],datasets=[d["dataset_id"]],sessions=[s["session_id"]])
    plan=transfer(source,target,selected)
    transfer(source,target,selected,plan["selection_hash"])
    with Ledger(target).connection() as db:
        assert [tuple(r) for r in db.execute("SELECT manifest_hash,dictionary_hash FROM dataset_snapshots ORDER BY version")]==[tuple(h) for h in hashes]
        assert db.execute("SELECT count(*) FROM review_decisions").fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM mixed_records").fetchone()[0]==1
        assert db.execute("SELECT commit_id FROM workspace_checkpoints").fetchone()[0]==head
    print("B6 B5 upgrade",base,"two immutable versions, one selected J1 and Git retry",head)


def test_team_boundaries(team):
    from support import fixture
    from a2_support import prepare_body, PURPOSE
    from a2_cases import run_payload,completed
    c=team
    d=dataset(c)
    other=dataset(c,name="other")
    s=session(c,d,PURPOSE)
    reduced=share(d,PURPOSE,"compute")
    reduced["selector"]["key_filters"]=[dict(field="city_id",operator="eq",value="C01")]
    person,human,agent=assign(c,s,[reduced],"researcher","研究员")
    _,second,other_agent=assign(c,s,[share(d,PURPOSE)],"researcher","研究员二")
    token=agent["token"]
    assert c.request("GET","/snapshots/"+other["snapshot_id"],token=token).status_code==404
    assert c.request("POST","/team",token=token,json=dict(action="agent",task=agent["task"])).status_code==404
    body=prepare_body(s,d,agent["grants"][0]["grant_id"],reduced["selector"])
    view=call(c,"/inputs/prepare",body,token=token)
    assert c.request("GET",f"/inputs/{view['view_ref']}/download",token=token).status_code==403
    invalid=dict(reduced["selector"],key_filters=[dict(field="city_id",operator="eq",value="C02")])
    assert c.request("POST","/inputs/prepare",token=token,json=dict(body,selector=invalid)).status_code==403
    payload={"files":{"analysis.py":fixture("analyze.py").decode("utf8")}}
    assert c.request("POST","/team/checkpoints",json={"files":{"data.csv":"a,b"}},token=token).status_code==422
    cp=call(c,"/team/checkpoints",payload,token=token,key="bundle")
    assert cp==call(c,"/team/checkpoints",payload,token=token,key="bundle")
    status="/workspaces/"+cp["workspace_id"]+"/status"
    assert c.request("GET",status,token=human["token"]).status_code==200
    assert c.request("GET",status,token=other_agent["token"]).status_code==404
    request=run_payload(c,s,cp,body,token=token)
    done=completed(c,call(c,"/runs",request,token=token),token=token)
    assert done["result"]["count"]==view["row_count"]
    submitted=call(c,"/team",dict(action="submit",kind="handoff",target=cp["checkpoint_id"],note="交接"),token=token)
    call(c,"/team",dict(action="review",**submitted,decision="approved",reason="已核对"))
    assert len(ok(c.request("GET","/sessions"))["sessions"])==1
    call(c,"/team",dict(action="role",target=person["member"],role="assistant"))
    assert c.request("GET","/identity",token=token).status_code==401
    assert c.request("GET","/identity",token=human["token"]).status_code==401
    grant=call(c,"/team",dict(action="assign",member=person["member"],session=s["session_id"],
                    title="清洗助理",expires_at=now(3600),shares=[share(d,PURPOSE)],assistant_pr=True))
    assistant=call(c,"/team",dict(action="human",task=grant["task"]),token=person["token"])
    change=call(c,"/changes",dict(dataset_id=d["dataset_id"],base_snapshot_id=d["snapshot_id"],kind="patch",
                   reason="复核",patch_or_file_token=[dict(key=dict(city_id="C02",year=2021),column="gdp",value=220)]),
                   token=assistant["token"])
    change_id=change["candidate_id"]
    call(c,f"/changes/{change_id}/preview",{},token=assistant["token"])
    sent=call(c,"/team",dict(action="submit",kind="change",target=change_id,note="清洗助理"),token=assistant["token"])
    assert sent["bound_hash"]
    print("B6 sealed team upload, shared only inside task, restricted rows",view["row_count"])


def test_pg_outage(tmp_path):
    """Stop only the disposable cluster created here. Keep the same HTTP process."""
    from pathlib import Path
    import secrets
    import socket
    import subprocess
    from time import monotonic,sleep
    import shutil
    candidate=os.environ.get("ARGOISM_TEST_PG_BIN")
    if not candidate and shutil.which("pg_ctl"):
        candidate=str(Path(shutil.which("pg_ctl")).parent)
    assert candidate,"Set ARGOISM_TEST_PG_BIN to a portable PostgreSQL bin directory"
    binaries=Path(candidate).resolve()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    cluster=tmp_path/"fresh-pgdata"
    assert not cluster.exists()
    password=secrets.token_hex(32)
    key=tmp_path/"new-local-key"
    key.write_text(password,"ascii")
    with (tmp_path/"init.log").open("wb") as log:
        subprocess.run([binaries/"initdb.exe","-D",cluster,"-U","temporary","--locale=C","-E","UTF8",
                        "--auth=scram-sha-256","--pwfile="+str(key)],stdout=log,stderr=log,check=True,timeout=60)
    environment={"ARGOISM_DATABASE_URL":f"postgresql://temporary:{password}@127.0.0.1:{port}/postgres"}
    def control(cmd):
        args=["-o",f"-h 127.0.0.1 -p {port}","-l",tmp_path/"cluster.log"] if cmd=="start" else ["-m","fast"]
        subprocess.run([binaries/"pg_ctl.exe",cmd,"-D",cluster,"-w",*args],check=True,timeout=75,
                       stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    root=tmp_path/"node"
    configure(root)
    running=False
    try:
        control("start")
        running=True
        with start(root,tmp_path/"server.log",environment=environment) as c:
            c.init()
            pid=c.process.pid
            control("stop")
            running=False
            sleep(1)
            unavailable=c.request("GET","/health",token=False)
            assert unavailable.status_code==503 and unavailable.json()["retryable"]
            control("start")
            running=True
            deadline=monotonic()+35
            while c.request("GET","/health",token=False).status_code!=200:
                assert monotonic()<deadline
                sleep(.25)
            call(c,"/team",{"action":"invite","name":"恢复核查","role":"assistant"})
            while ok(c.request("GET","/team"))["sync_pending"]:
                assert monotonic()<deadline
                sleep(.25)
            assert c.process.pid==pid and c.process.poll() is None
            print("B6 PG real stop/start, 503 -> 200; same HTTP PID; queue drained")
    finally:
        if running:
            control("stop")
