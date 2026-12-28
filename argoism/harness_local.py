"""Opt-in, pinned CPU model. A one-token tool router, never a shell or free-form executor."""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from fractions import Fraction
from argoism.core import canonical, digest, now
from argoism.study_service import require
from argoism.study_policy import absent

MODEL="74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"
RUNTIME="f21680a6067def40b56f32c7c5d92ab9e4fef9d72fb817de17a8cbd6fbd4e86c"
PROBES={
    "menu":{"coverage":"count complete menus","exclusions":"locate excluded rows"},
    "scale":{"range":"measure min and max","ties":"count ties in each column"},
    "quality":{"missing":"count missing values","distinct":"count distinct values"},
}
LABELS={"coverage":"可用菜单数","exclusions":"排除行号","range":"分数范围","ties":"重复分数个数",
        "missing":"缺失计数","distinct":"不同分值数"}


@lru_cache(maxsize=80)
def file_hash(path,size,mtime):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def hashed(path):
    st=path.stat()
    return file_hash(path,st.st_size,st.st_mtime_ns)


def paths():
    root=os.getenv("ARGOISM_LOCAL_MODEL")
    require(root,"未配置本机模型目录 ARGOISM_LOCAL_MODEL")
    base=Path(root).resolve()
    return base/"cpu"/"llama-completion.exe",base/"policy.gguf"


def lock():
    exe,model=paths()
    files=[exe,*exe.parent.glob("*.dll")]
    require(model.is_file() and exe.is_file() and hashed(model)==MODEL and
            digest({f.name:hashed(f) for f in files})==RUNTIME,"离线模型或推理库不匹配，请核对固定版本")
    return dict(model="Qwen2.5-0.5B-Instruct Q4_K_M",sha256=MODEL,runtime=RUNTIME,
                client="llama-completion b13409",context=1024,generated=1,seed=17)


def route(key,brief,tools,cancel,emit):
    exe,model=paths()
    options=list(tools)
    request=("Choose one diagnostic for the given sample. Prioritize actual data issues. "
             "For zero exclusions prefer coverage. For no missing data check distinct values. "
             "Return just A or B.\n"+canonical(brief)+"\nA: "+tools[options[0]]+"\nB: "+tools[options[1]])
    prompt=("<|im_start|>system\nYou route research tools.<|im_end|>\n<|im_start|>user\n"+request+
            "<|im_end|>\n<|im_start|>assistant\n")
    start=now()
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        (root/"task.txt").write_text(prompt,"utf8")
        (root/"tools.gbnf").write_text('root ::= "A" | "B"\n',"ascii")
        args=[str(exe),"-m",str(model),"--offline","--color","off","-no-cnv","--no-display-prompt",
              "-f","task.txt","--grammar-file","tools.gbnf","--temp","0","--seed","17",
              "--no-warmup","-ngl","0","-t","3","-c","1024","-n","1"]
        env={k:v for k,v in os.environ.items() if k.upper() in ("SYSTEMROOT","WINDIR","TEMP","TMP")}
        proc=subprocess.Popen(args,cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        try:
            emit("spawn",str(proc.pid))
            while True:
                if cancel():
                    raise InterruptedError()
                try:
                    raw=proc.communicate(timeout=.08)[0].strip()
                    break
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            emit("exit",str(proc.returncode))
        require(proc.returncode==0 and raw in (b"A",b"B"),"本机模型未返回有效工具编号，拒绝代选")
        selected=options[int(raw==b"B")]
        emit("tool_selected",selected)
        return dict(pid=proc.pid,exit_code=proc.returncode,start=start,end=now(),input=brief,
                    prompt_hash=digest(prompt),available=tools,order=options,token=raw.decode(),selected=selected)


def diagnose(p,k,node,cancel,emit):
    require(p["local_model"]==lock(),"本机模型依赖变化")
    data=p["spec"]["data"]
    fields=p["intent"]["fields"]
    rows=data["rows"]
    columns=[[r[name] for r in rows if not absent(r[name])] for name in fields]
    scope=k.split(":")[1]
    # Only fixed, non-identifying aggregate facts enter the model context.
    brief=dict(task=scope,rows=len(rows),columns=len(fields),excluded=len(data["excluded"]),
               missing=[len(rows)-len(c) for c in columns],comparisons=len(data["constraints"]))
    tools=p["diagnostics"][scope]
    receipt=route(k,brief,tools,cancel,emit)
    tool=receipt["selected"]
    if tool=="coverage":
        output=len({x["event"] for x in data["constraints"]}-set(data["incomplete"]))
    elif tool=="exclusions":
        output=sorted({x["row"] for x in data["excluded"]})
    elif tool=="missing":
        output=brief["missing"]
    else:
        vectors=[list(map(Fraction,col)) for col in columns]
        if tool=="ties":
            output=[len(v)-len(set(v)) for v in vectors]
        elif tool=="range":
            output=[[str(min(v)),str(max(v))] if v else [] for v in vectors]
        elif tool=="distinct":
            output=[len(set(v)) for v in vectors]
        else:
            raise ValueError("未许可的诊断工具")
    return dict(status=LABELS[tool]+" · "+canonical(output),output=output,
                receipt=dict(receipt,agent=node["agent"],source=p["input"]["digest"],output=digest(output)))


def combine(p,results):
    evidence={}
    warnings=[]
    for key in p["diagnostics"]:
        result=results["probe:"+key]
        receipt=result["receipt"]
        tool=receipt["selected"]
        v=result["output"]
        require(receipt["source"]==p["input"]["digest"] and digest(v)==receipt["output"] and
                tool in p["diagnostics"][key],"诊断结果与批准的工具或样本不符")
        evidence[key]=dict(agent=receipt["agent"],tool=tool,hash=receipt["output"])
        if (tool=="missing" and any(v) or tool=="exclusions" and v or tool=="coverage" and not v
            or tool=="distinct" and min(v)<2 or tool=="range" and any(not x or x[0]==x[1] for x in v)
            or tool=="ties" and any(v)):
            warnings.append(LABELS[tool])
    return dict(evidence=evidence,warnings=warnings,status="留意 "+"、".join(warnings) if warnings else "所选诊断未发出提示")
