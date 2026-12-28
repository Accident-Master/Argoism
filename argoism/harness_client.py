"""Offline NDJSON rules client v2. The Hub only accepts a matching, approved decision."""
import json
import sys


def emit(message):
    print(json.dumps(message),flush=True)


def select(plan):
    emit({"event":"tools.list"})
    intent=plan["intent"]
    dag=plan["dag"]
    done=set()
    stages=[]
    while len(done)<len(dag):
        ready={name for name,deps in dag.items() if name not in done and set(deps)<=done}
        if not ready:
            raise ValueError("依赖无效")
        stages.append(sorted(ready))
        done.update(ready)
    available=[m for m in plan["tools"] if m["id"] in plan["plugins"] and
               plan["plugins"][m["id"]]["permissions"]==["scores.read"]]
    selected=None
    if intent["selection"]=="median":
        choices=[m for m in available if m["tool"] in ("median",["median"])]
        if len(choices)!=1:
            raise ValueError("列统计工具不唯一")
        selected=choices[0]["id"]
    elif intent["selection"]=="explicit":
        selected=next(m["id"] for m in available if m["id"]==intent["plugin"])
    if not plan["input"]["rows"] or "report" not in done:
        raise ValueError("缺少输入或报告")
    if intent["method"]=="scores":
        if not selected or "metrics" not in done or done-{"dispatch","metrics","review","report"}:
            raise ValueError("列统计超出许可")
        route="scores"
    else:
        if not {"finite","python","weights:0"}<=done:
            raise ValueError("偏好识别工具不齐")
        route="preference"
    emit({"event":"route."+route})
    emit({"event":"tools.call run_plan"})
    if not json.loads(sys.stdin.readline())["accepted"]:
        raise ValueError("未批准")
    return dict(tool="run_plan",route=route,selected=selected,available=available,input=plan["input"],
                lock=plan["lock"],verified=sorted(done),stages=stages)


if __name__=="__main__":
    emit(select(json.loads(sys.stdin.readline())))
