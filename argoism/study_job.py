"""Fixed V1 adapters. Child process receives a frozen JSON payload, never user code."""
from fractions import Fraction as Q
from math import lcm
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from argoism.core import digest, sha
from argoism.study_math import finite
from argoism.study_plan import calculate, regression

HERE=Path(__file__).resolve().parent
SOURCE="d0302d2e5a323d08cc38658761c5e050babb8d4f59d0e425160c17411bde6c05"
LEAN="f59b0c515f65dbf96526279d77fb43152f76bdd77f5fb94f387b75139fafe68c"
AXIOMS={"propext","Classical.choice","Quot.sound"}
SCOPE=["AF01","AF02","AF03","AF04","AF05"]


RUNTIME = "9d0c027afafe5956f493775246f790eda33f529ea8c468ff0bae032a4c6be33b"
THEOREMS = {
    "AF01": "两组正价格、收入 2、非负整数购买量的线性效用例",
    "AF02": "有界整数效用表示等价于所有路径严格步数有界",
    "AF03": "清分母后菜单内的线性最优性等价于差向量约束",
    "AF04": "追加约束后的相容集合包含于原集合",
    "AF05": "统一正下界蕴含每个相容权重严格支持该排序",
}


@lru_cache(maxsize=3000)
def file_hash(path, size, modified):
    return sha(path.read_bytes())


def runtime_hash(root):
    files = [*root.glob("bin/*.dll"), *root.glob("lib/lean/**/*.olean")]
    hashes = {}
    for f in files:
        info = f.stat()
        hashes[f.relative_to(root).as_posix()] = file_hash(f, info.st_size, info.st_mtime_ns)
    return digest(hashes)


def lean_path():
    return os.environ.get("ARGOISM_LEAN") or shutil.which("lean")


def proof_lock():
    exe=lean_path()
    if not exe or not Path(exe).is_file():
        raise ValueError("此范围需要 Lean 4.19.0 Windows x64，请配置 ARGOISM_LEAN")
    exe=Path(exe).resolve()
    if sha(exe.read_bytes())!=LEAN:
        raise ValueError("Lean 工具链不匹配")
    lib=exe.parent.parent/"lib/lean"
    hashes={p:sha((lib/p).read_bytes()) for p in ("Std.olean","Init.olean","Lean.olean")}
    if sha((HERE/"Choice.lean").read_bytes())!=SOURCE:
        raise ValueError("证明范围或声明已变化")
    if runtime_hash(exe.parent.parent) != RUNTIME:
        raise ValueError("Lean 运行库或依赖锁已变化")
    return dict(scope=SCOPE, runtime=RUNTIME, version="4.19.0", binary=LEAN, source=SOURCE,
                dependencies=hashes, allowed=sorted(AXIOMS))


def certificate(rows, weights):
    w=list(map(Q,weights))
    den=lcm(*(x.denominator for x in w))
    terms=[int(x*den) for x in w]
    cond=[f"(0 : Int) ≤ ({x})" for x in terms]+[" + ".join(f"({x} : Int)" for x in terms)+f" = {den}"]
    for row in rows:
        nums=list(map(Q,row["delta"]))
        scale=lcm(*(x.denominator for x in nums))
        cond.append(" + ".join(f"({int(x*scale)} : Int) * ({y})" for x,y in zip(nums,terms,strict=True))+" ≥ 0")
    return " ∧\n  ".join(cond)


def check_log(log,names):
    for name in names:
        if f"'{name}' does not depend on any axioms" in log:
            continue
        m=re.search(r"'"+name+r"' depends on axioms: \[([^\]]*)\]",log)
        if not m or not set(m[1].split(", "))<=AXIOMS:
            raise ValueError("缺证明或公理不在许可范围 "+name)
    if "sorry" in log or "warning:" in log:
        raise ValueError("未完成证明或编译警告")


def prove(rows, weights, lock, *, theory_only=False, scope=None):
    if proof_lock()!=lock:
        raise ValueError("证明依赖锁失效")
    if theory_only and (rows or weights):
        raise ValueError("纯理论范围不得混入数据")
    if not theory_only and (not rows or not weights):
        raise ValueError("缺可验证约束或精确见证")
    source=(HERE/"Choice.lean").read_text("utf8")
    names=SCOPE.copy() if scope is None else list(scope)
    if not names or set(names)-set(SCOPE):
        raise ValueError("证明清单不完整")
    # Only compile requested theorem blocks. The file digest covers all permitted sources.
    for k in ("04","05"):
        source=source.replace("theorem AF"+k,"-- AF-"+k+"\ntheorem AF"+k)
    sections=source.split("-- AF-")
    source=sections[0]+"".join("-- AF-"+part.split("#print axioms")[0] for part in sections[1:]
                               if "AF"+part[:2] in names)
    source+="".join("\n#print axioms "+name for name in names)+"\n"
    for i,w in enumerate(weights):
        name=f"Witness{i}"
        names.append(name)
        source+=f"\ntheorem {name} :\n  {certificate(rows,w)} := by decide\n#print axioms {name}\n"
    with tempfile.TemporaryDirectory() as folder:
        Path(folder,"Proof.lean").write_text(source,"utf8",newline="\n")
        env={k:v for k,v in os.environ.items() if not k.startswith("LEAN")}
        result=subprocess.run([lean_path(),"Proof.lean"],cwd=folder,env=env,stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT,encoding="utf8",errors="replace")
        if result.returncode:
            raise ValueError(f"Lean exit={result.returncode} "+result.stdout[:2000])
        check_log(result.stdout,names)
        version=subprocess.check_output([lean_path(),"--version"],text=True).strip()
        return dict(exit_code=result.returncode,license="Apache-2.0",origin="https://github.com/leanprover/lean4/releases/tag/v4.19.0",tool=version,source=source,log=result.stdout,statements=names,lock=lock,
                    weights=weights,rows=digest(rows),status="范围内证明通过")


def crosscheck(rows, result):
    if result["status"]=="空集":
        return {"status":"无端点可核"}
    n=len(result["bounds"])
    for j,b in enumerate(result["bounds"]):
        for side,v in (("left","low"),("right","high")):
            x=list(map(Q,b[side]))
            if len(x)!=n or min(x)<0 or sum(x)!=1 or x[j]!=Q(b[v]) or any(
                sum(a*Q(c) for a,c in zip(x,r["delta"],strict=True))<0 for r in rows):
                raise ValueError("联合端点回代失败")
    if n==2:
        lo,hi=Q(0),Q(1)
        for r in rows:
            a,b=map(Q,r["delta"])
            if a>b:
                lo=max(lo,-b/(a-b))
            if a<b:
                hi=min(hi,-b/(a-b))
        if [str(lo),str(hi)]!=[result["bounds"][0][k] for k in ("low","high")]:
            raise ValueError("独立代入法界限不符")
    return dict(status="见证逐条回代通过", independent_bounds=n==2)


def stata(data, goals, lock, exe, seconds, plan):
    from argoism.stata import batch,file_sha256
    from argoism.stata_analysis import DO_FILE, prepare_input, model_result
    from argoism.study_input import csv_text
    if file_sha256(Path(exe))!=lock["binary_sha256"] or sha(DO_FILE.encode())!=lock["template_sha256"]:
        raise ValueError("Stata 锁已变更")
    fields=dict(outcome=plan["y"],predictor=plan["x"],cluster="事件")
    indices=plan["indices"]
    records=[data["rows"][n-2] for n in indices]
    if not records:
        raise ValueError("没有拟合记录")
    body=csv_text([list(records[0])]+[list(r.values()) for r in records]).encode()
    payload,keys,eligible=prepare_input(body,fields,["事件","方案"],"string",decimal_roundtrip=True)
    binding=dict(fields=fields,units=[next(g["unit"] for g in goals if g["field"]==plan[k]) for k in ("y","x")],eligible_sample_keys_sha256=digest(sorted(keys[i-1] for i in eligible)))
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        (root/"input.csv").write_bytes(payload)
        native=batch(Path(exe),root,DO_FILE,timeout=seconds,products=("model.tsv","sample.csv"))
        return dict(model_result(root,keys,eligible,binding,native),sample=keys,
                    interpretation="原单位描述性相关，按事件聚类。少聚类仅演示，不识别偏好或因果")


def execute(arg):
    spec=arg["spec"]
    d=spec["data"]
    rows=d["constraints"]
    name=arg["item"]
    if name=="finite":
        return finite(d["edges"])
    if name.startswith(("weights:","scenario:")):
        return calculate(spec["config"],d,name)
    if name=="ols":
        return regression(d,spec["analysis"])
    if name=="stata":
        return stata(d,spec["config"]["goals"],spec["environment"]["stata"],arg["exe"],spec["config"]["seconds"],spec["analysis"])
    primary=arg["primary"]
    if name=="python":
        if primary is None:
            raise ValueError("基准求解未完成，无法回代端点")
        return crosscheck(rows,primary)
    if name=="theory" or (name=="lean" and not spec["registry"]["certificate"]):
        return prove([], [], spec["environment"]["lean"], theory_only=True,scope=spec["registry"]["scope"])
    if name=="lean":
        if primary is None:
            raise ValueError("基准求解失败，未验证端点")
        weights=[b[s] for b in primary["bounds"] for s in ("left","right")]
        return prove(rows,weights,spec["environment"]["lean"],scope=spec["registry"]["scope"])
    raise ValueError("未登记模板")


if __name__=="__main__":
    try:
        print(json.dumps({"result":execute(json.load(sys.stdin))},allow_nan=False))
    except Exception as exc:
        print(json.dumps({"error":str(exc)[:2500]}))
        sys.exit(1)
