"""Headless local specialist. Choose a permitted tool, validate inputs and emit one receipt."""
from fractions import Fraction as Q
from pathlib import Path
import json
import os
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from argoism.core import digest, now
from argoism.study_job import execute


def verify_vertices(data,primary):
    """Extra diagnostic on enumerated witnesses, not a claim of vertex completeness."""
    if primary["status"]=="空集":
        return dict(count=0,status="空集，无可回代顶点")
    points=[tuple(map(Q,v)) for v in primary["vertices"]]
    if not points:
        raise ValueError("未返回顶点")
    slacks=[]
    for point in points:
        if min(point)<0 or sum(point)!=1 or len(point)!=len(primary["bounds"]):
            raise ValueError("联合权重无效")
        for row in data["constraints"]:
            margin=sum(a*Q(b) for a,b in zip(point,row["delta"],strict=True))
            if margin<0:
                raise ValueError("比较约束违反")
            slacks.append(str(margin))
    for j,bound in enumerate(primary["bounds"]):
        values=[p[j] for p in points]
        if (min(values),max(values))!=(Q(bound["low"]),Q(bound["high"])):
            raise ValueError("顶点与区间不符")
    return dict(count=len(points),comparisons=len(slacks),margins=digest(slacks),
                status=f"已逐项核对 {len(points)} 个返回顶点与各维区间")


def agent(command):
    item=command["item"]
    tool=item.split(":")[0]
    if tool not in {"weights","finite","scenario","ols","python","lean"} or item not in command["spec"]["items"]:
        raise ValueError("工具未获授权")
    start=now()
    if tool=="python" and not command.get("primary"):
        raise ValueError("缺少上游见证")
    output=execute(command)
    if tool=="python" and command.get("verification")=="vertices":
        output["vertices"]=verify_vertices(command["spec"]["data"],command["primary"])
        output["status"]+=" · "+output["vertices"]["status"]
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
