import csv
import json
import io
import pytest
from argoism.study_input import sample,parse,csv_text
from argoism.study_policy import score,contacts
from argoism.study_math import finite
from argoism.study_plan import calculate,registry,regression,analysis
from argoism.study_job import prove,proof_lock,lean_path


def example():
    cfg=sample()
    return cfg,list(csv.reader(io.StringIO(cfg["csv"])))


def test_review():
    for field in ["约束","来源","链接","位置","发布日","信息日"]:
        for v in ["未知",""," n/a ","—"]:
            cfg,rows=example()
            rows[4][rows[0].index(field)]=v
            cfg["csv"]=csv_text(rows)
            d=parse(cfg)
            result=calculate(cfg,d,"weights:0")
            assert d["excluded"][0]["row"]==5
            assert (result["bounds"][0]["low"],result["bounds"][0]["high"])==("1/3","1")
            if v=="未知":
                print(field,d["excluded"][0],result["bounds"][0])
    cfg,rows=example()
    rows[4][12]="未知"
    d=parse(dict(cfg,csv=csv_text(rows)))
    assert d["warnings"] and finite(d["edges"])["constant"]
    rows[4][12]="合成严格比较记录"
    d=parse(dict(cfg,csv=csv_text(rows)))
    assert {e["event"] for e in finite(d["edges"])["cycle"]}=={"T1","T2"}
    rows[4][8]="技术杉"
    with pytest.raises(ValueError,match="身份"):
        parse(dict(cfg,csv=csv_text(rows)))
    rows[4][7]="杉"
    assert finite(parse(dict(cfg,csv=csv_text(rows)))["edges"])["status"]=="相容"
    for r in rows[1:5]:
        r[10]="未知"
    d=parse(dict(cfg,csv=csv_text(rows)))
    assert "无有效比较" in finite(d["edges"])["status"]
    assert calculate(cfg,d,"weights:0")["prior_only"]


def test_duplicate():
    cfg,rows=example()
    dup=[["H1b",*r[1:]] for r in rows if r[0]=="H1"]
    with pytest.raises(ValueError,match="重复"):
        parse(dict(cfg,csv=csv_text(rows+dup)))
    dup[0][7:9]=["杉","技术杉"]
    for r in dup:
        r[16]="独立来源"
        r[21]="fixture:Independent"
    assert len(parse(dict(cfg,csv=csv_text(rows+dup)))["menus"])==3
    rows[5][10]="未知"
    d=parse(dict(cfg,csv=csv_text(rows)))
    assert list(d["menus"])==["H2"] and not set(d["contacts"]["H1"]["keys"]).intersection(d["allocation"])
    d=parse(cfg)
    pred=calculate(cfg,d,"weights:0")["predictions"]
    for label,hits in [("海",2),("松",1)]:
        a=score(pred,d["menus"],dict(H1=label,H2="海"))
        assert (a["hits"],a["unique_hits"],a["n"],a["mean_size"],a["baseline_mean"])==(hits,hits-1,2,1.5,2)
        print(json.dumps(a,ensure_ascii=False))


def test_plans():
    cfg,rows=example()
    for r in rows:
        if r[0]=="H2":
            r[15]="反事实"
    cfg.update(csv=csv_text(rows),scenarios=[dict(kind="尺度",field="就业",value="2"),
             dict(kind="可行性",event="T2",other="松")])
    d=parse(cfg)
    assert set(calculate(cfg,d,"weights:0")["counter"])=={"H2"} and "H2" not in d["menus"]
    assert calculate(cfg,d,"scenario:0")["bounds"][0]["low"]=="1/5"
    assert calculate(cfg,d,"scenario:1")["bounds"][0]["high"]=="1"
    cfg["goals"][1]["sign"]=-1
    cfg["scenarios"].append(dict(kind="成本",field="就业",value="3"))
    assert calculate(cfg,parse(cfg),"scenario:2")["constraints"][0]["delta"]==["2","3"]
    cfg=sample("ols")
    cfg["analysis"]=dict(python=True,x="环境质量",y="就业",sample="仅实选")
    d=parse(cfg)
    assert regression(d,analysis(cfg,d))["n"]==6
    for k in ("stop","rule","family"):
        with pytest.raises(ValueError,match="规则"):
            registry(dict(cfg,**{k:"任意规则"}),{})
    cfg=sample("theory")
    with pytest.raises(ValueError,match="依赖"):
        registry(dict(cfg,scope=["AF05"]),{})
    reg=registry(cfg,{})
    cfg["definitions"]["parameter"]="调整参数"
    after=registry(cfg,{})
    assert {x for x in reg["scope"] if reg["dependencies"][x]!=after["dependencies"][x]}=={"AF03","AF04","AF05"}
    if not lean_path():
        pytest.skip("Lean 子集未验证")
    proof=prove([],[],proof_lock(),theory_only=True,scope=["AF03","AF05"])
    assert proof["statements"]==["AF03","AF05"] and "theorem AF04" not in proof["source"]
    print(proof["log"])
