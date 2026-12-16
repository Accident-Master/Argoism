"""Offline NDJSON research client v1. No Hub or provider credential."""
import json
import sys

if __name__=="__main__":
    plan=json.loads(sys.stdin.readline())
    done=set()
    print(json.dumps({"event":"tools.list"}),flush=True)
    for name,requires in plan["dag"].items():
        if not set(requires)<=plan["dag"].keys():
            sys.exit(2)
    while len(done)<len(plan["dag"]):
        ready={name for name,deps in plan["dag"].items() if name not in done and set(deps)<=done}
        if not ready:
            sys.exit(3)
        done.update(ready)
    if "run_plan" not in plan["tools"] or not {"report","python","weights:0"}<=done:
        sys.exit(4)
    print(json.dumps({"event":"tools.call run_plan"}),flush=True)
    if not json.loads(sys.stdin.readline())["accepted"]:
        sys.exit(5)
    print(json.dumps({"tool":"run_plan","lock":plan["lock"],"verified":sorted(done)}))
