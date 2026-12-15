import json
from fractions import Fraction as Q
import pytest
from argoism.study_input import parse, sample
from argoism.study_math import identify, finite, holm
from argoism.study_job import crosscheck, prove, proof_lock, check_log, lean_path


def benchmark(kind="demo"):
    data=parse(sample(kind))
    return identify(2,data["constraints"],data["menus"])


def test_known():
    r=benchmark()
    b=r["bounds"][0]
    assert (b["low"],b["high"])==("1/3","1/2")
    assert crosscheck(r["constraints"],r)["independent_bounds"]
    assert r["predictions"]["H1"]["robust"]=="海" and len(r["predictions"]["H2"]["possible"])==2
    assert benchmark("unknown")["bounds"][0]["high"]=="1"
    assert benchmark("public")["status"]=="无额外识别信息"
    assert {e["event"] for e in benchmark("conflict")["conflict"]}=={"T2","X"}
    print(json.dumps(r,ensure_ascii=False))


def test_graph():
    edges=[dict(event=str(i),chosen=a,other=b,strict=i==2) for i,(a,b) in enumerate(zip("ABC","BCA"))]
    assert {r["event"] for r in finite(edges)["cycle"]}=={"0","1","2"}
    edges[-1]["strict"]=False
    assert finite(edges)["constant"]
    assert holm({"a":"0.01","b":"0.04","c":None})=={"a":"3/100","b":"2/25","c":None}


def test_multi():
    rows=[dict(delta=x) for x in [[1,-1,0],[0,1,-1],[1,0,-2]]]
    for n in (3,4,5):
        data=[dict(delta=r["delta"]+[0]*(n-3)) for r in rows]
        w=[Q(1,2),Q(1,3),Q(1,6)]+[Q(0)]*(n-3)
        r=identify(n,data,{})
        prior=identify(n,data[:2],{})
        assert r==identify(n,data+data[:1],{}) | {"constraints":data}
        for i,(b,p) in enumerate(zip(r["bounds"],prior["bounds"])):
            assert Q(p["low"])<=Q(b["low"])<=w[i]<=Q(b["high"])<=Q(p["high"])
        assert crosscheck(data,r)
        assert all(sum(a*b for a,b in zip(w,x["delta"]))>=0 for x in data)
        assert all(w[0]>=w[1]>=w[2] and w[0]>=2*w[2] for w in [list(map(Q,v)) for v in r["vertices"]])
    tied=identify(2,[],{"event":{"a":["1","0"],"b":["1","0"]}})
    assert not tied["predictions"]["event"]["robust"]


def test_inputs():
    s=sample()
    s["goals"][0].update(sign=-1,scale="2")
    assert parse(s)["constraints"][0]["delta"]==["-1","-1"]
    for old,new in [("海,技术海,是","海,技术海,否"),("是,是","是,否"),("是,是","未知,是"),("否,是","是,是"),("T1,甲市","T1,乙市")]:
        cfg=sample()
        cfg["csv"]=cfg["csv"].replace(old,new)
        with pytest.raises(ValueError):parse(cfg)
    cfg=sample()
    cfg["csv"]+=cfg["csv"].splitlines()[1]
    with pytest.raises(ValueError):parse(cfg)
    for field in ["事后","2028-01-01"]:
        s=sample()
        s["csv"]=s["csv"].replace("预期" if field=="事后" else "2023-12-20",field)
        assert not parse(s)["constraints"]


def test_proof(monkeypatch,tmp_path):
    if not lean_path():
        pytest.skip("Lean 未验证")
    r=benchmark()
    lock=proof_lock()
    output=prove(r["constraints"],r["vertices"],lock)
    print(output["tool"],output["log"])
    with pytest.raises(ValueError):prove(r["constraints"],[["1","0"]],lock)
    with pytest.raises(ValueError):prove(r["constraints"],r["vertices"],dict(lock,dependencies={}))
    for text in ["","'AF01' depends on axioms: [sorryAx]","'AF01' depends on axioms: [extra]"]:
        with pytest.raises(ValueError):check_log(text,["AF01"])
    import argoism.study_job as job
    source=(job.HERE/"Choice.lean").read_text("utf8")
    monkeypatch.setattr(job,"HERE",tmp_path)
    for changed in [source.split("theorem AF03")[0],source.replace("theorem AF04","theorem Fake"),source+"\nexample : False := by sorry\n"]:
        (tmp_path/"Choice.lean").write_text(changed,"utf8",newline="\n")
        with pytest.raises(ValueError,match="声明"):proof_lock()
    monkeypatch.setenv("ARGOISM_LEAN","missing")
    with pytest.raises(ValueError):proof_lock()

def test_allocation():
    s=sample()
    assert [r.split(",")[7] for r in s["csv"].splitlines() if r.startswith(("H1","H2"))] not in (["海","松","松","海"],["松","海","海","松"])
    s["csv"]=s["csv"].replace("2024-03-18","2024-01-18")
    with pytest.raises(ValueError,match="重叠"):parse(s)
    s=sample()
    s["csv"]=s["csv"].replace("2024-03-18","2024-01-18").replace("H1,甲市,市级,自主比选,2024-01-18,一期,R1,海,技术海","H1,甲市,市级,自主比选,2024-01-18,一期,R1,海,技术新")
    with pytest.raises(ValueError,match="重叠"):parse(s)
    assert parse(sample("public"))["excluded"]
    assert parse(sample("firm"))["constraints"]

def test_worker_deadline():
    from argoism.study_service import invoke
    with pytest.raises(TimeoutError):
        invoke({},0.00001,lambda:False)
