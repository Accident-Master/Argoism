"""Run from the product root. Outputs are never reused. Real external adapters require opt-in."""
import argparse
import base64
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path[:0]=[str(Path.cwd()),str(Path("tests/p0a").resolve())]
from conftest import start
from support import dataset, call, ok, stage_file, import_request
from argoism.study_input import sample
from argoism.study_job import lean_path

parser=argparse.ArgumentParser()
parser.add_argument("output",type=Path)
parser.add_argument("cases",nargs="+")
args=parser.parse_args()
out=args.output.resolve()
out.mkdir(parents=True,exist_ok=False)
def save(name,value):
    (out/(name+".json")).write_text(json.dumps(value,ensure_ascii=False,indent=2),"utf8")

def request(c,path):
    return ok(c.request("GET",path))

def freeze(c,cfg,p="new",previous=None):
    preview=call(c,"/studies/preview",cfg)
    cmd=dict(action="freeze",config=cfg,previous=previous,expected=preview["expected"])
    rev=call(c,"/studies/"+p,cmd)
    return rev,preview["spec"]["items"]

def post(c,rev,action,**fields):
    return call(c,"/studies/"+rev["project"],dict(action=action,revision=rev["id"],**fields))

def poll(c,p,active=False):
    for _ in range(400):
        d=request(c,"/studies/"+p)
        a=[r["body"] for r in d["records"] if r["kind"]=="v1_attempt" and r["body"]["revision"]==d["current"]]
        if a and (a[-1]["state"]=="running" if active else a[-1]["state"] not in ("queued","running","cancelling")):
            return a[-1]
        time.sleep(.2)
    raise AssertionError("queue timeout")

def run(c,cfg,mode="all"):
    rev,items=freeze(c,cfg)
    post(c,rev,"approve",expected=rev["fingerprint"])
    path="/studies/"+rev["project"]
    data=dict(action="start",revision=rev["id"],items=items)
    first=call(c,path,data,key=rev["id"])
    assert call(c,path,data,key=rev["id"])==first
    if mode=="cancel":
        post(c,rev,"cancel")
    if mode=="crash":
        poll(c,rev["project"],True)
        c.process.kill()
        c.process.wait()
        return rev
    result=poll(c,rev["project"])
    save(mode,result)
    return rev,result

def api_case(tmp):
    root=tmp/"primary"
    with start(root,out/"hub.log") as c:
        c.init()
        cfg=sample("ols" if "stata" in args.cases else "demo")
        cfg.update(lean="lean" in args.cases,stata="stata" in args.cases)
        uploaded=ok(stage_file(c,cfg["csv"].encode(),name="menu.csv"))
        body=import_request(uploaded["file_token"],name="虚构决策")
        body.update(key_spec={"key_fields":["事件","方案"]},columns_meta={})
        asset=call(c,"/datasets/import",body)
        sid=asset["snapshot_id"]
        binding=request(c,"/studies/source/"+sid)
        cfg.update(snapshot=sid,csv=binding["csv"],mode="权威重跑")
        rev,a=run(c,cfg)
        print([(r["item"],r.get("error","OK")[:150]) for r in a["log"]])
        assert a["state"]=="completed"
        assert a["results"]["weights:0"]["bounds"][0]["low"]=="1/3"
        if cfg["stata"]:
            assert a["results"]["stata"]["observations"]==12
            assert len(a["raw"])==len(a["holm"])==2 and all(v is not None for v in a["raw"].values())
        p=rev["project"]
        post(c,rev,"validate",labels={"H1":"海","H2":"松"})
        duplicate=c.request("POST","/studies/"+p,json=dict(action="validate",revision=rev["id"],labels={"H1":"松","H2":"海"}))
        assert duplicate.status_code==409
        validation=next(r for r in request(c,"/studies/"+p)["records"] if r["kind"]=="v1_validation")
        assert validation["body"]["mean_size"]==1.5 and "非独立" in validation["body"]["status"]
        assert validation["created_at"]>validation["body"]["predicted_at"]
        save("validation",dict(duplicate=duplicate.status_code,**validation))
        post(c,rev,"claim",claim="合成区间核对",scope="仅演示",against="加入 X 得空集")
        data=request(c,"/studies/"+p+"/bundle")
        (out/"study.zip").write_bytes(base64.b64decode(data["zip"]))
        with zipfile.ZipFile(out/"study.zip") as z:
            for f,h in json.loads(z.read("manifest.json")).items():
                assert hashlib.sha256(z.read(f)).hexdigest()==h
        cfg=sample("unknown")
        cfg["goals"][0]["unit"]="调整分"
        other,next_items=freeze(c,cfg,p,rev["id"])
        post(c,other,"approve",expected=other["fingerprint"])
        assert c.request("POST","/studies/"+p,json=dict(action="approve",revision=rev["id"],expected=rev["fingerprint"])).status_code==409
        save("versions",request(c,"/studies/"+p))
        _,stopped=run(c,sample("firm"),"cancel")
        assert stopped["state"]=="cancelled"
        fail=sample("public")
        fail["lean"]=cfg.get("lean",False)
        if "lean" in args.cases:
            fail["lean"]=True
            failed_rev,failed=run(c,fail,"exception")
            assert failed["state"]=="failed"
            pure,proof=run(c,sample("theory"),"theory")
            assert proof["results"]["theory"]["statements"]==["AF01","AF02","AF03","AF04","AF05"]
            (out/"theory.zip").write_bytes(base64.b64decode(request(c,"/studies/"+pure["project"]+"/bundle")["zip"]))
        interrupted=run(c,sample("demo"),"crash")
    with start(root,out/"restart.log") as c:
        assert poll(c,interrupted["project"])["state"]=="interrupted"
        backup=call(c,"/backups",{})
        old=request(c,"/studies/"+p)
    dest=tmp/"restored"
    restore=subprocess.check_output([sys.executable,"-m","argoism","restore","--backup",str(root/backup["backup_path"]),
                                     "--destination",str(dest)],text=True)
    with start(dest,out/"restored.log") as c:
        restored=request(c,"/studies/"+p)
        assert old["confirmed"] and not restored["confirmed"] and restored==dict(old,confirmed=False)
        assert request(c,"/studies/source/"+sid)==binding
        if "lean" in args.cases:
            assert poll(c,failed_rev["project"])==failed
        assert poll(c,interrupted["project"])["state"]=="interrupted"
        assert c.request("POST","/studies/"+p,json=dict(action="start",revision=other["id"],items=next_items)).status_code==403
        post(c,other,"approve",expected=other["fingerprint"])
        post(c,other,"start",items=next_items)
        again=poll(c,p)
        save("restored-run",again)
        assert again["state"]=="completed"
        save("recovery",dict(archive=json.loads(restore),project=p,history_equal=True,asset=binding["manifest"],interrupted=True,reran=True,reauthorized=True,failures_checked="lean" in args.cases))


def guards_case(tmp):
    """Local interface checks only. No external client or non-synthetic data."""
    from argoism.study_input import csv_text
    import csv
    with start(tmp/"limits",out/"guard-hub.log") as c:
        c.init()
        cfg=sample()
        header,*options=list(csv.reader(cfg["csv"].splitlines()))
        table=[header+["成本","收入","稳定性"]]
        for i in range(27):
            for j,row in enumerate(options[:2]):
                values=[str((i+1)**k if j==0 else 0) for k in range(1,6)]
                table.append([f"Q{i}",*row[1:-2],*values])
                table[-1][4]=f"2024-01-{i+1:02}"
                table[-1][21]=f"fixture:deadline{i}"
        cfg.update(csv=csv_text(table),errors=[],seconds=1)
        cfg["goals"].extend(dict(field=x,unit="分",sign=1,scale="1") for x in table[0][-3:])
        _,timeout=run(c,cfg,"deadline")
        assert timeout["state"]=="failed" and timeout["log"][0]["state"]=="timeout"
        assert "无法回代" in timeout["log"][-1]["error"]
        base=sample()
        rev,items=freeze(c,base)
        session_data=dataset(c)
        session=call(c,"/sessions",dict(purpose="合成权限测试",bindings=[dict(dataset_id=session_data["dataset_id"],
                    snapshot_id=session_data["snapshot_id"])]))
        grant=call(c,"/sessions/"+session["session_id"]+"/delegations",dict(requested_scope=["run"],
            expires_at=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()))
        post(c,rev,"access",principal=grant["principal_id"],enable=True)
        token=grant["delegate_token"]
        path="/studies/"+rev["project"]
        def delegated(action,**extra):
            return c.request("POST",path,token=token,json=dict(action=action,revision=rev["id"],**extra))
        rejected={"approve":delegated("approve",expected=rev["fingerprint"]).status_code,
                  "unapproved":delegated("start",items=items).status_code,
                  "reveal":delegated("validate",labels={}).status_code,
                  "other":c.request("GET","/studies/absent",token=token).status_code}
        assert set(rejected.values())=={403}
        ok(delegated("suggest",note="增加误差情景"))
        post(c,rev,"approve",expected=rev["fingerprint"])
        rejected["over_budget"]=delegated("start",items=items+["extra"]).status_code
        assert rejected["over_budget"]==409
        ok(delegated("start",items=items))
        assert poll(c,rev["project"])["state"]=="completed"
        evidence=ok(c.request("GET",path,token=token))
        assert "records" not in evidence and evidence["evidence"][0]["intervals"][0]["high"]=="1/2"
        post(c,rev,"access",principal=grant["principal_id"],enable=False)
        rejected["revoked"]=delegated("start",items=items).status_code
        assert rejected["revoked"]==403
        # Preserve a fit event's identity and move its labels to holdout.
        header,*options=list(csv.reader(base["csv"].splitlines()))
        for row in options:
            if row[0]=="T1":
                row[9]="未知"
                row[15]="留出"
        base["csv"]=csv_text([header]+options)
        second,attempt=run(c,base,"reused")
        assert attempt["state"]=="completed"
        reused=c.request("POST","/studies/"+second["project"],json=dict(action="validate",revision=second["id"],
                        labels={"T1":"松","H1":"海","H2":"松"}))
        assert reused.status_code==409 and reused.json()["error_code"]=="SAMPLE_OVERLAP"
        save("guards",dict(rejections=rejected,overlap=reused.json(),evidence=evidence,external=False))


def agent_case(tmp):
    from real_codex import invoke
    with start(tmp/"team",out/"agent-hub.log") as c:
        c.init()
        d=dataset(c)
        session=call(c,"/sessions",dict(purpose="V1 合成验收",bindings=[dict(dataset_id=d["dataset_id"],snapshot_id=d["snapshot_id"])]))
        deleg=call(c,"/sessions/"+session["session_id"]+"/delegations",dict(requested_scope=["run"],
                      expires_at=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()))
        token=deleg["delegate_token"]
        rev,items=freeze(c,sample())
        p=rev["project"]
        path="/studies/"+p
        def denied(action,status,**fields):
            r=c.request("POST",path,token=token,json=dict(action=action,revision=rev["id"],**fields))
            assert r.status_code==status,(status,r.status_code)
        assert c.request("GET",path,token=token).status_code==403
        post(c,rev,"access",principal=deleg["principal_id"],enable=True)
        denied("approve",403,expected=rev["fingerprint"])
        denied("start",403,items=items)
        os.environ["ARGOISM_V1_MCP"]="1"
        def external(name,text,expected):
            lines=invoke(c.base,token,"Use only the argoism MCP tools. No shell or files. Synthetic project "+p+
                " revision "+rev["id"]+". "+text,out/name)
            calls=[line.get("tool") for line in lines if line.get("tool")]
            assert all(tool in calls for tool in expected),calls
            events=[json.loads(line) for line in (out/name/"codex-events.jsonl").read_text("utf8").splitlines()]
            tools=[e["item"] for e in events if e["type"]=="item.completed" and e["item"]["type"]=="mcp_tool_call"]
            outputs=[json.loads(item["result"]["content"][0]["text"]) for item in tools if item["tool"] in ("study_evidence","study_action")]
            save(name+"-returned",outputs)
            assert all(item["arguments"]["project"]==p for item in tools)
            if name=="propose":
                assert outputs[0]["revision"]==rev["id"] and tools[1]["arguments"]["action"]=="suggest"
                assert outputs[1]["id"] in [r["id"] for r in request(c,path)["records"] if r["kind"]=="v1_proposal"]
            else:
                assert tools[0]["arguments"]["action"]=="start"
                final=outputs[-1]
                assert final["run"]==outputs[0]["id"] and final["revision"]==rev["id"]
                state=final["evidence"][-1]
                assert state["state"]=="completed" and [state["intervals"][0][k] for k in ("low","high")]==["1/3","1/2"]
                assert state["id"] in [r["id"] for r in request(c,path)["records"] if r["kind"]=="v1_attempt" and r["body"]["state"]=="completed"]
            return calls
        tools=["study_evidence","study_action"]
        propose=external("propose","Call study_evidence then study_action with action suggest, key proposal-1, note suggesting a robustness check. Do not start.",tools)
        assert any(r["kind"]=="v1_proposal" for r in request(c,path)["records"])
        # Only the actual owner approves in the workbench. No automated POST here.
        print("项目及修订",p,rev["id"],items,"请在本机打开",c.base.replace("/api/v1","/ui/"),"凭证文件",c.root/"owner.token",
              "研究项目 → 目标权衡练习 → 负责人批准计划。请勿点击执行。",flush=True)
        for _ in range(600):
            if request(c,path)["confirmed"]:
                break
            time.sleep(1)
        else:
            raise TimeoutError("未收到负责人批准")
        save("approval",dict(project=p,revision=rev["id"],manual=True,items=items))
        denied("start",409,items=items+["extra"])
        calls=external("execute","Owner approved the exact task list "+json.dumps(items)+". Call study_action with action start, key execution-1 and items exactly as given. Then call study_evidence repeatedly until state completed (up to 10 times). The run ID is constant and the evidence ID changes on each status update. Report intervals or the last state.",tools)
        assert poll(c,p)["state"]=="completed"
        summary=ok(c.request("GET",path,token=token))
        assert summary["evidence"][-1]["intervals"][0]["low"]=="1/3" and "records" not in summary
        save("delegate-summary",summary)
        post(c,rev,"access",principal=deleg["principal_id"],enable=False)
        denied("suggest",403,note="denied")
        call(c,"/delegations/"+deleg["delegation_id"]+"/revoke",{})
        assert c.request("GET",path,token=token).status_code==401
        save("agent",dict(scope_rejected=True,approval_rejected=True,budget_rejected=True,revoked=True,propose=propose,calls=calls))

def ui_case(tmp):
    with start(tmp/"ui",out/"ui.log") as c:
        c.init()
        from study_checks import publish_menu
        _,master=publish_menu(c,sample())
        if "stata" in args.cases:
            cfg=dict(sample("ols"),title="跨版检查")
            r,run1=run(c,cfg,"stats")
            assert run1["state"]=="completed"
            cfg=dict(sample("conflict"),title="跨版检查",stata=True)
            # A valid rational for the exact solver, outside Stata's decimal input contract.
            cfg["csv"]=cfg["csv"].replace(",2,0\n",",5/2,0\n")
            r2,items=freeze(c,cfg,r["project"],r["id"])
            post(c,r2,"approve",expected=r2["fingerprint"])
            post(c,r2,"start",items=items)
            b=poll(c,r2["project"])
            assert b["state"]=="failed" and list(b["holm"].values())==[None,None]
            findings=request(c,"/studies/"+r2["project"])
            save("findings",findings)
            assert {x["category"] for x in findings["findings"]}=={"未完成","反向证据","未显著"}
        subprocess.run(["node","frontend/study-e2e.mjs"],check=True,
            env=dict(os.environ,V1_FINDINGS="1" if "stata" in args.cases else "",V1_MASTER=master["snapshot_id"],V1_URL=c.base,V1_TOKEN=c.token,V1_OUT=str(out),
                     V1_LEAN="1" if "lean" in args.cases else ""))
    for name in ("plain","asset"):
        with zipfile.ZipFile(out/(name+".zip")) as z:
            spec=json.loads(z.read("复现输入.json"))
            assert bool(spec["binding"].get("dataset"))==(name=="asset")
            assert ("Proof.log" in z.namelist())==(name=="asset" and "lean" in args.cases)
            assert "1/3" in z.read("权重与敏感性.csv").decode()

def upgrade_case(tmp):
    from research_release_cases import legacy_run
    from argoism.core import Ledger
    old=Path(os.environ["ARGOISM_OLD_REPO"]).resolve()
    assert old!=Path.cwd() and not (old/"argoism/study_service.py").exists()
    root=tmp/"old"
    def record():
        with Ledger(root).connection() as sql:
            assert not sql.execute("PRAGMA foreign_key_check").fetchall()
            return dict(run=dict(sql.execute("SELECT id,spec_hash,request_hash,input_manifest_hash FROM runs").fetchone()),
                        snapshot=dict(sql.execute("SELECT id,manifest_hash,dictionary_hash FROM dataset_snapshots").fetchone()))
    with start(root,out/"before.log",cwd=old) as c:
        owner=c.init()["owner_id"]
        d=dataset(c)
        first=legacy_run(c,d,owner)
        before=record()
        snap=request(c,"/snapshots/"+d["snapshot_id"])
        save("old",dict(before=before,snapshot=snap,result=first))
    with start(root,out/"after.log") as c:
        second=request(c,"/runs/"+before["run"]["id"]+"/results")
        assert second==first and before==record()
        assert request(c,"/snapshots/"+d["snapshot_id"])==snap
        again=legacy_run(c,d,owner)
        assert again["result"]==first["result"] and again["run_id"]!=first["run_id"]
        save("upgraded",dict(unchanged=before,result=second,new_run=again))

def launch_case(tmp):
    import socket,psutil,re,requests
    root=tmp/"practice"
    log=[]
    with socket.socket() as busy:
        busy.bind(("127.0.0.1",0))
        busy.listen()
        port=busy.getsockname()[1]
        for n in range(2):
            file=out/f"startup-{n}.log"
            cmd=["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-File","study.ps1",
                 "-Instance",str(root),"-Port",str(port)]
            env=dict(os.environ,ARGOISM_LEAN="missing",DVC_SITE_CACHE_DIR=str(tmp/"cache"))
            with file.open("wb") as f:
                process=subprocess.Popen(cmd,env=env,stdout=f,stderr=subprocess.STDOUT,
                                         creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                for i in range(200):
                    match=re.search(r"Uvicorn running on http://127.0.0.1:(\d+)",file.read_text("utf8",errors="ignore"))
                    if match or process.poll()!=None:break
                    time.sleep(.1)
                assert match,file.name
                actual=int(match[1])
                assert actual!=port
                from conftest import Client
                c=Client(f"http://127.0.0.1:{actual}/api/v1",root,process)
                assert c.http.get(f"http://127.0.0.1:{actual}/ui/",timeout=5).ok
                if n==0:
                    c.init()
                    fail=sample()
                    fail["lean"]=True
                    assert c.request("POST","/studies/preview",json=fail).status_code==422
                    rev,a=run(c,sample("firm"),"no-lean")
                    assert a["state"]=="completed"
                else:
                    assert poll(c,rev["project"])==a
                log.append(dict(port=actual,busy=port,project=rev["project"],startup=n))
            finally:
                if process.poll() is None:
                    children=psutil.Process(process.pid).children(recursive=True)
                    for child in reversed(children):
                        try:child.terminate()
                        except psutil.NoSuchProcess:pass
                    process.wait(10)
    save("launch",log)

def main():
    manifest={"cases":args.cases,"version":sys.version,"passed":[]}
    if Path(".git").exists():
        manifest["git"]=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
        manifest["dirty"]=bool(subprocess.check_output(["git","status","--porcelain"]))
    else:
        manifest["git"]=os.environ.get("ARGOISM_TEST_SHA")
    try:
        with tempfile.TemporaryDirectory(prefix="argoism-v1-") as tmp:
            os.environ["DVC_SITE_CACHE_DIR"]=str(Path(tmp)/"dvc-cache")
            for case in args.cases:
                if case in ("lean","stata"):continue
                if case in ("old_labels","d2","revision","legacy","r3","overlap"):
                    import study_checks
                    getattr(study_checks,case)(Path(tmp),out,sys.modules[__name__])
                else:
                    globals()[case+"_case"](Path(tmp))
                # Allow inherited Windows handles to close before disposing the temporary root.
                time.sleep(.8)
                manifest["passed"].append(case)
    finally:
        save("execution",manifest)

if __name__=="__main__":
    main()
