"""Trace the planned rows of every adapter, separating prediction menus from fit."""
from fractions import Fraction
from argoism.core import digest
from argoism.study_plan import scenario


def trace(spec, item):
    data=spec["data"]
    cfg=spec["config"]
    keys=spec["binding"].get("sample_keys",[])
    proof=item in ("theory","lean")
    empirical=not proof or spec["registry"]["certificate"]
    result=dict(input_digest=digest(keys) if keys else "不适用",input_count=len(keys),
                propositions=spec["registry"]["scope"] if proof else [],
                pairs=[],events=[],rows=[],keys=[],sample="不适用",holdout=[],counter=[])
    if not empirical:
        return result
    if item in ("ols","stata"):
        indices=spec["analysis"]["indices"]
    else:
        if item.startswith("scenario:"):
            data=scenario(cfg,data,item)
        rows=data["edges" if item=="finite" else "constraints"]
        indices=sorted({i for r in rows for i in r["rows"]})
        result["pairs"]=[dict(event=r["event"],rows=r["rows"],chosen=r["chosen"],other=r["other"]) for r in rows]
        if item.startswith(("weights:","scenario:")):
            for name,field in (("holdout","menus"),("counter","counter")):
                result[name]=[dict(event=r["事件"],option=r["方案"],row=i,key=keys[i-2])
                              for i,r in enumerate(data["rows"],2) if r["事件"] in data[field]]
    selected=[keys[i-2] for i in indices]
    events=list(dict.fromkeys(data["rows"][i-2]["事件"] for i in indices))
    return dict(result,events=events,rows=indices,keys=selected,sample=digest(selected))


def support(attempt, items):
    logs=attempt["body"]["log"]
    if not isinstance(items,list) or not items or len(set(items))!=len(items):
        raise ValueError("请选择不重复的支持项")
    links=[r for r in logs if r["item"] in items and r["state"]=="succeeded"]
    if len(links)!=len(items):
        raise ValueError("支持项未完成或不属于本次运行")
    samples={r["item"]:r["sample"] for r in links}
    return dict(run=attempt["id"],support=attempt["fingerprint"],links=links,
                sample=links[0]["sample"] if len(links)==1 else samples,
                propositions=[k for r in links for k in r["trace"]["propositions"]])


def findings(records):
    """Include only the last receipt of each attempt. Keep failed items and null p values."""
    runs={r["body"]["revision"]:r for r in records if r["kind"]=="v1_attempt"}
    rows=[]
    for rev,r in runs.items():
        b=r["body"]
        def note(category,item,detail):
            rows.append(dict(revision=rev,run=r["id"],category=category,item=item,detail=detail))
        if b["state"] in ("failed","cancelled","interrupted"):
            note("未完成","计划",b.get("error") or b["state"])
        for log in b["log"]:
            if log["state"]!="succeeded":
                note("未完成",log["item"],log.get("error") or log["state"])
        for k,v in b["results"].items():
            if v.get("conflict") or v.get("cycle"):
                note("反向证据",k,v["status"])
        for name,p in b.get("holm",{}).items():
            if p is None:
                note("未完成",name,"缺失，保留检验族")
            elif Fraction(p)>=Fraction(1,20):
                note("未显著",name,f'原始 {b["raw"][name]} · Holm {p}（参考 0.05）')
    for r in records:
        b=r["body"]
        if r["kind"]=="v1_validation":
            for v in b["rows"]:
                if v.get("covered") is False:
                    rows.append(dict(revision=b["revision"],run=b["prediction"],category="反向证据",
                                     item=v["event"],detail="实选未覆盖 · "+v["label"]))
        if r["kind"]=="v1_claim":
            rows.append(dict(revision=b["revision"],run=b["run"],category="反向证据",
                             item="主张记录",detail=b["against"]))
    return rows

