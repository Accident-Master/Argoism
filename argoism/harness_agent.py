"""Headless local specialist. Choose a permitted tool, validate inputs and emit one receipt."""
from pathlib import Path
import json
import os
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from argoism.core import digest, now
from argoism.study_job import execute


def agent(command):
    item=command["item"]
    tool=item.split(":")[0]
    if tool not in {"weights","finite","scenario","ols","python","lean"} or item not in command["spec"]["items"]:
        raise ValueError("工具未获授权")
    start=now()
    if tool=="python" and not command.get("primary"):
        raise ValueError("缺少上游见证")
    output=execute(command)
    if tool=="weights" and output["status"]!="空集":
        verify=execute(dict(command,item="python",primary=output)) if item=="weights:0" else None
    else:
        verify=None
    return dict(output=output,receipt=dict(pid=os.getpid(),start=start,end=now(),tool=tool,
                agent=command["agent"],input=digest(command),output=digest(output),check=verify))


if __name__=="__main__":
    try:
        print(json.dumps(agent(json.loads(sys.stdin.readline())),allow_nan=False))
    except Exception as exc:
        print(json.dumps({"failure":str(exc)[:800]}))
