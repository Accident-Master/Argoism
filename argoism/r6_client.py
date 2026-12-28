"""Local CLI, SDK and stdio MCP for research.v1. No Owner credential."""
import argparse
import ctypes as ct
import http.client
import json
import os
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urlencode


class Blob(ct.Structure):
    _fields_=[("size",ct.c_uint32),("data",ct.c_void_p)]


def protect(raw,encrypt):
    buf=ct.create_string_buffer(raw)
    src=Blob(len(raw),ct.addressof(buf))
    dst=Blob()
    crypt=ct.windll.crypt32
    call=crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    if not call(ct.byref(src),None,None,None,None,1,ct.byref(dst)):
        raise RuntimeError("Windows 凭据不可用")
    try:
        return ct.string_at(dst.data,dst.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(dst.data))


class Client:
    def __init__(self,profile=None,alias="researcher"):
        from . import live_cli as live
        from .core import digest
        self.cfg=c=live.select_profile(profile,root=Path(os.environ.get("ARGO_R6_ROOT",live.LIVE_ROOT)))
        if c["kind"]!="synthetic_practice":
            raise RuntimeError("仅允许虚构实例")
        self.iid=live.lc.instance_id_for(c["instance_dir"])
        self.alias=alias
        c["state_dir"].mkdir(parents=True,exist_ok=True)
        self.key=c["state_dir"]/("r6-"+digest([self.iid,alias])+".dpapi")

    def call(self,op,**args):
        from . import live_cli as live
        c=self.cfg
        actual,info=live._check_existing_server(c["port"],self.iid,
            expected_frontend_build=live.lc.frontend_build_info(live.PRODUCT_ROOT)["frontend_build_sha256"])
        if actual!="match":
            return dict(error_code="NOT_CONNECTED",message="请先启动匹配版本的本机虚构研究服务")
        if op=="connect" and not self.key.exists():
            with self.key.open("xb") as f:
                f.write(protect(secrets.token_hex().encode(),True))
        if not self.key.exists():
            return dict(error_code="UNPAIRED",message="请先 connect")
        attach=op=="attach"
        if attach:
            op="status"
        if op=="connect":
            args["alias"]=self.alias
        conn=http.client.HTTPConnection("127.0.0.1",c["port"],timeout=120)
        try:
            conn.request("POST","/api/v1/r6",json.dumps(dict(args,op=op,schema="research.v1")),
                         {"Content-Type":"application/json","X-R6":protect(self.key.read_bytes(),False).decode()})
            res=json.loads(conn.getresponse().read())
        finally:
            conn.close()
        if (attach or op=="goal") and res.get("id"):
            win=live._window_state(c["state_dir"],self.iid,c["name"])["window_session_id"]
            url="http://127.0.0.1:%d/ui/?"%c["port"]+urlencode(dict(live=1,intent="watch",window=win,
                instance=self.iid,study=res["id"]))
            ok,mode,details=live._open_or_focus_native_host(c,win,url,build_sha=info["frontend_build_sha256"])
            res["window"]=dict(ok=ok,mode=mode,pid=details.get("pid"))
        return res

    def work(self,id):
        """One rule-driven dispatch, no planning or authority of its own."""
        import uuid
        def send(op,data,**extra):
            return self.call(op,id=id,key=uuid.uuid4().hex,version=data["version"],**extra)
        state=self.call("status",id=id)
        if state.get("phase")=="approved":
            state=send("start",state)
        if "claim" not in state.get("next",[]):
            return state
        node=state["ready"][0]
        claim=send("claim",state,node=node)
        if "error_code" in claim:
            return claim
        return send("run",claim,node=node,lease=claim["state"][node]["lease"])

    def listen(self,id):
        """Durable local feed. Store only a cursor, never payloads or bearer values."""
        from .core import digest
        from .storage import atomic_write
        import time
        delay=.35
        while True:
            try:
                current=self.call("brief",id=id,after=2147483647)
                if "error_code" in current:
                    if current["error_code"]=="NOT_CONNECTED":raise ConnectionError()
                    yield current
                    return
                generation=current["clock"].get("generation",0)
                path=self.cfg["state_dir"]/("cursor-"+digest([self.iid,id,current["actor"],generation]))
                seq=int(path.read_text()) if path.exists() else 0
                while True:
                    batch=self.call("wait",id=id,after=seq,timeout=12)
                    if batch.get("error_code")=="NOT_CONNECTED":raise ConnectionError()
                    if "error_code" in batch:
                        yield batch
                        return
                    if batch["clock"].get("generation",0)!=generation:break
                    delay=.35
                    for event in batch["events"]:
                        if event["seq"]<=seq:continue
                        yield dict(study=id,generation=generation,**event)
                        seq=event["seq"]
                        atomic_write(path,str(seq).encode(),replace=True)
                    if batch["phase"] in ("archived","revoked","stopped"):return
                    if batch.get("blocked"):time.sleep(1)
            except (OSError,http.client.HTTPException):
                time.sleep(delay)
                delay=min(8,delay*2)

    def follow(self,id,after=0):
        while True:
            data=self.call("wait",id=id,after=after,timeout=15)
            if "error_code" in data:
                yield data
                return
            for e in data["events"]:
                yield e
                after=e["seq"]
            if data["phase"] in ("archived","revoked","stopped"):
                return
            if data.get("blocked"):return


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--profile")
    p.add_argument("--alias",default="researcher")
    p.add_argument("--mcp",action="store_true")
    p.add_argument("--listen",metavar="STUDY")
    p.add_argument("--worker",metavar="STUDY")
    p.add_argument("--managed",metavar="STUDY")
    ns=p.parse_args()
    try:
        client=Client(ns.profile,ns.alias)
        if ns.listen:
            for event in client.listen(ns.listen):
                print(json.dumps(event,ensure_ascii=False),flush=True)
            return
        if ns.managed:
            import subprocess
            args=[sys.executable,"-m","argoism.r6_client","--alias",ns.alias,"--worker",ns.managed]
            if ns.profile:
                args.extend(["--profile",ns.profile])
            return subprocess.run(args,check=False).returncode
        if ns.worker:
            print(json.dumps(client.work(ns.worker),ensure_ascii=False))
            return
        if ns.mcp:
            from mcp.server import MCPServer
            server=MCPServer("Argoism research.v1")

            @server.tool()
            def research(op:str,arguments:dict)->dict:
                """Use connect, discover, goal, status or versioned research.v1 actions. No Owner actions."""
                return client.call(op,**arguments)
            server.run(transport="stdio")
            return
        for line in sys.stdin:
            q=json.loads(line)
            if q.get("op")=="follow":
                q.pop("op")
                for event in client.follow(**q):
                    print(json.dumps(event,ensure_ascii=False),flush=True)
            else:
                print(json.dumps(client.call(**q),ensure_ascii=False),flush=True)
    except Exception as exc:
        print(json.dumps(dict(error_code="CLIENT_ERROR",message=type(exc).__name__)))
        return 1


if __name__=="__main__":
    sys.exit(main())
