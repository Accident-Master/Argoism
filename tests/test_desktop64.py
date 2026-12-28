"""Isolated native admission checks. No existing profiles, no estimator invocation."""
import csv
import io
import json
import secrets
from fastapi.testclient import TestClient

from argoism import desktop64 as desktop,account62,panel64,api,r5_preflight
from tests.test_r5_r1_fixes import _make_panel_csv


def fixture():
    rows=list(csv.reader(io.StringIO(_make_panel_csv().decode())))
    rows.append(["9999","2020",*rows[-1][2:]])
    buf=io.StringIO(newline="")
    out=csv.writer(buf,lineterminator="\n")
    out.writerow(rows[0]+["A0_only_"+str(i) for i in range(35)])
    for row in rows[1:]:
        out.writerow([row[0].zfill(6),*row[1:],*(["synthetic"]*35)])
    raw=buf.getvalue().encode()
    pf=r5_preflight.inspect_csv_bytes(raw)
    assert pf["ok"] and pf["columns"]==51 and pf["missing_union"]==1 and pf["singleton_losses"]==[1] and pf["code_has_leading_zeros"],pf["issues"]
    return raw


def new(root,mode):
    desktop.create(root,mode,{})
    cfg,m=desktop.workspace(root,mode,{})
    cfg["state_dir"].mkdir(exist_ok=True)
    app=api.create_app(cfg["instance_dir"])
    nonce=account62.configure(app,cfg,"fresh")
    panel64.attach(app,cfg)
    return TestClient(app,base_url="http://127.0.0.1:"+str(cfg["port"])+"/api/v1/"),nonce


def login(client,nonce):
    r=client.post("account/create",headers={"X-Argo-Native":nonce,"X-Argo-Account":"v1"},
                  json={"name":"虚构实验室","password":"StudyLab"})
    assert r.status_code==200,r.status_code
    client.headers.update({"Authorization":"Bearer "+r.json()["session"],"Idempotency-Key":secrets.token_hex(16)})


def test_gates(tmp_path):
    for mode in ("controlled","practice"):
        root=tmp_path/mode
        c,nonce=new(root,mode)
        with c:
            assert c.get("panel").status_code in (401,403)
            login(c,nonce)
            board=c.get("panel").json()
            assert board["kind"]==desktop.KINDS[mode] and not board["projects"] and not board["runs"]
            assert c.get("r5/admissions").status_code==200
            assert c.post("panel/prepare/not-declared").status_code==403
            assert c.post("r5/preflight",headers={"Content-Type":"multipart/form-data; boundary=empty"}).status_code==403
            assert c.get("/observe64",headers={"X-Observer":"wrong"}).status_code in (403,404)
            if mode=="practice":
                assert c.post("r5/admissions",json={}).status_code==403
            print(mode,board["kind"],"native bound, empty, blocked before form")
        original=(root/"live_config.json").read_bytes()
        (root/"live_config.json").write_bytes(original.replace(b'"enabled": true',b'"enabled": false'))
        try:desktop.workspace(root,mode,{})
        except SystemExit:pass
        else:raise AssertionError("profile drift")


def dry_prepare(root):
    c,nonce=new(root,"practice")
    with c:
        login(c,nonce)
        def post(path,**kw):
            res=c.post(path,**kw)
            assert res.status_code==200,(path,res.text[:400])
            return res.json()
        project=post("r4/projects",json=dict(title="虚构",question=panel64.PURPOSE))
        body=dict(project=project["id"],kind="synthetic_practice",confirmed=True,display=True,materials=True,export=True,follow=True)
        stamp=post("panel/declare",json=body)["id"]
        path="panel/prepare/"+stamp
        send=lambda:post(path,files={"file":("panel.csv",fixture())})["id"]
        token=send()
        assert send()==token
        preview=c.get("panel/preview/"+token).json()
        p=preview.get("preview",preview)
        assert p.get("status")=="preview",str(p)[:500]
        print("preview, replay",p["plan"]["preflight"]["N"],"no approval")
