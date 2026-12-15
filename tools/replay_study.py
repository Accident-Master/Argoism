"""Offline numerical replay. Only the installed code executes, never scripts in a ZIP."""
from pathlib import Path
import sys,json,zipfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from argoism.core import sha,digest
from argoism.study_input import parse
from argoism.study_service import build_lock,environment
from argoism.study_plan import calculate,analysis,regression,registry
from argoism.study_policy import score,POLICY,check_partition
from argoism.study_trace import trace,support
from argoism.study_math import finite,holm


def check(condition, label):
    if not condition:
        raise ValueError("无法核对 "+label)


def replay(path):
    with zipfile.ZipFile(path) as z:
        files=json.loads(z.read("manifest.json"))
        check(len(files)+1==len(z.namelist()) and set(files)==set(z.namelist())-{"manifest.json"},"清单")
        for k,v in files.items():
            check(sha(z.read(k))==v,k)
        report=json.loads(z.read("研究记录.json"))
        spec=json.loads(z.read("复现输入.json"))
    check(spec.get("policy")==POLICY and build_lock()==spec["environment"]["code"] and
          all(spec["environment"][k]==v for k,v in environment().items()),"版本锁")
    revision=report["current"]
    plan=next(r for r in report["records"] if r["id"]==revision)
    check(plan["body"]["spec"]==spec,"输入修订")
    cfg=spec["config"]
    data=parse(cfg)
    events=check_partition(data,cfg.get("scenarios",[]))
    expected=sorted({k for e in data["menus"] for k in events[e]["keys"]})
    check(expected==spec["exposure"]["keys"],"留出身份")
    reg=registry(cfg,spec["binding"])
    ref=spec["registry"].get("reference")
    if ref:
        check(ref["revision"]==cfg["reference"] and ref["digest"]==reg["theory_digest"],"理论引用")
        reg["reference"]=ref
    keys=[[row[k] for k in spec["binding"].get("keys",["事件","方案"])] for row in data["rows"]]
    check(keys==spec["binding"].get("sample_keys",[]) and analysis(cfg,data)==spec["analysis"],"输入键与回归样本")
    check(data==spec["data"] and reg==spec["registry"],"原始表与映射")
    # Reproduce the Hub's canonical JSON serialization boundary, including menu order.
    data=json.loads(json.dumps(data,sort_keys=True))
    active=[r for r in report["records"] if r["body"].get("revision")==revision]
    attempts=[r for r in active if r["kind"]=="v1_attempt"]
    check(attempts,"无运行")
    run=attempts[-1]
    b=run["body"]
    out=dict(revision=revision,run=run["id"],state=b["state"],computed={},not_replayed=[])
    out["traces"]={}
    for log in b["log"]:
        name=log["item"]
        actual=trace(spec,name)
        check(actual==log["trace"] and actual["sample"]==log["sample"],"样本 "+name)
        if log["state"]=="succeeded":
            check(digest(b["results"][name])==log["hash"],"运行回执 "+name)
        out["traces"][name]=actual
    for c in [r["body"] for r in active if r["kind"]=="v1_claim"]:
        expected=support(run,[r["item"] for r in c["links"]])
        check(all(c[k]==v for k,v in expected.items()) and c["theory"]==reg["theory_digest"],"主张依据")
    for name,result in b["results"].items():
        if name.startswith(("weights:","scenario:")):
            actual=calculate(cfg,data,name)
        elif name=="finite":
            actual=finite(data["edges"])
        elif name=="ols":
            actual=regression(data,analysis(cfg,data))
        else:
            out["not_replayed"].append(name)
            continue
        check(actual==result,name)
        out["computed"][name]=actual
    if b.get("raw"):
        check(holm(b["raw"])==b["holm"],"Holm")
    for val in [r["body"] for r in active if r["kind"]=="v1_validation"]:
        check(not spec["exposure"]["blocked"] and val["samples"]==expected and val["policy"]==POLICY,"验证身份与规则")
        check(val["prediction"]==run["fingerprint"],"预测回执")
        labels={x["event"]:x["label"] for x in val["rows"]}
        metrics=score(out["computed"]["weights:0"]["predictions"],data["menus"],labels)
        check(all(val[k]==v for k,v in metrics.items()),"评分")
        out["metrics"]=metrics
    check(out["computed"] or (cfg.get("theory_only") and "theory" in out["not_replayed"]),"无已完成的数值模型")
    return out


if __name__=="__main__":
    print(json.dumps(replay(sys.argv[1]),ensure_ascii=False,indent=2))
