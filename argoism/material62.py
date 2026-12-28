"""Authority stays with each original run. Only hash references enter the shared ledger."""
import base64
import json
import os
from pathlib import Path
import subprocess
import threading
from fastapi import APIRouter,Header,Request
from . import r6, r5_contracts as c, r5_pilot as pilot, r5_verify as verify
from .r6 import Records,owner,identity,actor_for,check,ev
from .core import canonical,digest,now,sha,Problem
from .r6_client import protect

router=APIRouter(prefix="/api/v1")
KIND="r62.paper"
KINDS={"pilot":c.PILOT_RUN_KIND,"study":r6.K}


def disclosure_guard(request:Request):
    # Keep the frozen estimator modules unchanged. Apply the same live permit to delegate summaries.
    if request.scope["endpoint"].__name__!="delegate_summary":return
    ledger=request.app.state.ledger
    rid=request.path_params["run_id"]
    with ledger.connection() as sql:
        d=c.resolve_r5_delegate(sql,request.headers.get("authorization"),rid,"summary")["body"]
        s=Records(sql,actor_for(sql,d["owner_id"]))
        rb=s.latest(c.PILOT_RUN_KIND,rid)["body"]
        pl=s.latest(c.PILOT_PLAN_KIND,rb["plan_id"])["body"]
        if pl["disclosure"].get("version")==2:
            check(rb["phase"]=="complete" and pl["disclosure"].get("delegate_summary") and
                  pilot.evaluate_owner_display(ledger,sql,s.owner,rb,pl)["results_readable"],"当前无受托汇总许可","DENIED")
            pilot._recheck_live_permission(ledger,s,pl)


def fixed(ledger,s,b):
    p=s.latest(c.PILOT_PLAN_KIND,b["plan_id"])["body"]
    policy=p["disclosure"]
    check(policy.get("materials") and b["phase"]=="complete" and
          pilot.evaluate_owner_display(ledger,s.sql,s.owner,b,p)["results_readable"],"材料权限或试验状态不可用","DENIED")
    check(not pilot._check_frozen_digests(p),"冻结程序有变化")
    check(pilot.result_valid(s.sql,s.owner,b,p),"研究摘要、运行回执或冻结记录不一致")
    pilot._recheck_live_permission(ledger,s,p)
    result=pilot.r3_coord._load_r2_detail_internal(ledger,s.owner,b["r2_run_id"])["results"]
    ref=json.loads((pilot._restricted_evidence_dir(ledger,b["id"])/"ref_payload.json").read_text("utf8"))
    st,py=result["Stata"],result["Python"]
    pf=p["preflight"]
    actual=verify.compare_three_way(st["payload"],py["payload"],ref,atol=verify.ATOL,rtol=verify.RTOL,
             min_clusters=30,code_literal_type=pf["code_literal_type"],allowed_projection=p["allowed_columns"])
    tw=b["three_way"]
    check(actual["three_way_match"] and len(actual["matrix"])==50 and
          digest(actual)==digest({k:v for k,v in tw.items() if k!="engines"}) and
          tw["sample"]["ascii_lf_key_sha256"]==pf["reference_key_sha256"],"样本或三路核验不一致")
    check(verify.payloads_match(tw,st,py,ref),"回执身份不符")
    sample=tw["sample"]
    rows={}
    for item in tw["matrix"]:
        rows.setdefault(item["variable"],{})[item["metric"]]=item["stata"]
    table=[[k,v["b"],v["se"],v["p"],v["lower"],v["upper"]] for k,v in rows.items()]
    t=dict(title="主回归与 95% 置信区间",unit="TFP_LP / 解释变量单位",
           heads=["变量","系数","标准误","p","下限","上限"],rows=table,
           points=[[x[0],x[1],x[4],x[5]] for x in table],
           note="企业聚类标准误，双侧检验，p < 0.05 为常用参考。三路比较使用原精度，未使用 Lean。")
    return policy,dict(id=b["id"],revision=1,mark="虚构演练" if b["batch_kind"]=="synthetic_practice" else "受控试验",
        snapshot=p["asset"]["snapshot_id"],plan=b["plan_id"],method="企业与年份双固定效应 · TFP_LP 与 ln数字化转型",sample=f'{min(sample["years"])}–{max(sample["years"])} 年，N = {sample["N"]}，企业簇 {sample["G"]}，自由度 {sample["df"]}。',
        flow=[f'原样本 {pf["rows"]}',f'缺失并集 {pf["missing_union"]}',f'完整 {sample["complete"]}',f'单例剔除 {sample["complete"]-sample["N"]}',f'估计 {sample["N"]}'],
        identities=p["identities"],spec=p["frozen_spec_digest"],matrix=tw["matrix"],tables=[t],statistics=tw,evidence=digest(tw))


def study(ledger,s,b):
    check(not b.get("intent") or b["phase"] not in r6.FINAL|{"planning"},"本研究已停止或等待新方案","DENIED")
    check(not r6.valid(s,b) and r6.r61.historical(s,b) and b.get("delivery",{}).get("materials"),
          "未授权材料","DENIED")
    r6.projection(ledger,s,b)
    r6.protect(b)
    d=ev.packet(b)
    proto=d.get("protocol") or {}
    check(not proto.get("require_proof") or ev.proof(s,b,proto)["verified"],"必要证明失效")
    check(not d["incomplete"] and d["tables"],"仅允许未完成审计")
    tables=[dict(title=t["title"],unit=t["unit"],note=t["note"],points=t["points"],
                 heads=["指标","估计"] if len(t["points"][0])==2 else ["指标","误拒率" if t.get("consistency") else "估计","下限","上限"],rows=t["points"]) for t in d["tables"]]
    evidence=dict(snapshot=d["snapshot"],input=d["input"],manifest=d["manifest"],selector=d["selector"],
                  signatures=b["signatures"],tables=d["tables"])
    return b["delivery"],dict(id=b["id"],revision=d["revision"],mark="虚构演练",method=d["target"]+" · "+d["assumptions"],
             sample="；".join(str(t["context"].get("样本","")) for t in d["tables"]),tables=tables,
             statistics=evidence,evidence=digest(evidence))


def collect(ledger,s,q):
    check(q["type"] in KINDS and not (ledger.root/"r4_restored.json").exists(),"还原或类型异常")
    rec=s.latest(KINDS[q["type"]],q["id"])
    check(rec,"无此研究")
    if q.get("op")=="auto":
        from .intent63 import locked
        b=rec["body"]
        check(not locked(s) and not b.get("suspended") and not b.get("paused"),"研究已暂停","PAUSED")
        if q.get("ticket"):
            from .paper_jobs import check_claim
            check_claim(s,b,q["ticket"])
        if b.get("intent"):check(b["phase"]=="active","当前研究未运行","PAUSED" if b["phase"]=="paused" else "BLOCKED")
    policy,data=(fixed if q["type"]=="pilot" else study)(ledger,s,rec["body"])
    data.update(renderer="paper62.1",schema="research.material.v1",kind=q["type"],status="draft",
                warnings=["未人工接纳","不能据此认定因果关系"],permission={"local":True,"export":policy["export"]})
    return policy,data


def options(o):
    check(isinstance(o,dict),"请核对排版")
    out=dict(title="研究简报",caption="",note="",digits=4,figureFirst=False)
    for k,v in o.items():
        check(k in out and type(v)==type(out[k]) and (not isinstance(v,str) or len(v)<=160),"格式无效")
        out[k]=v
    check(2<=out["digits"]<=8 and out["title"].strip(),"标题或精度无效")
    return out


def local_copy(root,raw):
    """Only unpack known, generated flat files into a fresh practice folder."""
    import io,re,tempfile,zipfile
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        names=z.namelist()
        check("report.docx" in names and all(re.fullmatch(
            r"report[.]docx|table-[0-9]+[.]csv|plot-[0-9]+[.](svg|json)|preview[.]html|"
            r"(evidence|manifest)[.]json|(README|SHA256SUMS)[.]txt",name) for name in names),
            "材料格式有变，请下载压缩包核对")
        root.mkdir(exist_ok=True)
        check(root.resolve().parent==root.parent.resolve(),"材料目录位置异常")
        folder=Path(tempfile.mkdtemp(prefix="Argoism-",dir=root))
        for name in names:
            with (folder/name).open("xb") as f:f.write(z.read(name))
        return folder


def produce(ledger,q,auth=None,oid=None,*,exports=None):
    stream=digest([q["type"],q["id"]])
    def context(sql):
        return Records(sql,owner(identity(sql,auth)) if auth else actor_for(sql,oid))
    def entries(sql,s):
        return [json.loads(x[0]) for x in sql.execute("SELECT body FROM mixed_records WHERE owner_id=? AND kind=? AND stream=? ORDER BY version DESC",(s.owner,KIND,stream))]
    with ledger.connection() as sql:
        s=context(sql)
        policy,data=collect(ledger,s,q)
        history=entries(sql,s)
        current=[x for x in history if x["binding"]==digest(data)]
        if q["op"]=="list":
            return dict(history=history,current=digest(data),export=policy["export"],mark=data["mark"],revision=data["revision"])
        if q["op"] in ("download","open_folder"):
            check(policy["export"],"未授权导出","DENIED")
            item=next((x for x in current if x["edition"]==q["edition"]),None)
            check(item,"旧版或未知稿件")
            row=sql.execute("SELECT blob FROM paper_blobs_v1 WHERE id=?",(item["sha"],)).fetchone()
            check(row,"副本缺少材料，请重新排版")
            raw=protect(row[0],False)
            check(sha(raw)==item["sha"],"稿件校验失败")
            if q["op"]=="open_folder":
                check(auth and exports and q["type"]=="study","仅支持本机练习工作区","DENIED")
                os.startfile(str(local_copy(exports,raw)))
                return dict(saved=True)
            return dict(data=base64.b64encode(raw).decode(),name="Argoism-"+str(item["edition"])+".zip")
        if oid and current:return
        check(oid or (q["op"]=="edit" and q.get("base")==len(history) and q.get("binding")==digest(data)),"稿件或研究版本变化")
        opts=options(q.get("options",{}))
    entry=dict(binding=digest(data),revision=data["revision"],edition=len(history)+1,
               options=opts,author="本机自动整理" if oid else "Owner",time=now())
    packet=canonical(dict(data,options=opts,edition=entry["edition"])).encode()
    check(len(packet)<6000000,"超出本机材料上限")
    exe=Path(os.environ.get("ARGO_RENDER_PY",""))
    check(exe.is_file(),"缺少出版环境")
    z=subprocess.run([str(exe),"-I",str(Path(__file__).with_name("paper62.py"))],input=packet,capture_output=True,timeout=60)
    check(z.returncode==0 and z.stdout.startswith(b"PK"),"渲染失败，请核对内容和环境")
    entry["sha"]=sha(z.stdout)
    blob=protect(z.stdout,True)
    with ledger.connection(write=True) as sql:
        s=context(sql)
        check((policy,data)==collect(ledger,s,q) and entries(sql,s)==history,"版本或权限发生变化")
        sql.execute("CREATE TABLE IF NOT EXISTS paper_blobs_v1(id TEXT PRIMARY KEY,blob BLOB NOT NULL)")
        sql.execute("INSERT OR IGNORE INTO paper_blobs_v1 VALUES(?,?)",(entry["sha"],blob))
        prev=s.latest(KIND,stream)
        s.append(KIND,entry,stream=stream,previous=prev and prev["id"])
        if oid and q.get("ticket"):
            from . import paper_jobs
            b=s.latest(r6.K,q["id"])["body"]
            job=paper_jobs.current(s,b)
            paper_jobs.save(s,b,job,"done",job["body"]["count"],edition=entry["edition"])
        return entry


@router.post("/materials")
def materials(q:dict,request:Request,authorization:str=Header("")):
    check(authorization,"需要本人登录","DENIED")
    try:
        return produce(request.app.state.ledger,q,authorization,exports=getattr(request.app.state,"practice_exports",None))
    except (KeyError,OSError,RuntimeError,ValueError,TypeError,subprocess.TimeoutExpired):
        raise Problem(409,"PAPER","无法核对材料，请确认回执、版本和本机环境")


def start(ledger,workspace=None):
    stop=threading.Event()
    def run():
        seen=set()
        while not stop.wait(2):
            with ledger.connection() as sql:
                pending=sql.execute("""SELECT owner_id,kind,stream,version,
                      json_extract(body,'$.intent.source') FROM mixed_records m
                    WHERE kind IN (?,?) AND NOT EXISTS (SELECT 1 FROM mixed_records n WHERE n.owner_id=m.owner_id
                    AND n.kind=m.kind AND n.stream=m.stream AND n.version>m.version)
                    AND (json_extract(body,'$.phase')='complete' OR json_extract(body,'$.delivery.materials')=1)""",
                    tuple(KINDS.values())).fetchall()
            for row in pending:
                if tuple(row) in seen or stop.is_set():continue
                if workspace and row[1]==c.PILOT_RUN_KIND:
                    from . import pilot_jobs
                    try:
                        if row[0]==workspace[0]:
                            pilot_jobs.process(ledger,row[0],row[2],workspace[1])
                    except Exception:
                        import logging
                        logging.exception("Pilot publication checkpoint")
                    continue
                if row[1]==r6.K and row[4]:
                    from . import paper_jobs
                    try:
                        paper_jobs.process(ledger,row[0],row[2])
                    except Exception:
                        import logging
                        logging.exception("Local publication queue")
                    continue
                seen.add(tuple(row))
                try:
                    produce(ledger,dict(type="pilot" if row[1]==c.PILOT_RUN_KIND else "study",id=row[2],op="auto"),oid=row[0])
                except Problem as exc:
                    # Global resume changes the workspace epoch, not the study version.
                    if exc.code=="PAUSED":seen.discard(tuple(row))
                except (KeyError,ValueError,RuntimeError,OSError,TypeError,subprocess.TimeoutExpired):
                    continue
    thread=threading.Thread(target=run,daemon=True)
    thread.start()
    def close():
        stop.set()
        thread.join(3)
    return close
