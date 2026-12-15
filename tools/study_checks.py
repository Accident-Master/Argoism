"""R2 portable synthetic service experiments. Invoked by verify_studies."""
import base64
import csv
import io
import os
from pathlib import Path
import subprocess
import sys
import zipfile
from argoism.study_input import sample,csv_text
from conftest import start
from support import call,ok,stage_file,import_request


def publish_menu(c,cfg):
    from test_research_data import recipe,build
    staged=ok(stage_file(c,cfg["csv"].encode(),name="decisions.csv"))
    req=import_request(staged["file_token"],name="虚构决策")
    req.update(key_spec={"key_fields":["事件","方案"]},columns_meta={"就业":{"unit":"分"}})
    src=call(c,"/datasets/import",req)
    grain={"kind":"cross_section","entity":["事件","方案"]}
    joins=[dict(op="join",source=role,left=grain["entity"],right=grain["entity"],how="left",
            cardinality="1:1",columns={"就业":"就业_"+role}) for role in ["prior","other"]]
    master,_=build(c,recipe({r:(src,grain) for r in ["main","prior","other"]},"main",joins,grain))
    return src,master


def restore(c,dest,backup):
    subprocess.run([sys.executable,"-m","argoism","restore","--backup",str(c.root/backup["backup_path"]),
                    "--destination",str(dest)],check=True)


def d2(tmp,out,api):
    from test_release import draft,preview,confirm,confirm_payload
    cfg=sample()
    with start(tmp/"master",out/"hub.log") as c:
        c.init()
        src,master=publish_menu(c,cfg)
        sid=master["snapshot_id"]
        binding=api.request(c,"/studies/source/"+sid)
        cfg.update(mode="权威重跑",snapshot=sid,csv=binding["csv"])
        pre=call(c,"/studies/preview",cfg)
        b=pre["spec"]["binding"]
        assert len(b["sample_keys"])==8 and set(b["lock"]["inputs"])=={"prior","other","main"}
        cols={g["physical_name"]:g for g in b["columns"]}
        assert cols["就业_prior"]["variable_id"]!=cols["就业_other"]["variable_id"]
        assert all(r["就业_prior"]==r["就业_other"] for r in pre["spec"]["data"]["rows"])
        assert pre["spec"]["registry"]["mapping"][1]["variable"]==cols["就业"]["variable_id"]
        api.save("d2-preview",pre)
        rev,result=api.run(c,cfg,"d2-run")
        assert result["state"]=="completed"
        pending,items=api.freeze(c,cfg)
        api.post(c,pending,"approve",expected=pending["fingerprint"])
        cand=draft(c,src,"metadata_only",columns_meta={"就业":{"unit":"分","definition":"同值新口径"}})
        report=preview(c,cand)
        newer=ok(confirm(c,cand,confirm_payload(src,report)))
        status=api.request(c,"/studies/"+rev["project"])
        assert "上游" in status["stale"]
        checks=[]
        for path,body in [("preview",cfg),("new",dict(action="freeze",config=cfg,expected=pre["expected"])),
             (pending["project"],dict(action="approve",revision=pending["id"],expected=pending["fingerprint"])),
             (pending["project"],dict(action="start",revision=pending["id"],items=items)),
             (rev["project"],dict(action="claim",revision=rev["id"],claim="旧结果",scope="测试",against="旧口径"))]:
            r=c.request("POST","/studies/"+path,json=body)
            assert r.status_code==409,(r.status_code,r.text)
            checks.append(r.json())
        api.save("upstream",dict(newer=newer,checks=checks,old=status))
        backup=call(c,"/backups",{})
    dest=tmp/"after"
    restore(c,dest,backup)
    with start(dest,out/"restored.log") as c:
        assert "上游" in api.request(c,"/studies/"+rev["project"])["stale"]
        assert api.poll(c,rev["project"])==result


def old_labels(tmp,out,api):
    old=Path(os.environ["ARGOISM_R1_REPO"]).resolve()
    assert old!=Path.cwd()
    root=tmp/"prior"
    cfg=sample()
    cfg.update(synthetic=False,seen=False,blind="合成测试模拟保管",
               csv=cfg["csv"].replace("fixture:","https://example.invalid/synthetic/"))
    rows=list(csv.reader(io.StringIO(cfg["csv"])))
    archive=[rows[0]]
    for r in rows[1:]:
        if r[0].startswith("H"):
            r[15]="登记"
            r[9]="是" if r[7]=="海" else "否"
            archive.append(r)
    with start(root,out/"old.log",cwd=old) as c:
        c.init()
        previous=api.request(c,"/studies")["templates"]["demo"]
        previous.update(csv=csv_text(archive),synthetic=False,seen=True)
        prior,_=api.freeze(c,previous)
        backup=call(c,"/backups",{})
    dest=tmp/"recovered"
    restore(c,dest,backup)
    with start(dest,out/"after.log") as c:
        old_plan=api.request(c,"/studies/"+prior["project"])
        assert old_plan["stale"] and old_plan["records"][0]["body"]["spec"]["data"]["allocation"]=={}
        for key,text in [("stop","完成第一个任务即停止"),("rule","只把唯一且正确的预测计为命中")]:
            assert c.request("POST","/studies/preview",json=dict(cfg,**{key:text})).status_code==422
        for field in ["约束","来源","链接","严格依据"]:
            data=list(csv.reader(io.StringIO(cfg["csv"])))
            data[4][data[0].index(field)]="未知"
            preview=call(c,"/studies/preview",dict(cfg,csv=csv_text(data)))["spec"]["data"]
            assert len(preview["constraints"])==(2 if field=="严格依据" else 1)
            api.save("preview-"+field,preview)
        cfg["csv"]=cfg["csv"].replace("H1,","H1b,")
        pre=call(c,"/studies/preview",cfg)
        assert len(pre["spec"]["exposure"]["history"])==2
        rev,result=api.run(c,cfg,"run")
        assert result["state"]=="completed"
        api.post(c,rev,"validate",labels={"H1b":"海","H2":"松"})
        path="/studies/"+rev["project"]
        v=api.request(c,path)["records"][-1]["body"]
        assert v["exposed"] and "非独立" in v["status"] and (v["hits"],v["unique_hits"],v["n"])==(2,1,2)
        api.save("same-source",dict(legacy=old_plan,preview=pre,validation=v))
        (out/"old.zip").write_bytes(base64.b64decode(api.request(c,path+"/bundle")["zip"]))



def revision(tmp,out,api):
    cfg=sample("ols")
    cfg.update(analysis=dict(python=True,x="环境质量",y="就业"),budget=12,stata="stata" in api.args.cases,
               scenarios=[dict(kind="尺度",field="就业",value="2"),dict(kind="可行性",event="T2",other="松")])
    with start(tmp/"r2",out/"app.log") as c:
        c.init()
        r,a=api.run(c,cfg,"models")
        assert a["state"]=="completed" and a["results"]["ols"]["n"]==12
        by={log["item"]:log["trace"] for log in a["log"]}
        for name,n,h in [("weights:0",12,"e36f09ba"),("scenario:1",10,"9e8d5e05")]:
            t=by[name]
            assert t["input_count"]==16 and t["input_digest"].startswith("0b8389da")
            assert t["sample"].startswith(h) and len(t["keys"])==n and len(t["events"])==n//2
        assert a["results"]["ols"]["slope"]=="89/161"
        api.post(c,r,"claim",items=["scenario:1"],claim="剔除松",against="同原样本对照",scope="合成",accept=False)
        stored=api.request(c,"/studies/"+r["project"])["records"][-1]["body"]
        assert stored["sample"]==by["scenario:1"]["sample"]
        if cfg["stata"]:
            assert by["stata"]==by["ols"]
            from fractions import Fraction
            from math import isclose
            native=a["results"]["stata"]
            assert isclose(float(Fraction(a["results"]["ols"]["slope"])),native["terms"][1]["coefficient"],abs_tol=1e-10)
            assert sorted(native["sample"])==sorted(a["results"]["ols"]["keys"])
        api.post(c,r,"validate",labels={"H1":"松","H2":"海"})
        path="/studies/"+r["project"]
        cfg["definitions"]["parameter"]="新定义"
        rev,items=api.freeze(c,cfg,r["project"],r["id"])
        report=api.request(c,path)
        assert set(report["changed_proofs"][r["id"]])=={"AF03","AF04","AF05"}
        api.save("revisions",report)
        old=api.request(c,path+"/bundle?revision="+r["id"])
        (out/"R1.zip").write_bytes(base64.b64decode(old["zip"]))
        with zipfile.ZipFile(out/"R1.zip") as z:
            import json
            assert json.loads(z.read("研究记录.json"))["current"]==r["id"]
            assert "集合覆盖 1/2" in z.read("中文研究报告.md").decode()
        cfg=sample("conflict")
        rows=list(csv.reader(io.StringIO(cfg["csv"])))
        rows[4][12]="合成严格比较记录"
        cfg.update(csv=csv_text(rows),lean="lean" in api.args.cases)
        conflict,fail=api.run(c,cfg,"conflict")
        assert fail["state"]==("failed" if cfg["lean"] else "completed")
        (out/"conflict.zip").write_bytes(base64.b64decode(api.request(c,"/studies/"+conflict["project"]+"/bundle")["zip"]))
        with zipfile.ZipFile(out/"conflict.zip") as z:
            assert "T2" in z.read("严格矛盾环.svg").decode()
            assert "X" in z.read("权重矛盾-weights-0.svg").decode()
    for f in ("R1","conflict"):
        with (out/(f+"-replay.json")).open("wb") as log:
            subprocess.run([sys.executable,str(Path("tools/replay_study.py").resolve()),str(out/(f+".zip"))],
                           cwd=tmp,stdout=log,check=True)


def r3(tmp,out,api):
    from copy import deepcopy
    with start(tmp/"proof",out/"hub.log") as c:
        c.init()
        cfg=dict(sample("theory"),scope=["AF03","AF05"])
        r,a=api.run(c,cfg,"pure")
        assert a["state"]=="completed"
        path="/studies/"+r["project"]
        fields=dict(claim="AF03 与 AF05 内置命题",against="不支持任意文字命题",scope="仅内置数学范围",accept=False)
        assert c.request("POST",path,json=dict(action="claim",revision=r["id"],items=["ols"],**fields)).status_code==422
        api.post(c,r,"claim",items=["theory"],**fields)
        fresh=api.request(c,path)
        claim=fresh["records"][-1]["body"]
        assert claim["acceptance"]=="未接纳" and claim["sample"]=="不适用" and claim["propositions"]==cfg["scope"]
        assert claim["links"]==a["log"] and claim["run"]==fresh["records"][-2]["id"]
        api.save("fresh",fresh)
        newer=deepcopy(cfg)
        newer["definitions"]["parameter"]="变更参数，需重审依赖"
        api.freeze(c,newer,r["project"],r["id"])
        assert set(api.request(c,path)["changed_proofs"][r["id"]])=={"AF03","AF04","AF05"}
        bundle=api.request(c,path+"/bundle?revision="+r["id"])
        (out/"pure.zip").write_bytes(base64.b64decode(bundle["zip"]))
        with zipfile.ZipFile(out/"pure.zip") as z:
            assert all(k in z.read("主张与依据.csv").decode() for k in ["历史修订","不适用","未接纳",a["log"][0]["run_id"]])
            assert all(k in z.read("命题与证明.csv").decode() for k in ["依赖已变化","未选"])
        data=sample()
        data.update(reference=r["id"],checks=dict(authority="虚构授权甲市",budget="年度净支出",unit="万元",source="fixture:T1 预算表",state="存在争议"))
        data["goals"][0]["measurement"]="虚构指标，代理效度待核"
        ref,items=api.freeze(c,data)
        actual=api.request(c,"/studies/"+ref["project"])
        assert actual["records"][0]["body"]["spec"]["registry"]["reference"]["receipt"]==r["fingerprint"]
        api.save("reference",actual)
        data["theory"]["definition"]="已偏离原文"
        assert c.request("POST","/studies/preview",json=data).status_code==409
        bad=sample()
        bad["csv"]=bad["csv"].replace("松,技术松,否,是","杉,技术杉;未知,否,是")
        src,master=publish_menu(c,bad)
        for label,sid in [("inline",None),("asset",src["snapshot_id"]),("master",master["snapshot_id"])]:
            case=deepcopy(bad)
            if sid:
                case.update(snapshot=sid,csv=api.request(c,"/studies/source/"+sid)["csv"])
            pre=call(c,"/studies/preview",case)
            assert [x["event"] for x in pre["spec"]["data"]["constraints"]]==["T1"]
            case["goals"][0]["unit"]="未知"
            refused=c.request("POST","/studies/preview",json=case)
            assert refused.status_code==422 and "单位" in refused.text
            api.save(label,dict(preview=pre,unknown_unit=refused.json()))
    with (out/"pure-check.json").open("wb") as log:
        subprocess.run([sys.executable,str(Path("tools/replay_study.py").resolve()),str(out/"pure.zip")],
                       cwd=tmp,stdout=log,check=True)


def legacy(tmp,out,api):
    old=Path(os.environ["ARGOISM_R2_REPO"]).resolve()
    assert old!=Path.cwd()
    with start(tmp/"old",out/"prior.log",cwd=old) as c:
        c.init()
        cfg=api.request(c,"/studies")["templates"]["demo"]
        rows=list(csv.reader(io.StringIO(cfg["csv"])))
        for row in rows:
            if row[0]=="H1":
                row[0]="H1b"
                row[4]="20240318"
                row[8]+=";"+row[8]
                row[7]+="乙"
                row[21]="fixture:old"
        cfg.update(csv=csv_text(rows),seen=False)
        r,a=api.run(c,cfg,"old-run")
        assert a["state"]=="completed"
        api.post(c,r,"validate",labels={"H1b":"海乙","H2":"松"})
        before=api.request(c,"/studies/"+r["project"])
        backup=call(c,"/backups",{})
    dest=tmp/"restored"
    restore(c,dest,backup)
    with start(dest,out/"recovered.log") as c:
        after=api.request(c,"/studies/"+r["project"])
        assert "接触史" in after["stale"] and before["records"]==after["records"]
        case=sample()
        case["csv"]=csv_text([v for v in csv.reader(io.StringIO(case["csv"])) if v[0]!="H2"])
        pre=call(c,"/studies/preview",case)
        assert any(item["reason"]=="已揭示" for item in pre["spec"]["exposure"]["history"])
        rev,new=api.run(c,case,"rerun")
        assert new["state"]=="completed"
        blocked=c.request("POST","/studies/"+rev["project"],json=dict(action="validate",revision=rev["id"],labels={"H1":"海"}))
        assert blocked.status_code==409 and "已揭示" in blocked.text
        api.save("legacy",dict(before=before,after=after,preview=pre,blocked=blocked.json()))


def overlap(tmp,out,api):
    """Run each reviewed pair in a separate instance. Never write to the review folder."""
    import json
    from argoism.study_policy import POLICY
    from argoism.study_input import parse
    cases=json.loads(Path(os.environ["ARGOISM_OVERLAP"]).read_text("utf8"))
    prior=Path(os.environ["ARGOISM_R3_REPO"]).resolve()
    assert prior!=Path.cwd() and cases["head"].startswith("4502e48")
    results={}
    def config(name):
        return dict(sample(),csv=cases[name]["csv"],seen=False)
    def check(c,r,labels):
        path="/studies/"+r["project"]
        before=api.request(c,path)
        assert not any(x["kind"]=="v1_validation" for x in before["records"])
        refused=c.request("POST",path,json=dict(action="validate",revision=r["id"],labels=labels))
        assert refused.status_code==409 and refused.json()["error_code"]=="SAMPLE_OVERLAP",refused.text
        assert before["records"]==api.request(c,path)["records"]
        return dict(validation=refused.status_code,message=refused.json(),written=0,records=before)
    for name in ["no_extra","same","control","history","late"]:
        with start(tmp/name,out/(name+".log")) as c:
            c.init()
            cfg=config("history" if name=="late" else name)
            if name in ("no_extra","same"):
                preview=c.request("POST","/studies/preview",json=cfg)
                freeze=c.request("POST","/studies/new",json=dict(action="freeze",config=cfg,expected="unused"))
                for resp in [preview,freeze]:
                    assert resp.status_code==422 and "T1b" in resp.text and "重叠" in resp.text
                assert not api.request(c,"/studies")["projects"]
                results[name]=dict(preview=422,freeze=422,message=preview.json(),csv=cfg["csv"])
                continue
            if name!="late":
                _,fitted=api.run(c,config(name+"_fit"),name+"-fit")
                assert fitted["state"]=="completed"
            else:
                cfg["csv"]+="".join(x for x in sample()["csv"].splitlines(True) if x.startswith("H1,"))
            pre=call(c,"/studies/preview",cfg)
            known=pre["spec"]["exposure"]["known"]
            assert known==(name!="late")
            rev,attempt=api.run(c,cfg,name+"-forecast")
            assert attempt["state"]=="completed"
            labels=dict(T1b="松")
            if name=="late":
                labels["H1"]="海"
                _,fit=api.run(c,config("history_fit"),"late-fit")
                assert fit["state"]=="completed"
            assert set(attempt["results"]["weights:0"]["predictions"])==set(labels)
            results[name]=dict(preview=200,known=known,csv=cfg["csv"],**check(c,rev,labels))
            if name=="history":
                for case in ("same","history"):
                    (out/(case+".csv")).write_text(config(case)["csv"],"utf8",newline="\n")
                if "stata" in api.args.cases:
                    decimal=dict(sample(),title="十进制核对",stata=True)
                    decimal["csv"]=decimal["csv"].replace(",2,0\n",",5/2,0\n")
                    _,failure=api.run(c,decimal,"decimal")
                    assert failure["state"]=="failed" and "ConversionSyntax" in failure["log"][-1]["error"]
                subprocess.run(["node","frontend/overlap-e2e.mjs"],check=True,
                    env=dict(os.environ,V1_URL=c.base,V1_TOKEN=c.token,V1_OUT=str(out),
                             V1_CHECK_DECIMAL="1" if "stata" in api.args.cases else ""))
            api.save("overlap",results)
    with start(tmp/"v3",out/"old.log",cwd=prior) as c:
        c.init()
        old,a=api.run(c,config("history_fit"),"v3-fit")
        assert a["state"]=="completed"
        ordinary,run=api.run(c,sample(),"v3-demo")
        api.post(c,ordinary,"validate",labels=dict(H1="海",H2="松"))
        paths=["/studies/"+r["project"] for r in (old,ordinary)]
        records=[api.request(c,path)["records"] for path in paths]
        assert records[1][-1]["body"]["n"]==2
        backup=call(c,"/backups",{})
    dest=tmp/"new"
    restore(c,dest,backup)
    with start(dest,out/"restored.log") as c:
        after=[api.request(c,path) for path in paths]
        for i,p in enumerate(after):
            assert p["records"]==records[i] and "有效菜单" in p["stale"]
            assert p["records"][0]["body"]["spec"]["policy"]["version"]==3
            rejected=c.request("POST",paths[i],json=dict(action="approve",revision=p["current"],expected=p["records"][0]["fingerprint"]))
            assert rejected.status_code==409 and "有效菜单" in rejected.text
        cfg=config("history")
        preview=call(c,"/studies/preview",cfg)
        assert preview["spec"]["policy"]==POLICY and preview["spec"]["exposure"]["blocked"]
        r,b=api.run(c,cfg,"restored-forecast")
        assert b["state"]=="completed"
        rejection=check(c,r,dict(T1b="松"))
        demo=call(c,"/studies/preview",sample())
        assert any(x["reason"]=="已揭示" for x in demo["spec"]["exposure"]["blocked"])
        api.save("recovery",dict(before=records,after=after,preview=preview,rejection=rejection,previous_score=demo["spec"]["exposure"]))
    with start(tmp/"normal",out/"normal.log") as c:
        c.init()
        cfg=dict(sample("ols"),stata=False,budget=10,analysis=dict(python=True,x="环境质量",y="就业"),
                 scenarios=[dict(kind="尺度",field="就业",value="2"),dict(kind="可行性",event="T2",other="松")])
        r,b=api.run(c,cfg,"normal")
        assert b["state"]=="completed"
        assert b["results"]["ols"]["slope"]=="89/161"
        logs={v["item"]:v["trace"] for v in b["log"]}
        for item,n,h in [("weights:0",12,"e36f09ba"),("scenario:1",10,"9e8d5e05")]:
            t=logs[item]
            assert t["input_count"]==16 and len(t["keys"])==n and t["sample"].startswith(h)
        bounds=b["results"]["weights:0"]["bounds"][0]
        assert (bounds["low"],bounds["high"])==("1/3","1/2")
        api.post(c,r,"validate",labels=dict(H1="海",H2="松"))
        path="/studies/"+r["project"]
        val=api.request(c,path)["records"][-1]["body"]
        assert (val["n"],val["hits"],val["unique_hits"],val["mean_size"],val["baseline_mean"])==(2,2,1,1.5,2)
        assert "非独立" in val["status"]
        api.save("score",val)
        (out/"normal.zip").write_bytes(base64.b64decode(api.request(c,path+"/bundle")["zip"]))
    for f in ("normal","blocked"):
        with (out/(f+"-replay.json")).open("wb") as log:
            subprocess.run([sys.executable,str(Path("tools/replay_study.py").resolve()),str(out/(f+".zip"))],
                           cwd=tmp,stdout=log,check=True)
    assert "metrics" not in json.loads((out/"blocked-replay.json").read_text("utf8"))
    for kind in ("archive","public"):
        d=parse(sample(kind))
        assert not d["constraints"] and not d["edges"] and not d["menus"]
