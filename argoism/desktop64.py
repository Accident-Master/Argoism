"""Local R6.4-R1 distribution. Only the interactive desktop can provision a controlled profile."""
import argparse
import ctypes
import hashlib
import http.client
import importlib.metadata
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from . import desktop63 as base, live_cli as live, r6
from .core import uid
from .r6_client import protect
from .storage import atomic_write

ROOT=live.PRODUCT_ROOT
KINDS={"practice":"synthetic_practice","controlled":"real_public_a0"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def environment():
    def run(*args):
        return subprocess.check_output(args,timeout=15,encoding="utf8",stderr=subprocess.PIPE).strip()
    science=run(str(Path(os.environ["ARGOISM_SCIENCE"])/"python.exe"),"-I","-c",
                "import sys,numpy,scipy;print(sys.version.split()[0],numpy.__version__,scipy.__version__)")
    render=run(os.environ["ARGO_RENDER_PY"],"-I","-c",
               "import docx,PIL,svgwrite;print(docx.__version__,PIL.__version__,svgwrite.__version__)")
    skills=os.environ["ARGOISM_SKILLS"]
    workflow=run("git","-C",skills,"rev-parse","HEAD")
    ref=sha(ROOT/"argoism/r5_reference_twfe.do")
    stata=run("powershell.exe","-NoProfile","-Command",
              "(Get-Item -LiteralPath $env:ARGOISM_STATA).VersionInfo.ProductVersion")
    if (not stata.startswith("521.18.") or workflow!="89559254db74eaabb4e7b224c338c31454c2f027"
            or run("git","-C",skills,"status","--porcelain","-uno")
            or ref!="00d521dad8fe1ef7fe2f57ef709e27eecf7b7ceaf07ba6cb36b001a1c02a68d7"):
        raise SystemExit("Stata 18、独立 do 或工作流版本不符")
    return dict(service=sys.version.split()[0],science=science,render=render,stata=stata,
                reference=ref,workflow=workflow,packages={k:importlib.metadata.version(k)
                    for k in ("argon2-cffi","dvc","fastapi","uvicorn","pydantic")})


def check():
    build=ROOT/"build.json"
    meta=json.loads(build.read_bytes())
    files=meta["files"]
    for name in ("frontend/dist/index.html","frontend/dist/src.js","frontend/dist/src.css",
                 "desktop_host/bin/ArgoHost.exe","argoism/api.py",*files):
        path=ROOT/name
        if not path.is_file() or files.get(name)!=sha(path):
            raise SystemExit("构建缺失或版本不符 "+name)
    if meta["version"]!="R6.4-R1" or environment()!=meta["dependencies"]:
        raise SystemExit("程序与运行环境版本不符")
    return dict(version=meta["version"],commit=meta["commit"],manifest=sha(build),
                ui=live.lc.frontend_build_info(ROOT)["frontend_build_sha256"])


def create(root,mode,build):
    from .auth import local_token,token_digest,initialize
    from .api import Init
    root.mkdir(parents=True,exist_ok=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    real=mode=="controlled"
    config=dict(schema="argo_live_config.v1",default_profile=mode,real_data_profiles_enabled=real,
                profiles={mode:dict(kind=KINDS[mode],enabled=True,instance_dir="inst",state_dir="state",port=port)})
    atomic_write(root/"live_config.json",json.dumps(config).encode(),replace=False)
    cfg=live.select_profile(mode,root=root)
    ledger=base.Ledger(cfg["instance_dir"])
    ledger.migrate()
    token=local_token(ledger.root)
    title="个人受控工作区" if real else "虚构练习工作区"
    oid=initialize(ledger,token_digest(token),uid(),Init(space_name=title).model_dump(),None)["owner_id"]
    with ledger.connection(write=True) as sql:
        r6.assets.initialize(r6.Records(sql,r6.actor_for(sql,oid)))
    seal=dict(build,profile=mode,kind=KINDS[mode],root=str(root),config=config,
              instance=live.lc.instance_id_for(ledger.root),owner=oid)
    atomic_write(root/"identity.dpapi",protect(json.dumps(seal).encode(),True),replace=False)


def workspace(root,mode,build):
    m=json.loads(protect((root/"identity.dpapi").read_bytes(),False))
    if (m["root"]!=str(root) or m["profile"]!=mode or m["kind"]!=KINDS[mode]
        or any(m[k]!=v for k,v in build.items())
        or m["config"]!=json.loads((root/"live_config.json").read_bytes())):
        raise SystemExit("工作区来源或版本不匹配")
    cfg=live.select_profile(mode,root=root)
    if (cfg["kind"]!=m["kind"] or cfg["instance_dir"]!=root/"inst" or cfg["state_dir"]!=root/"state"
        or live.lc.instance_id_for(cfg["instance_dir"])!=m["instance"]):
        raise SystemExit("工作区绑定已变化")
    cfg["desktop64"]=m
    return cfg,m


def ask(text):
    return ctypes.windll.user32.MessageBoxW(None,text,"Argoism  ·  R6.4-R1",0x123)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("operation",choices=["open","serve","check","status","follow","stop"])
    parser.add_argument("mode",choices=[*KINDS,"choose"])
    parser.add_argument("--id",default="")
    parser.add_argument("--seconds",type=int,default=300)
    args=parser.parse_args()
    op,mode=args.operation,args.mode
    build=check()
    if mode=="choose":
        if op!="open":raise SystemExit(2)
        answer=ask("打开个人受控工作区？\n选“否”进入虚构练习。")
        if answer not in (6,7):return
        mode="controlled" if answer==6 else "practice"
    root=ROOT/"Spaces"/mode
    def report(**fields):
        print(json.dumps(dict(version=build["version"],commit=build["commit"],workspace=mode,
                              program="ready",**fields),ensure_ascii=False),flush=True)
    if not root.exists():
        if op!="open":return report(state="not_created",data="not_admitted",next="本人打开并创建工作区")
        if mode=="controlled" and ask("创建全新个人受控工作区？\n仅限本人核实的公开非敏感 A0。创建不会准入任何文件。")!=6:
            return report(state="not_created",data="not_admitted")
        create(root,mode,build)
    cfg,m=workspace(root,mode,build)
    os.environ["ARGO_R6_ROOT"]=os.environ["ARGO_LIVE_ROOT"]=str(root)
    if op=="check":return report(state="created",data="not_granted_by_check",next="在本人窗口确认准入")
    if op=="serve":return base.serve(cfg,m)
    def match():
        return live._check_existing_server(cfg["port"],m["instance"],expected_frontend_build=m["ui"])[0]=="match"
    if not match():
        if op!="open":return report(state="offline",next="打开本人窗口")
        with socket.socket() as sock:sock.bind(("127.0.0.1",cfg["port"]))
        with (root/"service.log").open("ab") as log:
            proc=live._spawn_detached([sys.executable,"-B","-m","argoism.desktop64","serve",mode],
                                      cwd=ROOT,env=dict(os.environ),stdout=log)
        for _ in range(160):
            if match():break
            if proc.poll() is not None:raise SystemExit("后台启动失败，请检查本机服务日志")
            time.sleep(.2)
        else:raise SystemExit("后台未就绪")
    observing=op in ("status","follow")
    key=protect((cfg["state_dir"]/("observer.dpapi" if observing else "desktop.dpapi")).read_bytes(),False).decode()
    end=time.monotonic()+max(0,min(args.seconds,7200))
    last=None
    while True:
        conn=http.client.HTTPConnection("127.0.0.1",cfg["port"],timeout=20)
        try:
            if observing:
                conn.request("GET","/observe64?"+base.urlencode(dict(run=args.id)),headers={"X-Observer":key})
            else:
                conn.request("POST","/desktop63/"+op,headers={"X-Desktop":key})
            reply=conn.getresponse()
            if reply.status!=200:raise SystemExit("会话已变化，请重新检查")
            body=json.loads(reply.read())
        finally:conn.close()
        if body!=last:report(**body)
        if op!="follow" or body.get("terminal") or time.monotonic()>=end:return
        if body.get("id"):args.id=body["id"]
        last=body
        time.sleep(2)


if __name__=="__main__":
    main()
