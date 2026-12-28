"""Launch an explicitly pinned synthetic profile, without copying credentials."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import threading
import time
from urllib.parse import urlencode

from . import live_cli as live
from .r6 import K


def check(ok, message):
    if not ok:
        raise SystemExit(message)


def preflight(manifest):
    repo = live.PRODUCT_ROOT
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    check(git("rev-parse","HEAD")==manifest["sha"] and not git("status","--porcelain"),
          "产品版本或工作树不符")
    check(Path(manifest["product"]).resolve()==repo,"启动目录不符")
    build = live.lc.frontend_build_info(repo)["frontend_build_sha256"]
    check(build and build==manifest["ui"],"前端版本不符")
    def sha(file):
        return hashlib.sha256(file.read_bytes()).hexdigest()
    check(sha(live.HOST_EXE)==manifest["host"] and
          sha(repo/"frontend/dist/src.css")==manifest["css"],"窗口宿主或样式不符")
    cfg = live.select_profile(manifest["profile"], root=Path(manifest["root"]).resolve())
    iid = live.lc.instance_id_for(cfg["instance_dir"])
    check(cfg["kind"]=="synthetic_practice" and iid==manifest["instance"] and
          str(cfg["state_dir"])==manifest["state"] and cfg["port"]==manifest["port"],"虚构实例或客户端资料不匹配")
    path = cfg["instance_dir"]/"argoism.sqlite"
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True) as db:
        row=db.execute("SELECT body FROM mixed_records WHERE kind=? AND stream=? ORDER BY version DESC LIMIT 1",
                       (K,manifest["study"])).fetchone()
        check(row,"项目不存在")
        b=json.loads(row[0])
        check(b["id"]==manifest["study"] and b["input"]==manifest["input"] and
              b["asset"]["snapshot_id"]==manifest["snapshot"] and sorted(b["agents"])==manifest["agents"],
              "项目或研究绑定不匹配")
    print("R6.1", manifest["sha"], "UI", build, "instance",iid,"study", b["id"][:10],flush=True)
    return cfg


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("manifest",type=Path)
    parser.add_argument("--check",action="store_true")
    args=parser.parse_args()
    m=json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    cfg=preflight(m)
    if args.check:
        return
    import uvicorn
    from .api import create_app
    os.environ["ARGO_R6_ROOT"]=str(cfg["root"])
    port=cfg["port"]
    with socket.socket() as test:
        test.bind(("127.0.0.1",port))
    app=create_app(cfg["instance_dir"])
    server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=port,access_log=False))
    def open_view():
        try:
            for _ in range(300):
                if server.started:break
                time.sleep(.1)
            if not server.started:raise RuntimeError("启动超时")
            iid=m["instance"]
            actual,_=live._check_existing_server(port,iid,expected_frontend_build=m["ui"])
            if actual!="match":raise RuntimeError("服务不匹配")
            win=live._window_state(cfg["state_dir"],iid,cfg["name"])["window_session_id"]
            url=f"http://127.0.0.1:{port}/ui/?"+urlencode(dict(live=1,intent="watch",window=win,instance=iid,study=m["study"]))
            ok,_,_=live._open_or_focus_native_host(cfg,win,url,build_sha=m["ui"])
            if not ok:raise RuntimeError("窗口未打开")
            print("虚构练习 Owner 登录文件",cfg["instance_dir"]/"owner.token"," · Ctrl+C 停止服务",flush=True)
        except Exception:
            server.should_exit=True
            raise
    threading.Thread(target=open_view,daemon=True).start()
    server.run()


if __name__=="__main__":
    main()
