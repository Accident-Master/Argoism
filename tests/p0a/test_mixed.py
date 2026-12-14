"""F3 integration against isolated real servers, SQLite, DVC, Python and Chrome."""
import asyncio
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import mcp
import pytest

from a2_cases import completed
from a2_support import delegation, session
from a10_cases import cli
from argoism.core import Ledger, now
from argoism.mixed_plan import indicator
from argoism.qualitative import reliability
from conftest import start
from support import call, ok
from test_research_data import authority, build, draft, output, preview, publish, body_for
from test_stata import confirm_run

BASE = "f240c1584c39c9c23c2cb42d16a6e874821bc1c7"
SAMPLES = Path("examples/mixed").resolve()
VOTES = ["1111000000","1110100000"]


def save(tmp_path,name,value):
    directory = tmp_path/"b5-evidence"
    directory.mkdir(exist_ok=True)
    (directory/name).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding="utf8")


def vote(x):
    return {"value":"yes" if x=="1" else "no","boundary":True}


def assert_f3(result):
    assert result["counts"] == {"yes/yes":3,"yes/no":1,"no/yes":1,"no/no":5}
    assert result["comparable"]==10 and result["ratings"]==20
    assert result["agreement"]==.8 and result["chance"]==.52
    assert result["kappa"]==pytest.approx(7/12) and result["alpha"]==pytest.approx(29/48)


def test_reliability(tmp_path):
    pairs = {str(i):[vote(a),vote(b)] for i,(a,b) in enumerate(zip(*VOTES,strict=True))}
    pairs["missing"]=[{"value":"missing","boundary":True},vote("0")]
    pairs["different"]=[{**vote("1"),"boundary":False},vote("1")]
    result = reliability(pairs)
    assert_f3(result)
    assert result["excluded"]=={"missing":"missing","different":"boundary"}
    flat = reliability({"only":[vote("0"),vote("0")]})
    assert flat["kappa"] is flat["alpha"] is None and flat["reason"]
    assert reliability({})["reason"]
    assert indicator({"person":["yes","yes"],"person2":["no"]}) == dict(sample_n=2,coded_n=2,mentioned=1)
    assert indicator({"1":["no","missing"]})["mentioned"] is None
    assert indicator({})["sample_n"] is None
    save(tmp_path,"reliability.json",dict(result=result,no_variation=flat))


async def coded_task(service,token,identifier):
    params=mcp.StdioServerParameters(command=sys.executable,args=["-m","argoism.mcp_server","--mixed","--url",service.base],
                                    env={"ARGOISM_DELEGATE_TOKEN":token})
    async with mcp.Client(params,read_timeout_seconds=40) as client:
        names=[t.name for t in (await client.list_tools()).tools]
        assert "coding_assignment" in names and "datapr_confirm" not in names
        response=await client.call_tool("coding_assignment",{"round_id":identifier})
        assert not response.is_error
        return response.structured_content or json.loads(response.content[0].text)


def test_mixed_study(tmp_path):
    legacy=tmp_path/"legacy"
    legacy.mkdir()
    tar=tmp_path/"old.tar"
    subprocess.run(["git","archive","--output="+str(tar),BASE],check=True)
    with tarfile.open(tar) as bundle:
        bundle.extractall(legacy,filter="data")
    root=tmp_path/"instance"
    with start(root,tmp_path/"b4.log",cwd=legacy) as old:
        old.init()
        panel=authority(old)
        with Ledger(root).connection() as db:
            assert db.execute("SELECT version_num FROM alembic_version").fetchone()[0]=="0004_research_changes"
            original=tuple(db.execute("SELECT id,manifest_hash,dictionary_hash FROM dataset_snapshots").fetchone())
    with start(root,tmp_path/"server.log") as service:
        with Ledger(root).connection() as db:
            assert db.execute("SELECT version_num FROM alembic_version").fetchone()[0]=="0006_team"
            assert tuple(db.execute("SELECT id,manifest_hash,dictionary_hash FROM dataset_snapshots").fetchone())==original
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
        active=session(service,panel)
        sid=active["session_id"]
        purpose=ok(service.request("GET","/sessions"))["sessions"][0]["purpose"]
        coders=[delegation(service,sid,["catalog"]) for i in range(2)]
        def send(kind,token=True,status=200,**data):
            response=service.request("POST","/mixed/records",json=dict(kind=kind,**data),token=token)
            assert response.status_code==status,(kind,response.status_code,response.text[:240])
            return response.json()

        cases,units,mappings=[],[],[]
        for idx in [1,2]:
            city=f"C0{idx}"
            case=send("case",title=city,respondent=city,year=2022,policy="J1",access_tier="A0",rights="虚构",synthetic=True)["id"]
            cases.append(case)
            text=(SAMPLES/f"{city}.txt").read_text(encoding="utf8")
            source=None
            for stage in ["wav","draft","edited","redacted"]:
                data=base64.b64encode((SAMPLES/f"{city}.wav").read_bytes()).decode() if stage=="wav" else text
                source=send("material",case=case,stage=stage,source=source,content=data,note=stage)["id"]
                if stage=="edited":
                    edited=source
            for pos,line in enumerate(text.splitlines()):
                index=text.index(line)
                anchor=dict(document=source,start=index,end=index+len(line),quote=line,start_ms=pos*2000,end_ms=pos*2000+1900)
                units.append(send("anchor",**anchor)["id"])
            send("anchor",status=422,**{**anchor,"end_ms":12000})
            send("anchor",status=422,**{**anchor,"end":len(text)+1})
            entity=send("city",city_id=city,name=city,aliases=["同名"],since=2000,until=2030,event="stable")
            mappings.append(send("mapping",case=case,city=entity["id"],alias=city)["id"])
        send("mapping",status=409,case=cases[1],city=entity["id"],alias="同名",previous=mappings[1])
        split=send("city",city_id="C22",name="调整后",since=2020,until=2024,event="split",predecessors=[entity["id"]])
        send("mapping",status=409,case=cases[1],city=split["id"],alias="C22",previous=mappings[1])
        future=send("city",city_id="C20",name="新区",since=2024,until=2029,event="merge",predecessors=[entity["id"]])
        send("mapping",status=422,case=cases[1],city=future["id"],alias="C20",reason="review",previous=mappings[1])
        case_args=dict(year=2022,synthetic=True,access_tier="A0",rights="虚构",respondent="N")
        send("case",status=422,title="C03",policy="J2",**case_args)
        send("case",status=422,title="敏感",policy="J1",**{**case_args,"access_tier":"A1"})
        forbidden=send("case",title="C04",policy="J3",**case_args)
        discover=f"/mixed/discover/{sid}/{panel['snapshot_id']}"
        before=cli(service,"mixed","discover",sid,panel["snapshot_id"])
        assert [x["city_id"] for x in before["matches"]]==["C01","C02"]
        book=send("book",title="执行",codes={"实施":"报告执行行动"})
        book=send("book",title="执行",codes={"实施":"报告具体行动"},previous=book["id"])
        rnd=send("round",book=book["id"],code="实施",anchors=units,coders=[c["principal_id"] for c in coders],session=sid)
        rid=rnd["id"]
        task=asyncio.run(coded_task(service,coders[0]["delegate_token"],rid))
        assert len(task["units"])==10 and not task["submitted"]
        for i,coder in enumerate(coders):
            token=coder["delegate_token"]
            assert service.request("GET","/mixed/records",token=token).status_code==403
            votes={u:vote(x) for u,x in zip(units,VOTES[i],strict=True)}
            assert "votes" not in ok(service.request("GET","/mixed/tasks/"+rid,token=token))
            send("ballot",token,round=rid,votes=votes)
            send("ballot",token,status=409,round=rid,votes=votes)
            comparison=next(x for x in ok(service.request("GET","/mixed/records"))["records"] if x["id"]==rid)["comparison"]
            if not i:
                assert comparison=={"complete":False,"submitted":1}
        assert_f3(comparison["metrics"])
        choices={u:"yes" if i<3 else "no" for i,u in enumerate(units)}
        consensus=send("consensus",round=rid,choices=choices,reason="仅计已落实")
        scope=dict(session=sid,panel=panel["snapshot_id"],consensus=consensus["id"],mappings=mappings,since=2022,
                   until=2022,purpose=purpose,unit="case",audience="owner",grain="city_year",cardinality="1:1",sampling="两案")
        proposal=send("plan",**scope)
        assert set(proposal["body"]).isdisjoint({"rows","traces"})
        send("plan",status=422,**{**scope,"purpose":"其他"})
        observed=[]
        def approve(proposal):
            expected=dict(plan=proposal["id"],expected_hash=proposal["fingerprint"],reason="限定本机")
            send("disclose",status=403,**expected)
            send("authorize",status=409,**{**expected,"expected_hash":"wrong"})
            send("authorize",token=token,status=403,**expected)
            send("authorize",**expected)
            pending = next(i for i in ok(service.request("GET","/mixed/records"))["records"] if i["id"]==proposal["id"])
            assert set(pending["body"]).isdisjoint({"rows","traces"})
            approved = send("disclose",**expected)["body"]
            assert len(approved["rows"])==30 and len(approved["traces"])==10
            observed.append(approved["rows"])
            return approved["recipe"]
        request=approve(proposal)
        hidden=send("case",title="C05",policy="private",**case_args)
        assert ok(service.request("GET",discover))==before
        denials=[]
        for forbidden_id in [hidden["id"],forbidden["id"],"absent"]:
            denial=send("mapping",status=404,case=forbidden_id,city=entity["id"],alias="C02")
            denials.append({k:v for k,v in denial.items() if k!="request_id"})
            send("plan",status=404,**{**scope,"mappings":[forbidden_id]})
        assert denials[0]==denials[1]==denials[2]
        paired=send("plan",**scope)
        assert paired["body"]==proposal["body"]
        approve(paired)
        assert observed[0]==observed[1]
        invalid=json.loads(json.dumps(request))
        invalid["recipe"]["steps"][0]["how"]="inner"
        assert service.request("POST","/changes",json=invalid).status_code==403
        first,review=build(service,request)
        data=output(service,first)
        assert len(data)==30 and [(x["city_id"],x["year"],x["mentioned"]) for x in data if x["mentioned"] is not None]==[
            ("C01",2022,1),("C02",2022,0)]
        assert sum(r["mentioned"] is None for r in data)==28
        assert sum(x["gdp"] or 0 for x in data)==9530
        snap=first["snapshot_id"]
        trace=f"/mixed/trace/{snap}/C01/2022"
        assert service.request("GET",trace,token=token).status_code==403
        quotes=ok(service.request("GET",trace))
        assert len(quotes["quotes"])==5 and quotes["quotes"][0]["audio"]
        assert service.request("GET",f"/mixed/trace/{snap}/C05/2022").status_code==404
        def analyze(identifier):
            pending=call(service,"/mixed/summary/"+identifier,{"measure":"population","expires_at":now(3600)})
            assert pending["state"]=="awaiting_owner_confirmation"
            ok(confirm_run(service,pending))
            return completed(service,pending)
        old=analyze(snap)
        assert [old["result"][k] for k in ("rows","known","unknown","mentions")]==[30,2,28,1]
        assert [int(r["measure"]) for r in old["result"]["observations"]]==[12,22]
        amendments=send("consensus",round=rid,choices={**choices,units[5]:"yes"},previous=consensus["id"],reason="演练修订")
        assert service.request("POST","/mixed/summary/"+snap,json={"measure":"population","expires_at":now(3600)}).status_code==409
        proposal2=send("plan",**{**scope,"consensus":amendments["id"],"previous_master":snap})
        second,check=build(service,approve(proposal2))
        assert check["research_impact"]["runs"][0]["impact"]=="affected"
        assert check["diff"]["cells"]==[dict(key={"city_id":"C02","year":2022},field="mentioned",before=0,after=1)]
        revised=analyze(second["snapshot_id"])
        assert revised["result"]["mentions"]==2
        later=send("material",case=cases[1],stage="redacted",previous=source,source=edited,
                   content="插段\n"+text+text,note="重复文本")
        send("anchor",status=422,**{**anchor,"document":later["id"],"previous":units[-1]})
        start_at=("插段\n"+text+text).rindex(line)
        send("anchor",**{**anchor,"document":later["id"],"previous":units[-1],"start":start_at,
                       "end":start_at+len(line),"reason":"人工选择末次"})
        history=ok(service.request("GET",f"/mixed/trace/{snap}/C02/2022"))
        assert history["quotes"][-1]["document"]==source and "material" in history["review"]
        archive=call(service,"/backups",{})
    restored=tmp_path/"recovered"
    restored.mkdir()
    process=subprocess.run([sys.executable,"-m","argoism","restore","--backup",str(root/archive["backup_path"]),
                            "--destination",str(restored)],capture_output=True,check=True,timeout=100)
    root.rename(tmp_path/"offline")
    with start(restored,tmp_path/"restored.log") as restored_service:
        assert ok(restored_service.request("GET",trace))["quotes"]==quotes["quotes"]
        assert completed(restored_service,old)["receipt_hash"]==old["receipt_hash"]
        assert completed(restored_service,revised)["upstream_changed"]
        for version,plan in ((first,review),(second,check)):
            rebuilt=call(restored_service,f"/research/snapshots/{version['snapshot_id']}/reconstruct",{})
            assert rebuilt["lock"]==plan["lock"]
        assert ok(restored_service.request("GET","/mixed/materials/"+history["quotes"][0]["audio"]))["content"]
        call(restored_service,"/mixed/records",dict(kind="revoke",plan=proposal["id"],expected_hash=proposal["fingerprint"],reason="撤回"))
        assert restored_service.request("GET",trace).status_code==404
        assert restored_service.request("GET","/snapshots/"+snap).status_code==404
        masked = next(i for i in ok(restored_service.request("GET","/mixed/records"))["records"]
                      if i["stream"]==proposal["id"] and i["kind"]=="disclose")
        assert set(masked["body"]).isdisjoint({"rows","traces","recipe"})
    save(tmp_path,"study.json",dict(baseline=BASE,before=original,metrics=comparison["metrics"],discover=before,
         restricted=denials,hidden_pair=observed[:2],panel=data,quotes=quotes,prior=old,change=check["diff"],impact=check["research_impact"],
         revised=revised,history=history,restore=json.loads(process.stdout)))


def test_mixed_browser(service,tmp_path):
    service.init()
    authority(service)
    out = tmp_path/"b5-evidence"
    out.mkdir()
    run = subprocess.run(["node","frontend/mixed-e2e.mjs"],env={
        **os.environ,"MIXED_UI_URL":service.base.removesuffix("/api/v1")+"/ui/",
        "MIXED_UI_TOKEN":service.token,"MIXED_UI_OUT":str(out)},
        capture_output=True,encoding="utf-8",timeout=230)
    log = (run.stdout+run.stderr).replace(service.token,"[REDACTED]")
    (out/"browser.log").write_text(log,encoding="utf8")
    assert run.returncode == 0, log
    assert json.loads((out/"browser.json").read_text(encoding="utf8"))["version"]
    assert len(list(out.glob("*.png"))) == 4
