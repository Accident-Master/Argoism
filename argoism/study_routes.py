import base64
import csv
from io import BytesIO
import re
from argoism.study_report import append_report
from zipfile import ZipFile, ZIP_DEFLATED

from fastapi import APIRouter, Request

from argoism.auth import identity,owner
from argoism.core import Problem, canonical, digest, sha
from argoism.dataset_routes import Authorization,Key
from argoism.mixed_records import Records
from argoism.study_input import sample, csv_text, FIELDS
from argoism.study_service import command, design, report, source

router=APIRouter(prefix="/api/v1/studies")


def checked(func,*args):
    try:
        return func(*args)
    except (OSError,ValueError,TypeError,AttributeError,KeyError,csv.Error,IndexError) as e:
        raise Problem(422,"STUDY_INVALID","请核对字段和数值 · "+str(e)[:250]) from None


@router.get("")
def projects(request: Request, authorization: Authorization=None):
    with request.app.state.ledger.connection() as sql:
        store=Records(sql,owner(identity(sql,authorization)))
        masters=[dict(r) for r in sql.execute("""SELECT d.name,h.snapshot_id,s.version FROM datasets d
                   JOIN dataset_heads h ON h.dataset_id=d.id JOIN dataset_snapshots s ON s.id=h.snapshot_id
                   WHERE d.owner_id=? AND json_extract(s.manifest_json,'$.schema_version')=3
                   AND NOT EXISTS(SELECT 1 FROM mixed_outputs m WHERE m.snapshot_id=s.id)
                   ORDER BY d.name""",(store.owner,))]
        refs=[]
        for r in store.history("v1_project"):
            spec=r["body"]["spec"]
            if "registry" in spec:
                refs.append(dict(revision=r["id"],version=r["version"],project=r["stream"],
                    title=spec["config"]["title"],theory=spec["config"]["theory"],definitions=spec["config"]["definitions"],
                    digest=spec["registry"]["theory_digest"]))
        return dict(masters=masters,references=refs,projects=[dict(id=r["stream"],version=r["version"],title=r["body"]["spec"]["config"]["title"])
                              for r in store.heads("v1_project")],
                    templates={k:sample(k) for k in ["demo","unknown","conflict","public","firm","ols","theory","archive"]})


@router.get("/source/{snapshot}")
def from_asset(snapshot:str, request:Request, authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        return source(ledger,sql,owner(identity(sql,authorization)),snapshot)


@router.post("/preview")
def preview(body:dict, request:Request, authorization:Authorization=None):
    ledger=request.app.state.ledger
    with ledger.connection() as sql:
        spec=checked(design,ledger,sql,owner(identity(sql,authorization)),body)
        return dict(spec=spec,expected=digest(spec))


@router.get("/{project}")
def read(project:str,request:Request, authorization:Authorization=None):
    with request.app.state.ledger.connection() as sql:
        return report(request.app.state.ledger,Records(sql,identity(sql,authorization)),project)


@router.post("/{project}")
def write(project:str,body:dict,key:Key,request:Request, authorization:Authorization=None):
    return checked(command,request.app.state.ledger,authorization,key,project,body)


def bundle(payload):
    rows=payload["records"]
    plan=next(r for r in rows if r["id"]==payload["current"])
    spec=plan["body"]["spec"]
    cfg=spec["config"]
    data=spec["data"]
    active=[r for r in rows if r["body"].get("revision")==plan["id"]]
    runs=[r for r in active if r["kind"]=="v1_attempt"]
    run=runs[-1] if runs else {}
    body=run.get("body",{})
    result=body.get("results",{})
    proof=result.get("lean",result.get("theory",{}))
    validation=[r["body"] for r in active if r["kind"]=="v1_validation"]
    files={}
    def table(name,records,columns):
        def safe(x):
            s=canonical(x) if isinstance(x,(list,dict)) else str(x)
            if s.lstrip().startswith(("=","-","+","@")) and not re.fullmatch("-?[0-9]+([./][0-9]+)?",s):
                return "'"+s
            return s
        files[name+".csv"]="\ufeff"+csv_text([columns]+[[safe(r.get(k,"")) for k in columns] for r in records])
    table("事件与来源",data["rows"],list(data["rows"][0]) if data["rows"] else FIELDS)
    table("中文排除表",[{"事件":r["event"],"方案":r["option"],"行号":r["row"],"排除理由":r["reason"]} for r in data["excluded"]],["事件","方案","行号","排除理由"])
    table("排除记录",data["excluded"],["event","option","row","reason"])
    reg=spec.get("registry",{})
    table("目标映射",reg.get("mapping",cfg["goals"]),["symbol","field","unit","sign","scale","variable","definition","measurement","time","dictionary"])
    table("提示",data.get("warnings",[]),["event","row","reason"])
    table("接触记录",spec.get("exposure",{}).get("history",[]),["event","revision","holdout","basis","reason"])
    table("实际样本",[dict(log["trace"],item=log["item"],run=log["run_id"],state=log["state"])
          for log in body.get("log",[]) if "trace" in log],
          ["run","item","state","input_digest","input_count","sample","events","pairs","rows","keys","holdout","counter","propositions"])
    table("依据核对",[dict(reg.get("checks",{}),revision=plan["id"],mapping=reg.get("mapping_digest"),
          reference=reg.get("reference"),pool=cfg["theory"].get("pool"))],
          ["revision","reference","mapping","authority","pool","budget","unit","source","state"])
    table("跨修订检索",payload.get("findings",[]),["revision","run","category","item","detail"])
    table("运行索引",body.get("log",[]),["run_id","item","parameters","sample","code","state","started","ended","error","hash"])
    table("情景设定",[dict(row,item=f"scenario:{i}") for i,row in enumerate(cfg.get("scenarios",[]))],["item","kind","field","value","event","other"])
    table("命题与证明",[dict(id=k,scope=v,dependencies=reg.get("dependencies",{}).get(k,{}),status="历史通过，依赖已变化" if k in payload.get("invalid_proofs",[]) and k in proof.get("statements",[]) else "历史通过" if payload["stale"] and k in proof.get("statements",[]) else
           "已证明" if k in proof.get("statements",[]) else "未选" if k not in reg.get("scope",[]) else "无通过回执" if cfg["lean"] else "未启用",
           source=spec["environment"].get("lean",{}).get("source","")) for k,v in spec.get("theorems",{}).items()],
           ["id","scope","status","dependencies","source"])
    table("主张与依据",[dict(r["body"],record=r["id"],expiry=payload["stale"] or "当前") for r in active if r["kind"]=="v1_claim"],
          ["record","revision","run","statement","scope","sample","support","links","propositions","theory","expiry","against","unverified","review","acceptance"])
    table("检验族",[dict(test=k,family=cfg["family"],raw=body.get("raw",{}).get(k),holm=body.get("holm",{}).get(k))
            for k in spec.get("tests",[])],["test","family","raw","holm"])
    table("约束",data["constraints"],["event","chosen","other","delta","rows","sources"])
    table("验证",validation[0]["rows"] if validation else [],["event","label","covered","unique_correct","size","ambiguous","baseline_size","baseline_covered"])
    table("有限比较",data["edges"],["event","chosen","other","strict","basis","rows","sources"])
    table("情景状态",[dict(item=k,status=v["status"],tolerance=v["tolerance"],run=run["id"])
         for k,v in result.items() if k.startswith(("weights:","scenario:"))],["item","status","tolerance","run"])
    table("尝试",[dict(r["body"],record=r["id"]) for r in rows if r["kind"]=="v1_attempt"],
          ["record","revision","state","started","ended","log","error","raw","holm"])
    values,conflicts,pred=[],[],[]
    for item,res in result.items():
        if not item.startswith(("weights:","scenario:")):
            continue
        for g,b in zip(cfg["goals"],res["bounds"]):
            values.append(dict(item=item,field=g["field"],run=run["id"],**b))
        conflicts.extend(dict(e,item=item) for e in res.get("conflict",[]))
        pred.extend(dict(event=e,item=item,purpose=purpose,**x) for purpose,group in [("留出","predictions"),("反事实","counter")] for e,x in res.get(group,{}).items())
    conflicts.extend(dict(e,item="finite") for e in result.get("finite",{}).get("cycle",[]))
    table("权重结果中文表",[dict(情景=r["item"],目标=r["field"],下界=r["low"],上界=r["high"],下端见证=r["left"],上端见证=r["right"],运行=r["run"]) for r in values],["情景","目标","下界","上界","下端见证","上端见证","运行"])
    table("权重与敏感性",values,["item","field","low","high","left","right","run"])
    table("冲突与反例",conflicts,["item","event","chosen","other","delta","rows","sources","basis"])
    table("预测",pred,["item","purpose","event","possible","robust","differences"])
    if proof:
        files["Proof.lean"]=proof["source"]
        files["Proof.log"]=proof["log"]
    files["研究记录.json"]=canonical(payload)
    files["复现输入.json"]=canonical(spec)
    files["方法与边界.md"]=f"""# {cfg['title']}

{'虚构演示，不能用于实证' if cfg['synthetic'] else '公开资料，须独立核查真实选择权与来源'}。{cfg['mode']}。项目修订 {plan['id']}，运行 {run.get('id','未运行')}，状态 {body.get('state','未运行')}。{payload['stale']}
研究命题 {cfg['theory']['proposition']}。适用边界 {cfg['theory']['boundary']}。仅核对命题表内固定数学范围与启用的端点，不证明用户文字、可行集或事前假设。纯理论任务不运行数据模型。
输入 {spec['binding']['snapshot']}，字典 {spec['binding']['dictionary']}。

按目标方向乘原值再除以尺度。仅将明确可行的事前方案与单个实选比较，允许并列。非负权重和为一，已选减替代的加权值不小于负误差。精确枚举，区间只给边际，联合解见端点与约束。冲突保留在表内。有限排序独立检验，严格边须有证据。无推断依据的约束不计算显著性。
主模型 {result.get('weights:0',{}).get('status','未完成')}。证明 {proof.get('status',spec['proof']+'，无通过回执')}。验证 {validation[0]['status'] if validation else '未验证'}。冻结仅表明库内顺序。表内原始事件行可按来源定位，旧修订不自动支持新主张。
"""
    append_report(files,plan,body,validation,payload["stale"])
    files["manifest.json"]=canonical({k:sha(v.encode()) for k,v in files.items()})
    buf=BytesIO()
    with ZipFile(buf,"w",ZIP_DEFLATED) as z:
        for name,text in files.items():
            z.writestr(name,text.encode())
    return dict(zip=base64.b64encode(buf.getvalue()).decode())


@router.get("/{project}/bundle")
def export(project:str,request:Request,authorization:Authorization=None,revision:str|None=None):
    with request.app.state.ledger.connection() as sql:
        ledger=request.app.state.ledger
        store=Records(sql,owner(identity(sql,authorization)))
        payload=report(ledger,store,project)
        if revision and revision!=payload["current"]:
            selected=store.get(revision,"v1_project")
            if selected["stream"]!=project:
                raise Problem(404,"STUDY_INVALID","修订不属于该项目")
            from argoism.study_service import stale
            reason=stale(ledger,sql,selected)
            payload.update(current=revision,findings=[f for f in payload["findings"] if f["revision"]==revision],stale="历史修订，仅供追溯。"+reason,
                           records=[r for r in payload["records"] if r["id"]==revision or r["body"].get("revision")==revision])
        payload["invalid_proofs"]=payload.pop("changed_proofs",{}).get(payload["current"],[])
        return bundle(payload)
