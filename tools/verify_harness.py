"""V2 targeted integration suite. Only synthetic fresh instances, per-case opt in."""
import argparse
import base64
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path[:0]=[str(Path.cwd()),str(Path("tests/p0a").resolve())]
from conftest import start
from support import dataset, call, ok
from argoism.core import digest
def code():
    return digest({p.name:sha256(p.read_bytes()).hexdigest() for p in Path("argoism").glob("harness*.py")})

def save(name,obj):
    (out/(name+".json")).write_text(json.dumps(obj,ensure_ascii=False,indent=2),"utf8")


def get(c,r="",**kw):
    return ok(c.request("GET","/harness"+("/"+r if r else ""),**kw))


def post(c,action,**fields):
    return call(c,"/harness",dict(action=action,**fields))["id"]


def submit(c,**kw):
    # Do not request the built-in policy study when testing a different template or revision.
    named=kw.get("template","policy")=="policy" and not kw.get("project")
    request={"goal":("澄江市政策组合的" if named else "")+"目标权重能否唯一识别？",**kw}
    view=call(c,"/harness/preview",request)
    d=dict(action="approve",request=request,expected=view["expected"])
    a=call(c,"/harness",d,key=view["expected"])
    assert call(c,"/harness",d,key=view["expected"])==a
    return a["id"]


def wait(c,r,condition=lambda x:x["state"]["phase"]=="complete",seconds=50):
    until=time.time()+seconds
    while time.time()<until:
        x=get(c,r)
        if condition(x):
            return x
        time.sleep(.12)
    save("incomplete-"+r,x)
    raise AssertionError([(k,n["state"],n.get("error")) for k,n in x["state"]["nodes"].items()])


def delegation(c):
    d=dataset(c)
    session=call(c,"/sessions",dict(purpose="V2 合成验收",bindings=[dict(dataset_id=d["dataset_id"],snapshot_id=d["snapshot_id"])]))
    return call(c,"/sessions/"+session["session_id"]+"/delegations",dict(requested_scope=["run"],
                      expires_at=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()))


def external(root):
    from real_codex import invoke
    with start(root,out/"external.log") as c:
        c.init()
        grant=delegation(c)
        token=grant["delegate_token"]
        r=submit(c,mode="external",principal=grant["principal_id"])
        assert "plan" not in get(c,r,token=token)
        assert c.request("GET","/harness/assets",token=token).status_code==403
        os.environ["ARGOISM_V2_MCP"]="1"
        prompt=f"Use only argoism MCP. Call research_status(run='{r}'), then research_dispatch(run='{r}',key='execute'), then research_status until phase complete (at most 3 polls). Reply only with phase and number of done nodes. Do not use shell or other tools."
        wire=invoke(c.base,token,prompt,out/"codex")
        assert any("research_dispatch" in x.get("tools",[]) for x in wire)
        assert any(x.get("tool")=="research_dispatch" for x in wire)
        assert sum(x.get("tool")=="research_status" for x in wire)>=2
        view=wait(c,r)
        save("external",view)
        call(c,f"/delegations/{grant['delegation_id']}/revoke",{})
        assert c.request("GET","/harness/"+r,token=token).status_code==401
        save("revocation",dict(delegate_denied=401,asset_denied=403))


def paid(root):
    assert os.environ.get("DEEPSEEK_API_KEY") and os.getenv("ARGOISM_DS_MODEL","deepseek-flash")=="deepseek-flash"
    with start(root,out/"paid.log") as c:
        c.init()
        r=submit(c,mode="deepseek",transmit=True,budget=50000)
        x=wait(c,r,seconds=100)
        assert any(e["verb"]=="stream" for e in x["events"])
        assert all(x["results"][k]["usage"] for k in ("dispatch","summary"))
        assert os.environ["DEEPSEEK_API_KEY"] not in json.dumps(x)
        save("paid",x)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    parser.add_argument("cases",nargs="+")
    args=parser.parse_args()
    global out
    out=args.output.resolve()
    out.mkdir(parents=True)
    for case in args.cases:
        if case!="paid":
            os.environ.pop("DEEPSEEK_API_KEY",None)
        with tempfile.TemporaryDirectory(prefix="v2-") as tmp:
            os.environ["DVC_SITE_CACHE_DIR"]=str(Path(tmp)/"cache")
            passed=False
            try:
                globals()[case](Path(tmp)/"instance")
                passed=True
                print(case,"OK",flush=True)
            finally:
                save(case+"-status",dict(passed=passed,engine=code(),git=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
                    files={p.name:sha256(p.read_bytes()).hexdigest() for p in [Path(__file__),*Path("argoism").glob("harness*.py")]}))
                time.sleep(.9)


def evidence(c,r):
    raw=c.request("GET",f"/harness/{r}/bundle").content
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for name,h in json.loads(z.read("manifest.json")).items():
            assert sha256(z.read(name)).hexdigest()==h
        assert z.read("report.md")
    (out/(r+".zip")).write_bytes(raw)


def install(c,path,**overrides):
    manifest=dict(json.loads(path.read_text("utf8")),**overrides)
    info=get(c)
    old=next((x for x in info["plugins"] if x["manifest"]["id"]==manifest["id"]),None)
    return post(c,"plugin",plugin=dict(action="install",id=manifest["id"],manifest=manifest,
                    expected=old["expected"] if old else info["empty"]))


def update(c,action,key="lab.median"):
    old=next(x for x in get(c)["plugins"] if x["manifest"]["id"]==key)
    post(c,"plugin",plugin=dict(action=action,id=key,expected=old["expected"]))


def fixture(c,path):
    shutil.copy("sdk/argoism_sdk.py",path)
    subprocess.run([sys.executable,"argoism_sdk.py"],cwd=path,check=True)
    package=path/"median.argo.json"
    install(c,package)
    return package


def retain(c,r,note):
    view=get(c,r)
    node=view["state"]["nodes"]["review"]
    return post(c,"resolve",run=r,node="review",note=note,choice="retain",
                lock=view["lock"],target=node["id"],issue=node["issue"])


def research(root):
    with start(root,out/"research.log") as c:
        c.init()
        path=fixture(c,root.parent)
        shutil.copy(path,out)
        for diff in [dict(api=4),dict(permissions=["db.write"]),dict(dependencies={"metrics":"3"})]:
            m=dict(json.loads(path.read_text("utf8")),**diff)
            old=next(x for x in get(c)["plugins"] if x["manifest"]["id"]==m["id"])
            res=c.request("POST","/harness",json=dict(action="plugin",plugin=dict(action="install",id=m["id"],manifest=m,expected=old["expected"])))
            assert res.status_code==409
        install(c,path,version="1.1.0",tool="range")
        update(c,"rollback")
        r=submit(c,mode="managed",plugin="lab.median",lean=True)
        x=wait(c,r,seconds=110)
        save("policy",x)
        evidence(c,r)
        results=x["results"]
        assert results["metrics"]["manifest"]["version"]=="1.0.0"
        assert results["dispatch"]["exit_code"]==0
        assert results["lean"]["statements"][:5]==["AF01","AF02","AF03","AF04","AF05"]
        assert all((b["low"],b["high"])==("1/7","4/7") for b in results["weights:0"]["bounds"])
        agents=[results[k]["receipt"] for k in ["weights:0","weights:1/10","finite"]]
        assert len({a["pid"] for a in agents})==3
        intervals={}
        for event in x["events"]:
            if event["verb"] in ("spawn","exit"):
                intervals.setdefault(event["node"],{})[event["verb"]]=event["at"]
        assert any(b["spawn"]<a["exit"] and a["spawn"]<b["exit"] for name,a in intervals.items()
                   for name2,b in intervals.items() if name!=name2)
        active=peak=0
        for event in x["events"]:
            active+=(event["verb"]=="claimed")-(event["verb"]=="done")
            peak=max(peak,active)
        assert 2<=peak<=x["plan"]["limits"]["parallel"] and active==0
        assert sum(e["verb"]=="approved" for e in x["events"])==1
        assert get(c,r+"?after=3")["events"]==x["events"][3:]
        update(c,"disable")
        assert get(c,r)["changed"]
        assert c.request("POST","/harness/preview",json=dict(goal="政策",plugin="lab.median")).status_code==409
        update(c,"remove")
        assert get(c,r)["results"]==results
        update(c,"remove","economics.lean")
        assert c.request("POST","/harness/preview",json=dict(goal="政策",lean=True)).status_code==409
        save("extensions",dict(agents=agents,removed=get(c)["plugins"],rejected=["api","db.write","metrics3","missing proof"],results_preserved=True))
        for name in ("demo","unknown","conflict","public"):
            r=submit(c,template=name)
            if name in ("unknown","public"):
                paused=wait(c,r,lambda v:"python" in v["results"])
                assert paused["state"]["nodes"]["review"]["state"]=="blocked"
                retain(c,r,"保留可行性未知的排除，不改变菜单")
            v=wait(c,r)
            save(name,v)
            a=v["results"]["weights:0"]
            if name=="conflict":
                assert a["status"]=="空集"
            elif name=="public":
                assert not a["constraints"]
            else:
                b=a["bounds"][0]
                assert b["low"]=="1/3" and b["high"]==("1/2" if name=="demo" else "1")
            if name=="unknown":
                assert all(v["results"][k]==a for k,a in paused["results"].items())


def upgrade(root):
    from argoism.study_input import sample
    old=Path(os.environ["ARGOISM_OLD_REPO"])
    with start(root,out/"old.log",cwd=old) as c:
        c.init()
        grant=delegation(c)
        cfg=sample()
        previous=None
        project="new"
        for title in ("旧研究","旧修订"):
            cfg.update(title=title)
            spec=call(c,"/studies/preview",cfg)
            rev=call(c,"/studies/"+project,dict(action="freeze",config=cfg,expected=spec["expected"],previous=previous))
            previous=rev["id"]
            project=rev["project"]
        path="/studies/"+project
        call(c,path,dict(action="access",revision=previous,principal=grant["principal_id"],enable=True))
        call(c,path,dict(action="approve",revision=previous,expected=rev["fingerprint"]))
        call(c,path,dict(action="start",revision=previous,items=spec["spec"]["items"]))
        for _ in range(150):
            history=ok(c.request("GET",path))
            if any(a["kind"]=="v1_attempt" and a["body"]["state"]=="completed" for a in history["records"]):
                break
            time.sleep(.1)
        else:
            raise RuntimeError("legacy job timeout")
        delegated=ok(c.request("GET",path,token=grant["delegate_token"]))
        save("before",history)
    with start(root,out/"new.log") as c:
        assert ok(c.request("GET",path))==history
        assert ok(c.request("GET",path,token=grant["delegate_token"]))==delegated
        catalog=get(c,"assets")
        assert any(a["type"]=="数据表" for a in catalog)
        assert sum(a["type"]=="项目" for a in catalog)==2
        r=submit(c,project=previous)
        x=wait(c,r)
        backup=call(c,"/backups",{})
    dest=root.parent/"restored"
    archive=subprocess.check_output([sys.executable,"-m","argoism","restore","--backup",str(root/backup["backup_path"]),
                                     "--destination",str(dest)],text=True)
    with start(dest,out/"restore.log") as c:
        restored=get(c,r)
        assert restored["results"]==x["results"] and restored["events"]==x["events"]
        assert c.request("GET",path,token=grant["delegate_token"]).status_code!=200
        assert get(c,"assets/"+x["state"]["asset"])["body"]["run"]==r
        legacy=ok(c.request("GET",path))
        save("legacy-after-restore",legacy)
        assert history["confirmed"] and legacy==dict(history,confirmed=False)
        save("restored",dict(view=restored,legacy_unchanged_except_approval=True,archive=json.loads(archive),
                             identical_at_upgrade=True,delegate_at_upgrade=True,restored_old_token_rejected=True))

def browser(root):
    with start(root,out/"browser.log") as c:
        c.init()
        fixture(c,root.parent)
        subprocess.run(["node","frontend/harness-e2e.mjs"],check=True,
          env=dict(os.environ,V1_URL=c.base,V1_TOKEN=c.token,V1_OUT=str(out)))
        for i,r in enumerate(get(c)["runs"]):
            save("ui-run-"+str(i),get(c,r["id"]))

def public(root):
    with start(root,out/"public.log") as c:
        c.init()
        r=submit(c,template="public")
        paused=wait(c,r,lambda v:"python" in v["results"])
        assert paused["state"]["nodes"]["review"]["state"]=="blocked"
        retain(c,r,"制度记录仅供登记，保留全部排除")
        x=wait(c,r)
        assert not x["results"]["weights:0"]["constraints"]
        save("public",x)


def assets(root):
    import wave
    wav=io.BytesIO()
    with wave.open(wav,"wb") as f:
        f.setparams((1,2,8000,0,"NONE",""))
        f.writeframes(b"\0"*16000)
    from pathlib import Path
    with start(root,out/"assets.log") as c:
        c.init()
        dataset(c)
        refs=[]
        def create(kind,mime,data,**kw):
            return post(c,"asset",asset=dict(type=kind,mime=mime,content=base64.b64encode(data).decode(),
                title=kind,origin="A0 合成",collection="地方研究",a0=True,**kw))
        for kind in ("访谈","文献","代码","理论"):
            refs.append(create(kind,"text/plain",("仅限本地引用 "+kind).encode()))
        refs.append(create("录音","audio/wav",wav.getvalue()))
        # A single page with standard Type1 Helvetica; no remote resources.
        pdf=b"%PDF-1.4\n"
        contents="BT /F 14 Tf 40 100 Td (A0 practice) Tj ET"
        offsets=[]
        for i,body in enumerate(["<< /Type /Catalog /Pages 2 0 R >>","<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
          "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Resources << /Font << /F 4 0 R >> >> /Contents 5 0 R >>",
          "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",f"<< /Length {len(contents)} >>\nstream\n{contents}\nendstream"],1):
            offsets.append(len(pdf))
            pdf+=f"{i} 0 obj\n{body}\nendobj\n".encode()
        size=len(pdf)
        pdf+=("xref\n0 6\n0000000000 65535 f \n"+"".join(f"{n:010} 00000 n \n" for n in offsets)
             +f"trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n{size}\n%%EOF").encode()
        refs.append(create("论文","application/pdf",pdf))
        for r in refs:
            body=get(c,"assets/"+r)["body"]
            assert sha256(base64.b64decode(body["content"])).hexdigest()==body["hash"]
        old=get(c,"assets/"+refs[0])
        projects=[submit(c,template=t,reference=refs[0],location="第 1 行") for t in ("demo","policy")]
        for r in projects:
            wait(c,r)
        revised=create("访谈","text/plain",b"v2",previous=refs[0])
        assert old==get(c,"assets/"+refs[0])
        assert get(c,"assets/"+revised)["version"]==2
        assert all(get(c,r)["plan"]["reference"]["id"]==refs[0] for r in projects)
        assert c.request("POST","/harness/preview",json=dict(goal="x",mode="deepseek",budget=0)).status_code==409
        save("library",dict(catalog=get(c,"assets"),references=get(c)["runs"],checksums=True,provider=get(c)["configured"]))


def recovery(root):
    with start(root,out/"before.log") as c:
        c.init()
        r=submit(c,parallel=1)
        x=wait(c,r,lambda x:x["events"][-1]["verb"]=="spawn" and len(x["results"])>=1)
        save("pre-stop",x)
        c.process.kill()
        c.process.wait()
    with start(root,out/"after.log") as c:
        y=wait(c,r)
        assert any(e["verb"]=="reconcile" for e in y["events"])
        assert all(y["results"][k]==a for k,a in x["results"].items())
        assert get(c,r+"?after="+str(x["seq"]))["events"]==y["events"][x["seq"]:]
        save("restart",y)
        r=submit(c,mode="managed")
        deadline=time.time()+10
        while time.time()<deadline:
            z=get(c,r)
            if any(e["verb"]=="spawn" for e in z["events"]):
                post(c,"cancel",run=r,node="dispatch")
                break
        stop=wait(c,r,lambda x:x["state"]["nodes"]["dispatch"]["state"]=="cancelled")
        save("cancel",stop)
        assert any(e["verb"]=="exit" for e in stop["events"])
        post(c,"retry",run=r,node="dispatch")
        save("repeat",wait(c,r))
        r=submit(c,review=True)
        post(c,"revoke",run=r)
        assert get(c,r)["state"]["phase"]=="revoked"
        assert c.request("POST","/harness",json=dict(action="guide",run=r,node="review",note="x")).status_code==409

def edges(root):
    from argoism.study_job import proof_lock, prove
    from argoism.harness_plan import policy
    from argoism.study_input import parse
    checks={}
    try:
        prove(parse(policy())["constraints"],[["0","1","0"]],proof_lock())
    except ValueError as exc:
        assert "Lean exit=" in str(exc)
        checks["invalid_witness"]=str(exc)
    else:
        raise AssertionError("invalid witness accepted")
    with start(root,out/"before.log") as c:
        c.init()
        fixture(c,root.parent)
        install(c,root.parent/"skew.argo.json")
        grant=delegation(c)
        er=submit(c,mode="external",principal=grant["principal_id"])
        call(c,f"/delegations/{grant['delegation_id']}/revoke",{})
        stopped=wait(c,er,lambda v:v["state"]["phase"]=="expired")
        assert not stopped["results"]
        save("external-revoked",stopped)
        for wrong in (dict(parallel=7),dict(seconds=0),dict(reveal=True),dict(attempts=20)):
            assert c.request("POST","/harness/preview",json=dict(goal="x",**wrong)).status_code==409
        r=submit(c,lean=True,plugin="lab.skew")
        a=wait(c,r,seconds=100)
        save("program",a)
        assert a["results"]["metrics"]["values"]==["1/2","1","1"]
        checks["metrics"]=a["results"]["metrics"]
    with start(root,out/"after.log",environment={"ARGOISM_LEAN":str(root/"missing.exe")}) as c:
        b=get(c,r)
        assert b["changed"] and b["results"]==a["results"]
        checks["stale"]=b["changed"]
        assert c.request("POST","/harness/preview",json=dict(goal="x",lean=True)).status_code==422
        checks["without_lean"]=wait(c,submit(c))["state"]["phase"]
        save("proof-edges",checks)


def faults(root):
    # Deterministic fault injection on first pure call only. All tools after it are real.
    from argoism import harness as h
    from argoism.core import Ledger
    original=h.execute
    with start(root,out/"setup.log") as c:
        c.init()
        key=c.token
    ledger=Ledger(root)
    from argoism.harness_plan import plan
    from argoism.auth import identity
    from argoism.mixed_records import Records
    def fail_once(*args):
        h.execute=original
        raise OSError("injected transient storage error")
    with ledger.connection(write=True) as sql:
        s=Records(sql,identity(sql,"Bearer "+key))
        req=dict(goal="偏好识别暂态失败恢复",parallel=1)
        r=h.approve(s,plan(ledger,s,req))
    h.execute=fail_once
    close=h.start(ledger)
    try:
        for _ in range(200):
            with ledger.connection() as sql:
                b=Records(sql,identity(sql,"Bearer "+key)).latest(h.EVENT,r)["body"]
                if b["phase"]=="complete":
                    break
            time.sleep(.1)
        assert b["phase"]=="complete"
    finally:
        close()
        h.execute=original
    with start(root,out/"faults.log") as c:
        a=get(c,r)
        save("injected-transient",a)
        assert sum(e["verb"]=="auto_retry" for e in a["events"])==1
        assert sum(v["attempt"]==2 for v in a["state"]["nodes"].values())==1


def offline(root):
    # Offline protocol fixture only. It cannot contact a service or use a real key.
    from unittest.mock import patch
    from argoism import harness_clients as h
    captured=[]
    class Stub:
        status_code=200
        def __enter__(self):
            return self
        def __exit__(self,*args):
            pass
        def post(self,url,**kw):
            captured.append(json.loads(kw["data"]))
            return self
        def iter_lines(self,**kw):
            first=len(captured)==1
            delta=dict(tool_calls=[dict(index=0,id="offline",function=dict(name="run_plan",arguments="{}"))]) if first else dict(content="条件性结论")
            yield b"data: "+json.dumps(dict(model="offline",choices=[dict(delta=delta,finish_reason="tool_calls" if first else "stop")])).encode()
            yield b'data: {"choices":[],"usage":{"prompt_tokens":32,"completion_tokens":10}}'
            yield b'data: [DONE]'
    events=[]
    plan=dict(provider=h.pricing(),goal="LOCAL_ONLY",reference=dict(title="DO_NOT_SEND"))
    with patch.object(h,"_PROVIDER_KEY","not-a-credential"),patch.object(h.requests,"Session",Stub):
        args=(lambda v,k:events.append([v,k]),lambda:False)
        first=h.deepseek(plan,None,None,*args)
        second=h.deepseek(plan,first,dict(comparisons=3),*args)
        assert captured[1]["messages"][-1]["role"]=="tool"
        assert "LOCAL_ONLY" not in str(captured) and "DO_NOT_SEND" not in str(captured)
        Stub.status_code=404
        try:
            h.deepseek(plan,None,None,*args)
        except ValueError as exc:
            assert "404" in str(exc)
        else:
            raise AssertionError("provider failure ignored")
    with start(root,out/"offline.log",environment={"DEEPSEEK_API_KEY":"offline-placeholder"}) as c:
        c.init()
        for data in [dict(budget=1,transmit=True),dict(budget=50000,transmit=False),dict(budget=50000,transmit=True,template="firm")]:
            assert c.request("POST","/harness/preview",json=dict(goal="x",mode="deepseek",**data)).status_code==409
    save("OFFLINE_ONLY",dict(synthetic=True,captured=captured,stream=events,first=first,second=second,
                              denied=["404","budget","transfer","wrong sample"]))


if __name__=="__main__":
    main()
