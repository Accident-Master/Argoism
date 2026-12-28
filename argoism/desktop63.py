"""Loopback-only A0 workspace. Desktop and protocol clients are detachable observers."""
import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from urllib.parse import urlencode

from . import live_cli as live, account62, r62_launch, intent63, r6
from .core import Ledger, digest, uid
from .r6_client import protect, Client
from .storage import atomic_write


def initialize(root):
    from .auth import local_token, token_digest, initialize as space
    from .r4_projects import create_project
    from .api import Init
    root.mkdir(exist_ok=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    (root/"live_config.json").write_text(json.dumps(dict(schema="argo_live_config.v1",default_profile="lab",
        profiles=dict(lab=dict(kind="synthetic_practice",enabled=True,instance_dir="inst",state_dir="state",port=port)))))
    cfg=live.select_profile("lab",root=root)
    ledger=Ledger(cfg["instance_dir"])
    ledger.migrate()
    # Bootstrap only this newly created empty workspace. No account session is persisted.
    secret=local_token(ledger.root)
    oid=space(ledger,token_digest(secret),uid(),Init(space_name="本机研究练习").model_dump(),None)["owner_id"]
    raw=("code,year,digital,tfp\n"+"".join(f"{i:04},{y},{(i*y)%11},{(i*7+y)%23}\n"
         for i in range(1,37) for y in range(2015,2021))).encode()
    (root/"example.csv").write_bytes(raw)
    ref=intent63.register(ledger,"Bearer "+secret,dict(name="虚构企业面板.csv",classification="synthetic_A0",
                        content=base64.b64encode(raw).decode()))
    os.environ["ARGO_R6_ROOT"]=str(root)
    client=Client(alias="Atlas")
    token=secrets.token_hex()
    atomic_write(client.key,protect(token.encode(),True),replace=False)
    with ledger.connection(write=True) as sql:
        s=r6.Records(sql,r6.actor_for(sql,oid))
        r6.assets.initialize(s)
        project=create_project(s,dict(title="练习空间",question="虚构企业面板"))
        s.append(r6.PAIR,dict(alias="Atlas",at=r6.now()),stream=digest(token))
        intent63.binding(s,digest(token),[ref["id"]])
    repo=live.PRODUCT_ROOT
    sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    manifest=dict(product=str(repo),root=str(root),profile="lab",project=project["id"],port=port,
        state=str(cfg["state_dir"]),instance=live.lc.instance_id_for(cfg["instance_dir"]),real=False,
        ui=live.lc.frontend_build_info(repo)["frontend_build_sha256"],css=sha(repo/"frontend/dist/src.css"),
        html=sha(repo/"frontend/dist/index.html"),host=sha(live.HOST_EXE),service=str(Path(sys.executable).resolve()),
        render=str(Path(os.environ["ARGO_RENDER_PY"]).resolve()),sha=subprocess.check_output(
            ["git","rev-parse","HEAD"],cwd=repo,text=True).strip(),ARGOISM_STATA=os.environ["ARGOISM_STATA"],
        ARGOISM_SCIENCE=os.environ["ARGOISM_SCIENCE"])
    (root/"candidate.json").write_text(json.dumps(manifest,indent=2),encoding="utf8")


def serve(cfg,m):
    import uvicorn
    from fastapi import Header,HTTPException
    from .api import create_app
    os.environ["ARGO_R6_ROOT"]=str(cfg["root"])
    app=create_app(cfg["instance_dir"])
    app.state.practice_exports=Path(cfg["root"])/"Exports"
    win=live._window_state(cfg["state_dir"],m["instance"],cfg["name"])["window_session_id"]
    cfg["native_boot"]=account62.configure(app,cfg,win)
    if cfg.get("desktop64"):
        from .panel64 import attach
        attach(app,cfg)
    key=secrets.token_hex()
    server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=cfg["port"],access_log=False))
    @app.post("/desktop63/{action}")
    def action(action:str,x_desktop:str=Header("")):
        if not secrets.compare_digest(key,x_desktop):raise HTTPException(403)
        if action=="stop":
            server.should_exit=True
        elif action=="open":
            app.state.native["expires"]=time.time()+300
            url="http://127.0.0.1:%d/ui/?"%cfg["port"]+urlencode(dict(live=1,intent="home",window=win,instance=m["instance"]))
            ok,mode,meta=live._open_or_focus_native_host(cfg,win,url,build_sha=m["ui"])
            if not ok:raise HTTPException(409,mode)
            return dict(pid=os.getpid(),host=meta.get("pid"),mode=mode)
        return dict(pid=os.getpid(),state=action)
    with socket.socket() as sock:
        if hasattr(socket,"SO_EXCLUSIVEADDRUSE"):sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        sock.bind(("127.0.0.1",cfg["port"]))
        atomic_write(cfg["state_dir"]/"desktop.dpapi",protect(key.encode(),True),replace=True)
        server.run(sockets=[sock])


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("operation",choices=["init","check","open","start","serve","stop"])
    parser.add_argument("root",type=Path)
    args=parser.parse_args()
    root=args.root.resolve()
    if args.operation=="init":initialize(root)
    m=json.loads((root/"candidate.json").read_bytes())
    if Path(m["root"]).resolve()!=root:raise SystemExit("练习目录不匹配")
    cfg=r62_launch.preflight(m,reuse=True)
    if args.operation in ("check","init"):return
    if args.operation=="serve":return serve(cfg,m)
    def match():
        return live._check_existing_server(cfg["port"],m["instance"],expected_frontend_build=m["ui"])[0]=="match"
    if not match():
        if args.operation=="stop":raise SystemExit("服务未运行或身份不匹配")
        with socket.socket() as s:s.bind(("127.0.0.1",cfg["port"]))
        env={k:v for k,v in os.environ.items() if k.upper() not in (
            "ARGOISM_DATABASE_URL","DATABASE_URL","OPENAI_API_KEY","DEEPSEEK_API_KEY","ARGOISM_TOKEN")}
        with (root/"service.log").open("ab") as log:
            proc=live._spawn_detached([sys.executable,"-m","argoism.desktop63","serve",str(root)],
                                      cwd=live.PRODUCT_ROOT,env=env,stdout=log)
        for _ in range(120):
            if match():break
            if proc.poll() is not None:raise SystemExit("服务启动失败，请检查练习目录 service.log")
            time.sleep(.15)
        else:raise SystemExit("启动超时")
    conn=http.client.HTTPConnection("127.0.0.1",cfg["port"],timeout=30)
    try:
        conn.request("POST","/desktop63/"+args.operation,headers={
            "X-Desktop":protect((cfg["state_dir"]/"desktop.dpapi").read_bytes(),False).decode()})
        reply=conn.getresponse()
        if reply.status!=200:raise SystemExit("工作区状态不符")
        print(reply.read().decode())
    finally:conn.close()


if __name__=="__main__":main()
