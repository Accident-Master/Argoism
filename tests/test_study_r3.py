import csv
import io
import pytest

from argoism.study_input import sample, parse, csv_text
from argoism.study_plan import calculate, registry
from argoism.study_policy import contacts, score


def table(kind="demo"):
    cfg=sample(kind)
    return cfg,list(csv.reader(io.StringIO(cfg["csv"])))


@pytest.mark.parametrize("part",["未知","N/A","  ","Ｎ／Ａ","风能"])
def test_member(part):
    c,r=table()
    r[4][7:9]=["杉","技术杉;"+part]
    r[4][12]="fixture:strict"
    r[5][7:9]=["桐","技术桐；"+part]
    c["csv"]=csv_text(r)
    d=parse(c)
    b=calculate(c,d,"weights:0")["bounds"][0]
    print(part,b,d["excluded"])
    assert b["low"]=="1/3"
    if part=="风能":
        assert b["high"]=="1/2" and d["edges"][-1]["strict"]
    else:
        assert b["high"]=="1" and d["excluded"][0]["row"]==5
        assert not any(e["strict"] for e in d["edges"]) and "H1" not in d["menus"]


@pytest.mark.parametrize("unit",["未知","", "N/A","无量纲"])
def test_unit(unit):
    cfg=sample()
    cfg["goals"][0]["unit"]=unit
    for fn in (parse,lambda x:registry(x,dict(snapshot="s",dictionary="d"))):
        if unit=="无量纲":
            assert fn(cfg)
        else:
            with pytest.raises(ValueError,match="单位"):
                fn(cfg)


def test_identity():
    c,r=table()
    extra=[["H1b",*row[1:]] for row in r if row[0]=="H1"]
    for i,row in enumerate(extra):
        row[4]="20240318"
        row[21]="fixture:another"
    with pytest.raises(ValueError,match="日期"):
        parse(dict(c,csv=csv_text(r+extra)))
    for row in extra:
        row[4]="2024-03-18"
        row[8]+="； "+row[8]
    with pytest.raises(ValueError,match="第 10 行.*重复"):
        parse(dict(c,csv=csv_text(r+extra)))
    for row in extra:
        row[8]="Ａ;"+row[8].split("；")[0]
    for row in r[5:7]:
        row[8]+="；a"
        row[7]+="甲"
    with pytest.raises(ValueError,match="重复"):
        parse(dict(c,csv=csv_text(r+extra)))
    extra[0][7:9]=["杉","技术杉"]
    extra[1][7]+="甲"
    for row in extra:
        row[21]="fixture:H1"
    assert len(parse(dict(c,csv=csv_text(r+extra)))["menus"])==3
    d=parse(c)
    old=[dict(row,事件="旧",日期="20240318",成员=row["成员"]+";"+row["成员"],链接="fixture:old")
         for row in d["rows"] if row["事件"]=="H1"]
    assert contacts(old)["旧"]["signature"]==d["contacts"]["H1"]["signature"]
    for label,hits in [("海",2),("松",1)]:
        a=score(calculate(c,d,"weights:0")["predictions"],d["menus"],dict(H1=label,H2="松"))
        print(a)
        assert (a["hits"],a["unique_hits"],a["n"],a["mean_size"],a["baseline_mean"])==(hits,hits-1,2,1.5,2)



def test_subset():
    from argoism.study_trace import trace
    c,r=table()
    extra=r[4].copy()
    extra[7:9]=["杉","技术杉"]
    for row in r:
        if row[0]=="H2":
            row[15]="反事实"
    c.update(csv=csv_text(r+[extra]),scenarios=[dict(kind="可行性",event="T2",other="松")])
    d=parse(c)
    spec=dict(data=d,config=c,binding=dict(sample_keys=[[row["事件"],row["方案"]] for row in d["rows"]]))
    out=trace(spec,"scenario:0")
    assert out["rows"]==[2,3,4,10] and out["pairs"][1]["other"]=="杉"
    assert len(out["holdout"])==len(out["counter"])==2
    print(out)


def test_pool_and_legacy():
    from argoism.study_policy import exposure
    c,r=table()
    for row in r[3:5]:
        row[1]="乙市"
    c.update(csv=csv_text(r))
    with pytest.raises(ValueError,match="可比"):
        parse(c)
    c["theory"]["pool"]="合成同级，统一计量规则"
    data=parse(c)
    assert len(data["constraints"])==2
    class Store:
        def history(self,kind):
            if kind=="v1_project":
                return [dict(id="p",body=dict(spec=dict(config=c,data=dict(rows=prior))))]
            return []
    prior=[dict(row,用途="登记",事件="历史",日期="2024-W12-1",链接="fixture:independent")
           for row in data["rows"] if row["事件"]=="H1"]
    assert not exposure(Store(),data)["known"]
    prior[0]["选择"]="是"
    assert exposure(Store(),data)["known"]
