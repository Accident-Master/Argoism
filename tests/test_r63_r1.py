"""A0 only. Compare actual programs, receipts and rendered files to independent expectations."""
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import statistics
import time
import xml.etree.ElementTree as ET
import zipfile
import pytest

from tests.test_r63 import fixture,invoke,register,f,r6
from argoism import material62 as paper, paper_jobs as jobs

X=list(range(1,13))
Y=[1,2,3,4,5,6,7,8,12,11,10,9]
RAW=("code,year,digital,tfp\n"+"".join(
    f"{i%4+1},{2018+i//4},{x},{y}\n" for i,(x,y) in enumerate(zip(X,Y)))).encode()
ALL="用我的企业面板研究数字化转型与生产率的关系，保留所有结果，生成 Word 和图表"
ONE="仅用2020年样本计算数字化与生产率的 Pearson 相关系数"
OTHER=["请计算数字化和生产率的 Spearman 秩相关系数","比较数字化和生产率的关系，控制年度和企业固定效应",
       "分企业计算数字化与生产率的关系","数字化与生产率和资本的相关系数","仅用2019至2020年样本计算数字化和生产率的关系",
       "计算数字化与生产率的关系，缺失值填零","数字化与生产率的关系，输出 Excel","仅用2022年样本计算数字化与生产率的关系"]


def wait(c,h,tid,predicate):
    for _ in range(135):
        a=invoke(c,h,"task",id=tid)
        if predicate(a):return a
        time.sleep(.16)
    raise AssertionError((a["stage"],a["spent"],a.get("error"),a.get("issues")))


def readback(raw,tid,expected,sample,name):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        manifest=json.loads(z.read("manifest.json"))
        assert manifest["study"]==tid
        for path,sha in manifest["files"].items():
            assert hashlib.sha256(z.read(path)).hexdigest()==sha
        data=json.loads(z.read("evidence.json"))
        table=data["statistics"]["tables"][0]
        assert sample in data["sample"] and sample in table["context"]["样本"]
        point=table["points"][0]
        assert point[1]==expected
        assert json.loads(z.read("plot-1.json"))["points"]==table["points"]
        svg=ET.fromstring(z.read("plot-1.svg"))
        assert format(expected,".6g") in list(svg.itertext())
        rows=list(csv.reader(io.StringIO(z.read("table-1.csv").decode("utf-8-sig"))))
        assert [float(x) for x in rows[1][2:]]==point[1:]
        doc=zipfile.ZipFile(io.BytesIO(z.read("report.docx")))
        xml=ET.fromstring(doc.read("word/document.xml"))
        assert sample in "".join(xml.itertext())
        cells=["".join(x.itertext()) for x in xml.findall(".//{*}tbl/{*}tr/{*}tc")]
        assert cells[-len(point):]==[point[0]]+[format(x,".4f") for x in point[1:]]
        if len(point)==2:
            assert "下限" not in cells and "上限" not in cells and "逐年" not in table["note"]
        print("MATCH",name,tid,sample,point,table["receipt"])
        if os.getenv("R1_EVIDENCE"):
            (Path(os.environ["R1_EVIDENCE"])/(name+".zip")).write_bytes(raw)


def download(c,h,tid,name,expected,sample):
    meta=invoke(c,h,"materials",id=tid)
    res=c.post("/api/v1/materials",headers=h,json=dict(op="download",type="study",id=tid,edition=meta["edition"]))
    assert res.status_code==200
    raw=base64.b64decode(res.json()["data"])
    assert hashlib.sha256(raw).hexdigest()==meta["sha"]
    readback(raw,tid,expected,sample,name)


def test_semantics(tmp_path):
    with fixture._make_env(tmp_path) as (ledger,c,t,oid,_):
        h=fixture._hdr(t)
        src=register(c,h,RAW,"scope.csv")
        stop=paper.start(ledger)
        try:
            def submit(goal):
                return invoke(c,h,"submit",source=src["id"],key=goal,goal=goal)["id"]
            assert f.plan(ALL,["code","year","digital","tfp","tfp_lp"]) is None
            rejects=[submit(g) for g in OTHER]
            for goal,label,estimate,sample in [(ONE,"single",statistics.correlation(X[-4:],Y[-4:]),"2020 年 · N=4"),
                    (ALL,"all",statistics.correlation(X,Y),"N=12"),
                    (ONE.replace("2020","2019"),"other-year",1.0,"2019 年 · N=4")]:
                tid=submit(goal)
                a=wait(c,h,tid,lambda d:d["materials"] or d["waiting"] or d["planning"])
                assert a["finished"] and a["spent"]==3 and a["materials"],(a["stage"],a.get("issues"))
                assert len({s["receipt"] for s in a["state"].values()})==3
                assert invoke(c,h,"results",id=tid)["tables"][0]["points"][0][1]==estimate
                download(c,h,tid,label,estimate,sample)
            for tid in rejects:
                a=invoke(c,h,"task",id=tid)
                assert a["planning"] and a["reason"] and not a["state"] and not a["spent"] and not a["materials"]
                invoke(c,h,"results",True,id=tid)
                invoke(c,h,"materials",True,id=tid)
            print("PASS",len(rejects),"unsupported or ambiguous targets, zero cost, no artifacts")
        finally:stop()


def test_render_recovery(tmp_path,monkeypatch):
    with fixture._make_env(tmp_path) as (ledger,c,t,oid,_):
        h=fixture._hdr(t)
        src=register(c,h,RAW,"render.csv")
        code="""import csv,json
x=[int(r['digital']) for r in csv.DictReader(open('../input.csv'))]
print(json.dumps(dict(table=dict(title='Mean',sample='N='+str(len(x)),unit='Index',note='Observed range',
rows=[dict(label='Mean',estimate=sum(x)/len(x),low=min(x),high=max(x))]))))"""
        def submit(key):
            tid=invoke(c,h,"submit",key=key,goal="均值",source=src["id"],nodes=[f.node("x","均值",code)])["id"]
            return tid,wait(c,h,tid,lambda x:x["finished"])
        original=paper.subprocess.run
        counts={}
        def inject(args,*a,**kw):
            if not isinstance(args,list) or not any(str(k).endswith("paper62.py") for k in args):
                return original(args,*a,**kw)
            task=json.loads(kw["input"])["id"]
            n=counts[task]=counts.get(task,0)+1
            if task==temp and n==1 or task==persistent and n<=jobs.LIMIT:
                print("INJECT OSError",task,n,flush=True)
                raise OSError("synthetic temporary failure")
            value=original(args,*a,**kw)
            if task==persistent and n==jobs.LIMIT+1:
                # Real render finished, inject a pause before publication commits.
                current=invoke(c,h,"task",id=task)
                invoke(c,h,"pause_one",id=task,version=current["version"])
            if task==late:
                assert c.post("/api/v1/grants/"+src["grant"]+"/revoke",headers=fixture._hdr(t,"revoke-r1")).is_success
            return value
        temp,a=submit("temp")
        persistent,b=submit("persistent")
        late=None
        monkeypatch.setattr(paper.subprocess,"run",inject)
        stop=paper.start(ledger)
        try:
            ok=wait(c,h,temp,lambda d:d["materials"])
            assert counts[temp]==2 and ok["state"]==a["state"] and ok["spent"]==1
            download(c,h,temp,"transient",6.5,"N=12")
            failed=wait(c,h,persistent,lambda d:d["publication"]=="failed")
            assert failed["stage"]=="排版失败" and failed["error"] and failed["retry_ticket"]
            note=invoke(c,h,"comment",id=persistent,version=failed["version"],note="不重新出稿")
            time.sleep(2.3)
            assert counts[persistent]==jobs.LIMIT
            retry=dict(id=persistent,version=note["version"],ticket=failed["retry_ticket"])
            for _ in range(2):invoke(c,h,"retry_materials",**retry)
            held=wait(c,h,persistent,lambda d:d["can_resume"])
            assert not held["materials"] and held["spent"]==1
            invoke(c,h,"resume_one",id=persistent,version=held["version"])
            result=wait(c,h,persistent,lambda d:d["materials"])
            assert counts[persistent]==jobs.LIMIT+2 and b["state"]==result["state"] and result["spent"]==1
            assert invoke(c,h,"materials",id=persistent)["edition"]==1
            download(c,h,persistent,"recovered",6.5,"N=12")
            invoke(c,h,"comment",id=persistent,version=result["version"],note="完成以后")
            print("PASS bounded retry, duplicate command, comments and pause mid-render",counts)
            stop()
            late,_=submit("late")
            jobs.process(ledger,oid,late)
            assert counts[late]==1 and invoke(c,h,"task",id=late)["blocked"]
            with ledger.connection() as db:
                s=f.Records(db,f.actor_for(db,oid))
                assert not s.latest(paper.KIND,f.digest(["study",late]))
            assert counts[persistent]==jobs.LIMIT+2
            print("PASS revoked after real render, no late publication")
        finally:stop()


def test_interrupted_render_under_individual_pause(tmp_path):
    with fixture._make_env(tmp_path) as (ledger,c,t,oid,_):
        h=fixture._hdr(t)
        src=register(c,h,RAW,"interrupt.csv")
        code="""import csv,json
x=[int(r['digital']) for r in csv.DictReader(open('../input.csv'))]
print(json.dumps(dict(table=dict(title='Total',sample='N='+str(len(x)),unit='Index',note='Total only',
shape='point',rows=[dict(label='Total',estimate=sum(x))]))))"""
        tid=invoke(c,h,"submit",key="total",goal="总和",source=src["id"],nodes=[f.node("x","总和",code)])["id"]
        a=wait(c,h,tid,lambda d:d["finished"])
        # Separate the lease from the real receipt. No wall clock or user process is changed.
        with ledger.connection(write=True) as db:
            s=f.Records(db,f.actor_for(db,oid))
            b=s.latest(r6.K,tid)["body"]
            job=jobs.save(s,b,None,"running",1,fence=jobs.fence(s,b),until=f.now(-1))
        with ledger.connection() as db:
            s=f.Records(db,f.actor_for(db,oid))
            with pytest.raises(f.Problem):jobs.check_claim(s,b,job["id"])
        held=invoke(c,h,"pause_one",id=tid,version=a["version"])
        assert held["can_resume"] and not held["running"]
        jobs.process(ledger,oid,tid)
        invoke(c,h,"materials",True,id=tid)
        invoke(c,h,"resume_one",id=tid,version=held["version"])
        jobs.process(ledger,oid,tid)
        jobs.process(ledger,oid,tid)
        result=invoke(c,h,"task",id=tid)
        assert result["materials"] and result["spent"]==1 and a["state"]==result["state"]
        assert invoke(c,h,"materials",id=tid)["edition"]==1
        download(c,h,tid,"interrupted",78,"N=12")
        print("PASS injected expired publication lease, pause released by owner, no repeat or duplicate paper")
