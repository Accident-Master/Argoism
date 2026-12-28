"""Column identity in offline Pearson plans. Only freshly generated A0 data."""
import ast
import base64
import hashlib
import io
import json
import math
import statistics
import zipfile

from tests.test_r63_r1 import f, fixture, invoke, paper, r6, readback, register, wait

LEVEL="数字化转型"
LOG="ln数字化转型"
X=[1,2,4,128]
Y=[10,1,1,5]
VALUES={LEVEL:X, LOG:list(map(math.log,X))}


def goal(name):
    return f"仅用2020年样本计算{name}与生产率的 Pearson 相关系数"


def panel(*cols):
    rows=zip(*(VALUES[col] for col in cols),Y)
    return (",".join(["code","year",*cols,"tfp"])+"\n"+
            "".join(f"{i},2020,"+",".join(map(str,row))+"\n" for i,row in enumerate(rows,1))).encode()


def test_column_identity(tmp_path):
    keys=["code","year"]
    assert f.plan(goal(LOG),keys+[LEVEL,"tfp"]) is None
    assert f.plan(goal(LEVEL),keys+[LOG,"tfp"]) is None
    assert f.specification(goal(LEVEL),keys+[LEVEL,"digital","tfp"])["columns"]==[LEVEL,"tfp"]
    assert f.specification(goal("数字化"),keys+[LEVEL,"digital","tfp"]) is None
    assert f.specification(goal("数字化"),keys+["digital",LOG,"tfp"])["columns"]==["digital","tfp"]
    with fixture._make_env(tmp_path) as (ledger,c,t,oid,_):
        h=fixture._hdr(t)
        levels=register(c,h,panel(LEVEL),"levels.csv")
        logs=register(c,h,panel(LOG),"logs.csv")
        both=register(c,h,panel(LEVEL,LOG),"both.csv")
        text=register(c,h,panel(LEVEL,LOG).replace(b",0.0,",b",invalid,"),"text.csv")
        stop=paper.start(ledger)

        def submit(src,name):
            return invoke(c,h,"submit",goal=goal(name),source=src["id"],key=src["name"]+name)["id"]

        def history(tid):
            with ledger.connection() as db:
                store=f.Records(db,f.actor_for(db,oid))
                b=store.latest(r6.K,tid)["body"]
                entries=[e["id"] for e in store.history(paper.KIND) if e["stream"]==f.digest(["study",tid])]
                return b["attempts"],entries

        def blocked(tid,name,prior=([],[])):
            a=invoke(c,h,"task",id=tid)
            assert a["id"]==tid and a["goal"]==goal(name) and a["planning"] and "列" in a["reason"]
            assert not (a["finished"] or a["materials"] or a["state"] or a["plan"])
            assert a["spent"]==len(prior[0]) and history(tid)==prior
            for op in ("results","materials"):invoke(c,h,op,True,id=tid)
            for op in ("list","download"):
                resp=c.post("/api/v1/materials",headers=h,json=dict(type="study",id=tid,op=op,edition=1))
                assert resp.status_code in (403,409)
            status=c.post("/api/v1/r6",headers=h,json=dict(schema=r6.VERSION,id=tid,op="status")).json()
            assert not status["attempts"] and not status.get("export_mode")
            print("WAIT",tid,name,a["reason"],"spent",a["spent"],"prior papers",len(prior[1]))

        def completed(src,name,tag):
            tid=submit(src,name)
            a=wait(c,h,tid,lambda x:x["materials"] or x["planning"] or x["waiting"] or x["error"])
            assert a["finished"] and a["materials"] and a["spent"]==3,(a["stage"],a.get("issues"))
            nodes=a["plan"]["nodes"]
            assert set(nodes)=={"sample","association","verify"}
            for node in nodes.values():
                tree=ast.parse(node["source"])
                pairs=[ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign)
                       and ast.unparse(n.targets[0])=="(x, y)"]
                assert pairs==[[name,"tfp"]]
                assert not any(isinstance(n,ast.Attribute) and n.attr.startswith("log") for n in ast.walk(tree))
            attempts,entries=history(tid)
            assert len(entries)==1 and len({v["receipt"] for v in attempts})==3
            for v in attempts:
                assert v["program"]==f.digest(nodes[v["node"]]["source"])
            result=invoke(c,h,"results",id=tid)["tables"][0]
            assert result["context"]["样本"]=="2020 年 · N=4"
            assert result["title"]==f"2020 年 · {name} 与 tfp"
            label,value=result["points"][0]
            expected=statistics.correlation(VALUES[name],Y)
            assert label==f"r({name},tfp)" and math.isclose(value,expected,rel_tol=0,abs_tol=1e-12)
            assert result["rows"]==[dict(label=label,estimate=value)]
            meta=invoke(c,h,"materials",id=tid)
            res=c.post("/api/v1/materials",headers=h,json=dict(type="study",id=tid,op="download",edition=1))
            raw=base64.b64decode(res.json()["data"])
            assert hashlib.sha256(raw).hexdigest()==meta["sha"]
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                evidence=json.loads(z.read("evidence.json"))
                assert evidence["statistics"]["tables"]==[result] and goal(name) in evidence["method"]
                assert label in z.read("table-1.csv").decode() and label in z.read("plot-1.svg").decode()
            readback(raw,tid,value,"2020 年 · N=4",tag)
            print("PROGRAM",tag,tid,[name,"tfp"],"3 frozen programs, expected",expected,"actual",value)
            return a

        try:
            denied=[(submit(src,name),name) for src,name in ((levels,LOG),(logs,LEVEL),(text,LOG))]
            completed(both,LOG,"both-log")
            completed(both,LEVEL,"both-level")
            a=completed(levels,LEVEL,"prior-level")
            for tid,name in denied:blocked(tid,name)
            tid=a["id"]
            prior=history(tid)
            updated=invoke(c,h,"update",id=tid,version=a["version"],epoch=a["control"]["epoch"],
                           goal=goal(LOG),reason="指定面板中不存在的变换列")
            assert updated["id"]==tid
            blocked(tid,LOG,prior)
            print("PASS exact columns, reverse mismatch, nonnumeric, missing and same-ID revision")
        finally:
            stop()
