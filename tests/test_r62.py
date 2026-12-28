import secrets,uuid, json
from urllib.parse import quote
from fastapi.testclient import TestClient
from argoism import account62, r6_client
from argoism.api import create_app
from tests import test_r5_r1_fixes as fixture


def test_device(tmp_path,monkeypatch):
    app=create_app(tmp_path/"inst")
    cfg=dict(state_dir=tmp_path,port=5008)
    nonce=account62.configure(app,cfg,"test")
    with TestClient(app,base_url="http://127.0.0.1:5008") as c:
        url="/api/v1/"
        old=(tmp_path/"inst/owner.token").read_text().strip()
        assert c.post(url+"spaces/init",headers={"Idempotency-Key":str(uuid.uuid4())},json={"space_name":"fixture"}).is_success
        def action(op,token="",**args):
            h={"X-Argo-Account":"v1","X-Argo-Native":nonce}
            if token:h["Authorization"]="Bearer "+token
            return c.post(url+"account/"+op,json=args,headers=h)
        def ok(token):
            return c.get(url+"identity",headers=fixture._hdr(token)).is_success
        creds=dict(name="test",password="AbAbAbAb",remember=True)
        for bad in ("Abcdefg","abcdefgh","ABCDEFGH","12345678"):
            assert action("create",name="test",password=bad).status_code==422
        assert ok(old)
        assert not c.post(url+"account/create",json=creds,headers={"X-Argo-Account":"v1"}).is_success
        assert c.get(url+"account/state",headers={"Origin":"https://invalid.invalid"}).status_code==403
        with monkeypatch.context() as m:
            m.setattr(r6_client,"protect",lambda *args: (_ for _ in ()).throw(OSError()))
            assert action("create",**creds).status_code==409
            assert ok(old)
        a=action("create",**creds).json()
        assert not ok(old) and ok(a["session"])
        assert not action("create",**creds).is_success
        f=account62.renew_file(app.state.native)
        previous=f.read_bytes()
        b=action("resume").json()
        assert ok(b["session"])
        f.write_bytes(previous)
        assert not action("resume").is_success
        assert not ok(a["session"])
        assert action("revoke",b["session"],device=a["device"]).is_success
        assert not ok(b["session"])
        assert action("login",name="test",password="bad").status_code==401
        assert action("login",**creds).status_code==429
        with app.state.ledger.connection(write=True) as db:
            db.execute("UPDATE local_owner_v1 SET retry=0")
        assert action("recover",name="test",recovery=a["recovery"],newPassword="lowercase").status_code==422
        r=action("recover",name="test",recovery=a["recovery"],newPassword="NoDigits",remember=True).json()
        assert ok(r["session"]) and r["recovery"]!=a["recovery"]
        assert action("change",r["session"],password="NoDigits",newPassword="ALLUPPER").status_code==422
        changed=action("change",r["session"],password="NoDigits",newPassword="NewValue",remember=True).json()
        assert ok(changed["session"]) and not ok(r["session"])
        assert action("login",name="test",password="NewValue").is_success
        # Simulate a pre-upgrade, single-case credential on this disposable account.
        legacy="previouslowercasesecret"
        with app.state.ledger.connection(write=True) as db:
            db.execute("UPDATE local_owner_v1 SET phc=?",(account62.hasher().hash(legacy),))
        assert action("login",name="test",password=legacy).is_success
        assert account62.renew_file(app.state.native).exists()
        with app.state.ledger.connection(write=True) as db:account62.clear_restored(db)
        assert not ok(changed["session"]) and not action("resume").is_success


def test_admission(tmp_path):
    import io,csv
    rows=list(csv.reader(io.StringIO(fixture._make_panel_csv().decode())))
    def generate(rows,extra):
        f=io.StringIO()
        w=csv.writer(f,lineterminator="\n")
        for j,row in enumerate(rows):
            w.writerow([row[0].zfill(6) if j else row[0]]+row[1:]+(["虚构"+str(i) for i in range(35)] if not j else ["0"]*34+[extra]))
        return f.getvalue().encode()
    raw=generate(rows,"0")
    with fixture._make_env(tmp_path) as (ledger,c,t,oid,p):
        def post(body,d):
            return c.post("/api/v1/r5/preflight",files={"file":("panel.csv",body,"text/csv")},
                headers={**fixture._hdr(t),"X-Argo-Source":quote(json.dumps(d))})
        assert not post(raw,{}).is_success
        sv=dict(fixture._valid_sv(),access_tier="A0")
        assert not post(raw,dict(sv,access_tier="A1")).is_success
        bigrows=list(csv.reader(io.StringIO(fixture._make_panel_csv(3000,6).decode())))
        extra=(16600000-len(generate(bigrows,"")))//18000
        big=generate(bigrows,"1"*extra)
        assert 16300000<len(big)<16777216
        pf=post(big,sv)
        print("preflight bytes",len(big),pf.status_code,list(pf.json())[:6])
        assert pf.is_success and pf.json().get("ok",True),str(pf.json())[:250]
        adm=fixture._create_test_policy_admission(ledger,oid,fixture.sha(raw))
        base="/api/v1/r5/admissions/"+adm["id"]
        def stage():
            return c.post(base+"/stage",headers=fixture._hdr(t,str(uuid.uuid4())),files={"file":("panel.csv",raw,"text/csv")})
        assert not stage().is_success
        with fixture._patch_test_only_policy():
            st=stage()
            assert st.is_success,st.text[:160]
            data=dict(file_token=st.json()["file_token"],name="virtual51",key_spec={"key_fields":["code","year"]},
                      columns_meta={k:{"unit":v} for k,v in fixture.STANDARD_UNITS.items()},source_note="fictional test")
            r=c.post(base+"/import",headers=fixture._hdr(t,str(uuid.uuid4())),json=data)
            assert r.is_success,r.text[:160]
            obj=r.json()
            assert obj["source_columns"]==51
            session,grant=fixture._grant_13(c,t,oid,obj["dataset_id"],obj["snapshot_id"])
            assert grant and session
            assert not c.post(base+"/import",headers=fixture._hdr(t,str(uuid.uuid4())),json=data).is_success

def test_approval_and_restore(tmp_path,monkeypatch):
    import time
    from tests.test_r5_contracts_and_policy import _stage_import_grant
    from tests.test_r6_guards import NODE
    from argoism import backups,r61
    from argoism.core import Ledger
    from argoism.auth import token_digest
    monkeypatch.setattr(r61,"start",lambda ledger:None) # only exercise transaction, no new engine
    with fixture._make_env(tmp_path) as (ledger,c,t,oid,p):
        g=_stage_import_grant(c,oid,t,fixture._make_panel_csv())
        a={"X-R6":secrets.token_hex()}
        h=fixture._hdr(t)
        def post(who,op,ok=True,**q):
            obj={"key":str(uuid.uuid4()),"schema":"research.v1","op":op,**q}
            r=c.post("/api/v1/r6",headers=who,json=obj)
            assert r.is_success==ok,(op,r.status_code,r.json().get("error_code"))
            return r.json()
        client=post(a,"connect",alias="Case")
        task=post(a,"goal",version=0,goal="trial")["id"]
        post(a,"draft",id=task,version=1,nodes=[NODE],reason="start",target="stat",assumptions="A0")
        opt=dict(id=task,scope="stats",version=2,grant=g["grant_id"],materials=True)
        post(a,"approve_draft",False,**opt)
        post(h,"preview_draft",False,**opt)
        post(h,"trust",agent=client["actor"],confirm=True)
        pv=post(h,"preview_draft",**opt)
        q=dict(opt,digest=pv["digest"],confirm=True,key=str(uuid.uuid4()))
        for diff in [dict(export=True),dict(version=1),dict(limits={"calls":500}),dict(scope="extended")]:
            post(h,"approve_draft",False,**{**q,**diff})
        x=post(h,"approve_draft",**q)
        y=post(h,"approve_draft",**q)
        assert x["version"]==y["version"]==3 and x["spent"]==0 and y["revision"]==1
        post(h,"revoke",id=task,version=3)
        post(h,"renew_preview",False,id=task,seconds=60,reason="revoked")
        post(a,"wait",False,id=task,timeout=0)
        for flag in ["export","materials"]:
            assert x["delivery"][flag]==(flag=="materials")
        start=time.monotonic()
        phc=account62.hasher().hash(secrets.token_urlsafe(48))
        print("argon2id milliseconds",round(1000*(time.monotonic()-start),2))
        with ledger.connection(write=True) as db:
            account62.create_tables(db)
            db.execute("INSERT INTO local_owner_v1(owner,name,phc,recovery,location) VALUES(?,?,?,?,?)",
                       (oid,"62",phc,token_digest(str(uuid.uuid4())),account62.binding(db)))
            session=account62.issue(db,{"root":tmp_path},{},True)["session"]
        backup=backups.backup_instance(ledger,"Bearer "+session,str(uuid.uuid4()))
        dest=tmp_path.parent/(tmp_path.name+"-restore")
        backups.restore_instance(ledger.root/backup["backup_path"],dest)
        with Ledger(dest).connection() as db:
            assert not account62.session_owner(db,token_digest(session))
            assert db.execute("SELECT devices,location FROM local_owner_v1").fetchone()[0]=="{}"
