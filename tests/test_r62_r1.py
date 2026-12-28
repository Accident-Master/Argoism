import secrets,uuid, json,pytest
from tests import test_r5_r1_fixes as f
from tests.test_r5_contracts_and_policy import _stage_import_grant
from tests.test_r6_guards import NODE
from argoism import r61
from argoism.core import digest
def test_revision(tmp_path,monkeypatch):
    monkeypatch.setattr(r61,"start",lambda ledger:None)
    with f._make_env(tmp_path) as (ledger,c,t,oid,p):
        g=_stage_import_grant(c,oid,t,f._make_panel_csv())
        a={"X-R6":secrets.token_hex()}
        h=f._hdr(t)
        task=None
        def call(w,op,denied=False,**q):
            defaults=dict(id=task,version=call.version) if task else {}
            obj={"key":str(uuid.uuid4()),"schema":"research.v1","op":op,**defaults,**q}
            r=c.post("/api/v1/r6",headers=w,json=obj)
            if denied:
                assert r.status_code in (403,409,422),op
                return
            assert r.is_success,(op,r.status_code,r.json().get("message"))
            d=r.json()
            if "version" in d: call.version=d["version"]
            return d
        client=call(a,"connect",alias="Check")
        call(h,"trust",agent=client["actor"],confirm=True)
        options=dict(scope="stats",grant=g["grant_id"],materials=True)
        for mode in ["early","one","two","nochange","reverted","again","cancel","rejected","title"]:
            task=None
            task=call(a,"goal",version=0,goal="trial")["id"]
            nodes=[NODE.copy(),dict(NODE,id="other")]
            def plan(op):
                return call(a,op,nodes=nodes,reason="test",target="stat",assumptions="A0")
            plan("draft")
            pv=call(h,"preview_draft",**options)
            call(h,"approve_draft",digest=pv["digest"],confirm=True,**options)
            msg=call(h,"revise",node="verify",note="change verify",expected_revision=1)["instructions"][-1]["id"]
            for state in ["read","working"]:call(a,"ack",instruction=msg,state=state)
            if mode=="early":
                call(a,"ack",denied=True,instruction=msg,state="completed",note="processed")
                obj=call(h,"status")
                assert obj["holds"]["verify"]["instruction"]==msg and obj["instructions"][-1]["state"]=="working"
                call(h,"instruct",expected_revision=1,note="ordinary")
                note=call(h,"status")["instructions"][-1]["id"]
                for state in ["read","working","completed"]:
                    call(a,"ack",instruction=note,state=state,note="ack")
                assert call(h,"status")["instructions"][0]["state"]=="working"
                print(mode,"premature completion refused; ordinary note accepted")
                continue
            if mode=="rejected":
                call(a,"ack",instruction=msg,state="rejected",note="insufficient evidence")
            steps=dict(one=[0],two=[0,1],nochange=[1],reverted=[0,0],again=[0,0],title=[0])
            for j,n in enumerate(steps.get(mode,[])):
                if mode=="reverted" and j:nodes[n]["source"]=NODE["source"]
                elif mode=="title":nodes[n]["title"]="new title"
                else:nodes[n]["source"]+='\n# adjusted'
                plan("plan")
                call(a,"request")
                obj=call(h,"status")
                obj=call(h,"approve",digest=digest(obj["pending"]),auto=True,confirm=True)
                if mode in ("one","two","again") and n==0:
                    assert obj["instructions"][-1]["approved_revision"]==obj["revision"]
                    assert obj["instructions"][-1]["state"]=="working"
                    assert obj["changes"][-1]["instructions"]==[msg]
            rev=call(h,"status")["revision"]
            if mode=="cancel":
                obj=call(h,"cancel",node="verify")
                assert obj["state"]["verify"]["status"]=="cancelled"
            else:
                key=str(uuid.uuid4())
                before=call.version
                obj=call(h,"resume_branch",node="verify",expected_revision=rev,key=key)
                repeated=call(h,"resume_branch",node="verify",expected_revision=rev,key=key,version=before)
                assert repeated["version"]==obj["version"]
            call(h,"resume_branch",denied=True,node="verify",expected_revision=rev)
            call(a,"ack",denied=True,instruction=msg,state="completed",note="late")
            i=obj["instructions"][-1]
            resolved={"one":2,"two":2,"again":3}.get(mode)
            expected="completed" if resolved else "rejected" if mode=="rejected" else "superseded"
            assert i["study"]==task and i["id"]==msg and i["node"]=="verify" and i["sender"]=="Owner"
            assert i["state"]==expected and i.get("resolved_revision")==resolved and obj["spent"]==0
            assert not obj["holds"] and not obj["attempts"]
            if mode=="reverted":assert [v["adopted"] for v in i["revisions"]]==[True,False]
            print(mode,expected,"adopted",resolved,"latest",rev,"spent",obj["spent"])
