"""Hub-owned V1 projects. All durable state is in the existing revision ledger."""
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from time import monotonic

from argoism.auth import identity, owner, Actor
from argoism.core import Problem, audit, canonical, denied, digest, journal, now, sha, uid
from argoism.datasets import for_actor, load_snapshot, object_reference
from argoism.mixed_records import Records, unpack
from argoism.run_contracts import environment
from argoism.study_input import parse, number, csv_text
from argoism.study_trace import trace, support, findings
from argoism.study_plan import registry, analysis, scenario
from argoism.study_policy import POLICY, exposure, score
from argoism.study_job import proof_lock, THEOREMS
from argoism.study_math import holm

ROOT=Path(__file__).resolve().parent
ACTIVE={"queued","running","cancelling"}


def require(ok, message, status=409):
    if not ok:
        raise Problem(status,"STUDY_INVALID",message)


def build_lock():
    return digest({p.name:sha(p.read_bytes()) for p in [*ROOT.glob("study_*.py"),ROOT/"stata_analysis.py",ROOT/"stata.py"]})


def source(ledger,sql,actor,snapshot):
    ds, record, manifest=load_snapshot(sql,owner(actor),snapshot)
    from argoism.mixed_policy import linked
    from argoism.runs import assert_authority
    from argoism.research_lineage import verify_sources
    from argoism.format_service import load_data
    assert_authority(sql,snapshot)
    require(manifest.access_tier=="A0" and (manifest.schema_version==3 or
            ds["asset_type"]=="csv" and manifest.schema_version==1),"请选择含决策字段的 A0 CSV 或 D2 主库")
    require(not linked(sql,snapshot),"混合资料不可用于该入口")
    backend=for_actor(ledger,sql,actor)
    extra={}
    if manifest.schema_version==3:
        require(manifest.row_count<=2000,"请先派生不超过 2000 行的决策主库")
        verify_sources(ledger,sql,actor,manifest)
        table,meta=load_data(backend,manifest)
        for ref in manifest.input_snapshot_refs:
            require(not linked(sql,ref.snapshot_id),"不可转入混合上游")
        names=table.column_names
        raw=csv_text([names]+[[r[k] for k in names] for r in table.to_pylist()])
        extra=dict(recipe=json.loads(meta["script"]),lock=meta["lock"],lineage=[dict(x) for x in sql.execute(
            "SELECT * FROM lineage_edges WHERE snapshot_id=? ORDER BY field,source_snapshot_id,source_field,step,role",(snapshot,))])
    else:
        raw=backend.materialize_readonly(object_reference(manifest.files[0])).decode("utf-8-sig")
    return dict(snapshot=snapshot,dataset=ds["id"],dictionary=manifest.dictionary_hash,
                manifest=record["manifest_hash"],synthetic=manifest.synthetic,csv=raw,
                columns=[c.model_dump(mode="json") for c in manifest.columns],keys=manifest.key_fields,**extra)


def design(ledger,sql,actor,config):
    require(config["title"].strip() and type(config["synthetic"]) is bool,"请注明项目和资料属性")
    require(config["mode"] in ("探索","权威重跑") and all(config[k].strip() for k in ("family","stop","rule","group")),"核对研究模式和冻结规则")
    require(all(type(config[k]) is bool for k in ("lean","stata","seen")),"无效任务选项")
    require(type(config["seconds"]) is int and 1<=config["seconds"]<=300,"单项限时 1–300 秒")
    require(type(config["budget"]) is int and 1<=config["budget"]<=20,"预算为 1–20 项")
    require(len(config["csv"].encode())<=2000000,"超过 2 MB 试用范围")
    require(type(config.get("theory_only",False)) is bool and isinstance(config["errors"],list),"无效范围或误差表")
    data=parse(config)
    require(not set(config)-{"csv","title","group","theory","definitions","hypothesis","scope","certificate","lean","stata","synthetic","mode","analysis","scenarios","errors","seen","blind","budget","seconds","goals","family","rule","stop","snapshot","notes","theory_only","reference","checks"},"不支持的计划参数")
    sid=config.get("snapshot")
    binding=dict(snapshot="inline:"+digest(config["csv"]),dictionary=digest(config["goals"]))
    require(config["mode"]!="权威重跑" or sid,"权威重跑必须绑定资产当前快照")
    if sid:
        binding=source(ledger,sql,actor,sid)
        require(sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?",(binding["dataset"],)).fetchone()[0]==sid,"输入不是当前版本")
        require(binding.pop("csv")==config["csv"] and binding["synthetic"]==config["synthetic"],"输入不再匹配快照，请另存修订")
    require(config["synthetic"] or
            all(not r["链接"].startswith("fixture:") for r in data["rows"]),"演示数据不能转为真实数据")
    binding["sample_keys"]=[[row[k] for k in binding.get("keys",["事件","方案"])] for row in data["rows"]]
    theory=registry(config,binding)
    if config.get("reference"):
        ref=Records(sql,actor).get(config["reference"],"v1_project")
        original=ref["body"]["spec"].get("registry",{})
        require(original.get("theory_digest")==theory["theory_digest"],"引用的理论与定义已修改，请解除引用或恢复原文")
        theory["reference"]=dict(project=ref["stream"],revision=ref["id"],version=ref["version"],
                                 digest=original["theory_digest"],receipt=ref["fingerprint"])
    model=analysis(config,data)
    exposed=exposure(Records(sql,actor),data)
    errors=list(dict.fromkeys(["0"]+[str(number(v)) for v in config["errors"]]))
    require(min(map(number,errors))>=0,"误差不可为负")
    items=["weights:"+v for v in errors]+["finite","python"]
    require(len(config["scenarios"])<=16 and not (config.get("theory_only") and (model["python"] or config["scenarios"])),"无效情景范围")
    for i in range(len(config["scenarios"])):
        item=f"scenario:{i}"
        scenario(config,data,item)
        items.append(item)
    if model["python"]:
        items.append("ols")
    env=dict(**environment(),code=build_lock(),solver="rational-vertices/1")
    if config["lean"]:
        env["lean"]=proof_lock()
        items = ["theory"] if config.get("theory_only") else items+["lean"]
        if config.get("theory_only"):
            binding = dict(snapshot="无数据",dictionary="不适用")
    if config["stata"]:
        from argoism.stata_analysis import environment_lock
        env["stata"]=environment_lock(ledger)
        items.append("stata")
    require(len(items)<=config["budget"],"计划超预算")
    return dict(schema_version=1,policy=POLICY,registry=theory,analysis=model,exposure=exposed,config=config,data=data,binding=binding,environment=env,items=items,
                limits=dict(items=len(items),max_seconds=len(items)*config["seconds"]),
                tests=["stata_intercept","stata_slope"] if config["stata"] else [],
                theorems=THEOREMS, proof=("、".join(theory["scope"])+(" 与联合端点" if theory["certificate"] else " 数学范围")) if config["lean"] else "未启用，数学证明未验证")


def epoch(sql,who):
    return digest(sql.execute("SELECT owner_token_digest FROM principals WHERE id=?",(who,)).fetchone()[0])


def stale(ledger,sql,plan):
    spec=plan["body"]["spec"]
    b=spec["binding"]
    if b.get("dataset"):
        head=sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?",(b["dataset"],)).fetchone()
        if not head or head[0]!=b["snapshot"]:
            return "输入快照已更新"
        if b.get("lock"):
            from argoism.research_lineage import source_heads_current
            if not source_heads_current(sql,b["snapshot"]):
                return "主库上游已更新，请重新构建并批准主库"
    if spec.get("policy")!=POLICY:
        return "旧版规则与接触史需复核（有效菜单、日期、组合身份、单位），请新建修订"
    if spec["environment"]["code"]!=build_lock() or any(spec["environment"].get(k)!=v for k,v in environment().items()):
        return "代码或环境锁已变化"
    if "stata" in spec["environment"]:
        from argoism.stata import find_stata
        from argoism.study_job import file_hash
        try:
            exe = find_stata(ledger)[0]
            stat = exe.stat()
            if file_hash(exe,stat.st_size,stat.st_mtime_ns) != spec["environment"]["stata"]["binary_sha256"]:
                return "Stata 执行环境已变化"
        except (OSError, Problem) as exc:
            return str(exc)
    if "lean" in spec["environment"]:
        try:
            if proof_lock()!=spec["environment"]["lean"]:
                return "Lean 依赖变化"
        except (OSError, ValueError) as exc:
            return str(exc)
    return ""


def records(store,project):
    return [unpack(row) for row in store.sql.execute(
        """SELECT * FROM mixed_records WHERE owner_id=? AND kind LIKE 'v1_%'
           AND (stream=? OR stream LIKE ?) ORDER BY created_at,version""",
        (store.owner,project,project+":%"))]


def append(store,kind,stream,body):
    old=store.latest(kind,stream)
    return store.append(kind,body,stream,old and old["id"])


def bound_session(sql, principal, spec):
    snapshot = spec["binding"].get("dataset") and spec["binding"]["snapshot"]
    return sql.execute("""SELECT 1 FROM delegations d JOIN research_sessions s ON s.id=d.session_id
           JOIN principals a ON a.id=d.principal_id WHERE a.id=? AND d.revoked_at IS NULL AND a.state='active'
           AND s.state='active' AND d.expires_at>? AND (? IS NULL OR EXISTS (
           SELECT 1 FROM session_bindings b WHERE b.session_id=s.id AND b.revision=s.data_binding_revision
           AND b.snapshot_id=?))""",(principal,now(),snapshot,snapshot)).fetchone()


def allowed(store,p):
    a=store.actor
    if a.kind=="owner":
        return True
    grant=store.latest("v1_access",p+":"+a.id)
    plan=store.latest("v1_project",p)
    return bool("run" in a.scopes and grant and plan and grant["body"]["revision"]==plan["id"]
                and grant["body"]["epoch"]==epoch(store.sql,store.owner) and bound_session(store.sql,a.id,plan["body"]["spec"]))


def report(ledger,store,p):
    require(allowed(store,p),"没有项目授权",403)
    stream=records(store,p)
    projects=[r for r in stream if r["kind"]=="v1_project"]
    if not projects:
        raise denied(404)
    latest=projects[-1]
    obsolete=stale(ledger,store.sql,latest)
    if store.actor.kind!="owner":
        attempts=[r for r in stream if r["kind"]=="v1_attempt" and r["body"]["revision"]==latest["id"]]
        return dict(run=attempts[0]["id"] if attempts else None,title=latest["body"]["spec"]["config"]["title"],revision=latest["id"],
                    tasks=latest["body"]["spec"]["items"],stale=obsolete,
                    evidence=[dict(state=r["body"]["state"],id=r["id"],hash=r["fingerprint"],
                                   intervals=r["body"]["results"].get("weights:0",{}).get("bounds"))
                              for r in attempts[-1:]])
    for row in stream:
        if row["kind"]=="v1_access":
            row["body"].pop("epoch",None)
    approval=store.latest("v1_approval",p+":"+latest["id"])
    confirmed=bool(approval and approval["body"]["lock"]==digest([latest["id"],epoch(store.sql,store.owner)]))
    def deps(row):
        return row["body"]["spec"].get("registry",{}).get("dependencies",{})
    changed={r["id"]:[k for k,v in deps(r).items() if v["digest"]!=deps(latest).get(k,{}).get("digest")
                      or "Lean" in obsolete] for r in projects}
    return dict(records=stream,findings=findings(stream),changed_proofs=changed,stale=obsolete,project=p,current=latest["id"],confirmed=confirmed)


def validate(store,p,plan,labels,attempt):
    spec=plan["body"]["spec"]
    config=spec["config"]
    pred=attempt["body"]["results"].get("weights:0",{}).get("predictions",{})
    require(pred and set(labels)==set(pred)==set(spec["data"]["menus"]),"须一次性提交全部已冻结留出事件")
    seen=exposure(store,spec["data"])
    samples=set(seen["keys"])
    if seen["blocked"]:
        issue=seen["blocked"][0]
        raise Problem(409,"SAMPLE_OVERLAP","留出 "+"、".join(issue["holdout"])+" 与 "+issue["event"]+
                      " 重叠或需复核 · "+issue["reason"]+"（"+"、".join(issue["basis"])+"）。整批未计分，请核对历史修订 "+issue["revision"])
    metrics=score(pred,spec["data"]["menus"],labels)
    exposed=config["seen"] or seen["known"] or config["synthetic"]
    independent=not config["synthetic"] and not exposed and bool(config["blind"].strip())
    return dict(samples=sorted(samples),history=seen["history"],exposed=exposed,rule=config["rule"],policy=POLICY,
                predicted_at=attempt["created_at"],baseline="全菜单",prediction=attempt["fingerprint"],**metrics,
                status="留出评估，独立性依据须人工复核" if independent else "演示或已查看，非独立验证")


def command(ledger,header,key,p,cmd):
    action=cmd["action"]
    with ledger.connection(write=True) as sql:
        actor=identity(sql,header)
        store=Records(sql,actor)
        if action not in {"suggest","start"}:
            owner(actor)
        if p!="new":
            require(allowed(store,p),"无任务权限",403)
        else:
            owner(actor)
            require(action=="freeze","请先建项目")
        def run(op):
            latest=store.latest("v1_project",p)
            if action=="freeze":
                require((latest and latest["id"])==cmd.get("previous"),"版本不一致")
                require(p=="new" or latest,"项目不存在")
                spec=design(ledger,sql,actor,cmd["config"])
                require(cmd["expected"]==digest(spec),"预演内容或环境已变化")
                actual=uid() if p=="new" else p
                row=store.append("v1_project",dict(spec=spec),actual,cmd.get("previous"))
            else:
                require(latest and latest["id"]==cmd.get("revision"),"计划版本已失效")
                rev=latest["id"]
                stream=p+":"+rev
                spec=latest["body"]["spec"]
                info=dict(revision=rev)
                attempt=store.latest("v1_attempt",stream)
                if action not in {"cancel","access"}:
                    reason=stale(ledger,sql,latest)
                    require(not reason,reason)
                if action=="access":
                    principal=cmd["principal"]
                    require(type(cmd["enable"]) is bool,"请选择授权或撤销")
                    if cmd["enable"]:
                        require(bound_session(sql,principal,spec),"会话无效或未绑定项目快照")
                        require(sql.execute("""SELECT 1 FROM delegations WHERE principal_id=? AND delegator_id=?
                            AND revoked_at IS NULL AND expires_at>?""",(principal,actor.id,now())).fetchone(),"无有效委托")
                    row=append(store,"v1_access",p+":"+principal,dict(revision=rev if cmd["enable"] else None,
                                                                    epoch=epoch(sql,store.owner)))
                elif action=="suggest":
                    row=append(store,"v1_proposal",stream,dict(**info,note=cmd["note"][:1200]))
                elif action=="approve":
                    require(not attempt,"本冻结版已使用，请重新冻结计划")
                    require(cmd["expected"]==latest["fingerprint"],"须核对计划摘要")
                    row=append(store,"v1_approval",stream,dict(**info,lock=digest([rev,epoch(sql,store.owner)])))
                elif action=="start":
                    approval=store.latest("v1_approval",stream)
                    require(approval and approval["body"]["lock"]==digest([rev,epoch(sql,store.owner)]),"须由当前负责人批准",403)
                    require(not attempt and cmd.get("items")==spec["items"],"超预算或计划不一致")
                    row=append(store,"v1_attempt",stream,dict(**info,state="queued",results={},log=[],
                        training=[k for k,v in spec["data"]["allocation"].items() if v=="拟合"],
                        approval=approval["id"],requester=actor.id))
                elif action=="cancel":
                    require(attempt and attempt["body"]["state"] in ACTIVE,"任务已结束")
                    row=append(store,"v1_attempt",stream,dict(attempt["body"],state="cancelling"))
                elif action in {"validate","claim"}:
                    require(attempt and attempt["body"]["state"]=="completed","必要项未完成")
                    if action=="validate":
                        details=validate(store,p,latest,cmd["labels"],attempt)
                        row=append(store,"v1_validation",stream,dict(**info,**details))
                    else:
                        require(all(cmd.get(k,"").strip() for k in ("claim","against","scope")),"请写明主张、边界和反向证据")
                        row=append(store,"v1_claim",stream,dict(**info,statement=cmd["claim"],
                                   against=cmd["against"],scope=cmd["scope"],review="负责人记录，未经独立核实",
                                   **support(attempt,cmd.get("items",spec["items"])),
                                   theory=spec["registry"]["theory_digest"],unverified=cmd.get("unverified") or "待独立核实",
                                   acceptance="人工接纳" if cmd.get("accept") is True else "未接纳"))
                else:
                    raise denied()
            audit(sql,actor,"study."+action,row["id"],op,{"hash":row["fingerprint"]})
            return dict(id=row["id"],project=row["stream"].split(":")[0],fingerprint=row["fingerprint"])
        return journal(sql,actor.id,"study."+action,key,dict(project=p,body=cmd),run)


def actor_for(sql,who):
    row=sql.execute("SELECT namespace_id FROM principals WHERE id=? AND state='active'",(who,)).fetchone()
    if not row:
        raise denied()
    return Actor(who,"owner",row[0])


def pending(sql):
    return [unpack(r) for r in sql.execute("""SELECT * FROM mixed_records m WHERE kind='v1_attempt'
        AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.stream=m.stream AND n.kind=m.kind AND n.version>m.version)
        ORDER BY created_at""") if json.loads(r["body"])["state"] in ACTIVE]


def stopped(sql,store,task):
    project=task["stream"].split(":")[0]
    b=task["body"]
    if store.latest("v1_project",project)["id"]!=b["revision"]:
        return True
    if b["requester"]!=store.owner:
        grant=store.latest("v1_access",project+":"+b["requester"])
        if not grant or grant["body"]["revision"]!=b["revision"] or grant["body"]["epoch"]!=epoch(sql,store.owner):
            return True
        if not bound_session(sql,b["requester"],store.latest("v1_project",project)["body"]["spec"]):
            return True
    return store.latest("v1_attempt",task["stream"])["body"]["state"]=="cancelling"


def record(store,stream,body):
    row=append(store,"v1_attempt",stream,body)
    audit(store.sql,store.actor,"study."+body["state"],row["id"],uid(),{"hash":row["fingerprint"]})


def invoke(arg,seconds,cancel):
    import psutil
    with tempfile.TemporaryFile() as src, tempfile.TemporaryFile() as dst:
        src.write(canonical(arg).encode())
        src.seek(0)
        env={k:v for k,v in __import__("os").environ.items() if k.upper() in
             {"SYSTEMROOT","PATH","TMP","TEMP","WINDIR","USERPROFILE","ARGOISM_LEAN","LOCALAPPDATA","APPDATA","PROGRAMFILES"}}
        proc=subprocess.Popen([sys.executable,"-E","-X","utf8","-m","argoism.study_job"],
            cwd=ROOT.parent,env=env,stdin=src,stdout=dst,stderr=dst)
        end=monotonic()+seconds
        try:
            while proc.poll() is None:
                if cancel():
                    raise InterruptedError("取消或授权失效")
                if monotonic()>end:
                    raise TimeoutError("超过冻结单项时限")
                try:
                    proc.wait(.12)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if proc.poll() is None:
                try:
                    for child in psutil.Process(proc.pid).children(recursive=True):
                        try: child.kill()
                        except psutil.NoSuchProcess: pass
                except psutil.NoSuchProcess:
                    pass
                proc.kill()
                proc.wait()
        dst.seek(0)
        raw=dst.read(8000000)
        try:
            data=json.loads(raw)
        except ValueError:
            raise ValueError("执行无可核验输出 "+raw[-400:].decode("utf8","replace")) from None
        if proc.returncode or "error" in data:
            raise ValueError(data.get("error","适配器失败"))
        return data["result"]


def process(ledger,task,closing):
    b=task["body"]
    stream=task["stream"]
    with ledger.connection(write=True) as sql:
        actor=actor_for(sql,task["owner_id"])
        store=Records(sql,actor)
        from .intent63 import locked
        if locked(store):return
        plan=store.get(b["revision"],"v1_project")
        spec=plan["body"]["spec"]
        if stopped(sql,store,task):
            record(store,stream,dict(b,state="cancelled"))
            return
        msg=stale(ledger,sql,plan)
        if msg:
            record(store,stream,dict(b,state="failed",error=msg))
            return
        binding=spec["binding"]
        if binding.get("dataset"):
            ref=source(ledger,sql,actor,binding["snapshot"])
            require(ref["manifest"]==binding["manifest"] and ref["csv"]==spec["config"]["csv"],"执行输入已改变")
        b.update(state="running",started=now())
        record(store,stream,b)
    def cancel():
        if closing.is_set():
            return True
        with ledger.connection() as sql:
            return stopped(sql,Records(sql,actor),task)
    for name in spec["items"]:
        scope=trace(spec,name)
        log=dict(item=name,started=now(),run_id=uid(),code=spec["environment"]["code"],
                 sample=scope["sample"],trace=scope,
                 parameters=spec["analysis"] if name in ("ols","stata") else name)
        try:
            if cancel():
                raise InterruptedError("取消或授权失效")
            args=dict(spec=spec,item=name,primary=b["results"].get("weights:0"))
            if name=="stata":
                from argoism.stata import find_stata
                args["exe"]=str(find_stata(ledger)[0])
            output=invoke(args,spec["config"]["seconds"],cancel)
            log.update(state="succeeded",hash=digest(output))
            b["results"][name]=output
        except Exception as exc:
            log.update(state="timeout" if isinstance(exc,TimeoutError) else "cancelled" if isinstance(exc,InterruptedError) else "failed",error=str(exc))
        log["ended"]=now()
        b["log"].append(log)
        with ledger.connection(write=True) as sql:
            store=Records(sql,actor)
            if stopped(sql,store,task) or closing.is_set():
                record(store,stream,dict(b,state="interrupted" if closing.is_set() else "cancelled"))
                return
            reason=stale(ledger,sql,plan)
            if reason:
                record(store,stream,dict(b,state="failed",ended=now(),error=reason))
                return
            if name==spec["items"][-1]:
                b.update(state="completed" if all(x["state"]=="succeeded" for x in b["log"]) else "failed",ended=now())
                if "stata" in spec["items"]:
                    run=b["results"].get("stata")
                    raw={test:run["terms"][i]["p_value"] if run else None for i,test in enumerate(spec["tests"])}
                    b.update(raw=raw,holm=holm(raw))
            record(store,stream,b)


def start_worker(ledger):
    closing=threading.Event()
    with ledger.connection(write=True) as sql:
        for task in pending(sql):
            store=Records(sql,actor_for(sql,task["owner_id"]))
            record(store,task["stream"],dict(task["body"],state="interrupted",ended=now()))
    def loop():
        while not closing.wait(.35):
            with ledger.connection() as sql:
                tasks=pending(sql)
            if tasks:
                task=tasks[0]
                try:
                    process(ledger,task,closing)
                except Exception as exc:
                    with ledger.connection(write=True) as sql:
                        store=Records(sql,actor_for(sql,task["owner_id"]))
                        record(store,task["stream"],dict(task["body"],state="failed",error=str(exc)[:500]))
    thread=threading.Thread(target=loop,daemon=True,name="study-queue")
    thread.start()
    def stop():
        closing.set()
        thread.join(5)
    return stop
