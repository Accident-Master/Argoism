"""Initialize only a new synthetic personal profile. Never targets the default instance."""
import json
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

from . import live_cli


def create(root):
    root.mkdir(parents=True,exist_ok=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    config=dict(schema="argo_live_config.v1",default_profile="lab",profiles=dict(
        lab=dict(kind="synthetic_practice",enabled=True,instance_dir="inst",state_dir="state",port=port)))
    (root/"live_config.json").write_text(json.dumps(config),encoding="utf8")
    os.environ["ARGO_R6_ROOT"]=str(root)
    run=live_cli._run_demo(SimpleNamespace(profile="lab"),prepare_only=True)
    if not isinstance(run,str) or not run:
        raise RuntimeError("虚构试验预检失败")
    return port,run


if __name__=="__main__":
    import uvicorn
    root=Path(sys.argv[1]).resolve()
    port,_=create(root)
    from .api import create_app
    uvicorn.run(create_app(root/"inst"),host="127.0.0.1",port=port,access_log=False)
