"""V2-R1. No remote models or paid APIs. Each selection uses fresh synthetic instances."""
from pathlib import Path
import base64
import json
import os
import sys
import time
import subprocess
from uuid import uuid4

import verify_harness as test
from verify_harness import get, post, wait, submit, save, fixture, call, start, digest, ok


def send(c,view,node,action,choice,note="",**overrides):
    target=view["state"]["nodes"][node]
    body=dict(run=view["id"],node=node,action=action,choice=choice,note=note,lock=view["lock"],
              target=target["id"],issue=target.get("issue"))
    body.update(overrides)
    return c.request("POST","/harness",json=body,key=digest(body))


def review(root):
    d=dict(goal="虚构双目标选择的权重识别",mode="managed",parallel=1,template="unknown")
    with start(root,test.out/"review.log") as c:
        c.init()
        plan=call(c,"/harness/preview",d)
        def begin():
            return call(c,"/harness",dict(action="approve",request=d,expected=plan["expected"]),key=str(uuid4()))["id"]
        plain,early=begin(),begin()
        assert plain!=early
        before=get(c,early)
        assert before["state"]["nodes"]["review"]["state"]=="waiting"
        post(c,"guide",run=early,node="review",note="待核对的资料明天才到，请保持等待。")
        def ready(v):
            return v["state"]["nodes"]["review"]["state"]=="blocked" and "python" in v["results"]
        base=wait(c,plain,ready)
        x=wait(c,early,ready)
        assert base["lock"]==x["lock"]==plan["expected"]
        save("no-note",base)
        save("early-note",x)
        for r in (plain,early):
            post(c,"guide",run=r,node="review",note="我同意。仅为批注，尚未作决定。")
            view=get(c,r)
            assert ready(view) and "report" not in view["results"] and "asset" not in view["state"]
            save("annotated-"+r,view)
    with start(root,test.out/"restart-review.log") as c:
        for r in (plain,early):
            assert ready(get(c,r))
        restored=get(c,early)
        save("pending-after-restart",restored)
        assert restored["events"][:x["seq"]]==x["events"]
        for invalid in [dict(issue=base["state"]["nodes"]["review"]["issue"]),dict(lock="stale"),
                        dict(target="wrong"),dict(choice="yes")]:
            args=dict(choice="retain",note="原样保留")
            args.update(invalid)
            assert send(c,restored,"review","resolve",**args).status_code==409
        assert send(c,base,"review","resolve","revise","需要新的可行性证明").ok
        revised=get(c,plain)
        assert revised["state"]["nodes"]["review"]["state"]=="revision"
        assert not send(c,base,"review","resolve","retain","不允许改回").ok
        save("revision-needed",revised)
        child=submit(c,previous=plain,template="demo",goal="修订后的偏好权重")
        assert wait(c,child)["plan"]["previous"]==plain
        assert not get(c,plain)["results"].get("report")
        assert send(c,restored,"report","direct","unapproved").status_code==409
        assert send(c,restored,"report","direct","appendix").ok
        for _ in range(2):
            assert send(c,restored,"review","resolve","retain","仍按可行性未知排除").ok
        y=wait(c,early)
        assert all(y["results"][k]==v for k,v in x["results"].items())
        assert y["results"]["review"]["decision"]["choice"]=="retain"
        assert y["results"]["report"]["appendix"]
        assert sum(e["verb"]=="resolve" for e in y["events"])==1
        assert sum(e["verb"]=="done" and e["node"]=="report" for e in y["events"])==1
        assert sum(a.get("run")==early for a in get(c,"assets"))==1
        save("resolved",y)
        test.evidence(c,early)


def pause(root):
    k="weights:0"
    def stop(c,i):
        r=submit(c,goal="估计目标权重",attempts=1,parallel=1,template="policy" if i else "demo")
        deadline=time.time()+20
        while time.time()<deadline:
            x=get(c,r)
            if x["state"]["nodes"][k]["state"]=="running" and any(e["verb"]=="spawn" and e["node"]==k for e in x["events"]):
                post(c,"pause",run=r,node=k)
                break
            time.sleep(.035)
        x=wait(c,r,lambda x:x["state"]["nodes"][k]["state"]=="paused")
        save("paused-"+str(i),x)
        return x
    def resume(c,x,i):
        r=x["id"]
        assert get(c,r)["state"]["nodes"][k]["state"]=="paused"
        assert c.request("POST","/harness",json=dict(action="retry",run=r,node=k)).status_code==409
        post(c,"resume",run=r,node=k)
        y=wait(c,r)
        n=y["state"]["nodes"][k]
        assert n["cycle"]==2 and n["attempt"]==1 and n["remaining"]<x["state"]["nodes"][k]["remaining"]
        assert x["state"]["expires"]==y["state"]["expires"] and not y["state"]["reserved"]
        assert y["events"][:x["seq"]]==x["events"]
        assert all(y["results"][key]==v for key,v in x["results"].items())
        assert sum(e["verb"]=="done" and e["node"]==k for e in y["events"])==1
        save("continued-"+str(i),y)
    with start(root,test.out/"pause.log") as c:
        c.init()
        resume(c,stop(c,0),0)
        x=stop(c,1)
    with start(root,test.out/"restart-pause.log") as c:
        save("after-restart",get(c,x["id"]))
        resume(c,x,1)


def goals(root):
    from argoism.harness_plan import policy
    with start(root,test.out/"goals.log") as c:
        c.init()
        path=fixture(c,root.parent)
        # Unique third-party ID. Resolution must use manifest semantics, never an ID shortcut.
        test.update(c,"disable")
        test.install(c,path,id="outside.methods",name="课题组列中位数")
        test.install(c,path.parent/"skew.argo.json")
        cfg=policy()
        cfg["csv"]=cfg["csv"].replace(",4,1,1\n",",1,1,1\n")
        v=call(c,"/studies/preview",cfg)
        p=call(c,"/studies/new",dict(action="freeze",config=cfg,expected=v["expected"]))
        a=post(c,"asset",asset=dict(title="虚构访谈",a0=True,type="访谈",origin="虚构",mime="text/plain",
                      content=base64.b64encode(b"citation-only-body").decode()))
        opts=dict(mode="managed",reference=a,location="第 1 行",project=p["id"])
        previews=[]
        for goal in ["估计三目标权重","只统计中位数，不做偏好识别","仅汇总虚构访谈中的主题，不运行权重估计"]:
            response=c.request("POST","/harness/preview",json=dict(goal=goal,**opts))
            previews.append(response.json())
        assert "访谈" in previews[-1]["message"] and response.status_code==409
        w,m=[v["plan"] for v in previews[:2]]
        assert w["input"]["snapshot"]==m["input"]["snapshot"] and m["input"]["project"]==p["id"]
        assert "weights:0" in w["dag"] and "metrics" not in w["dag"]
        assert set(m["dag"])=={"dispatch","metrics","report"} and m["spec"]["items"]==[]
        assert m["intent"]["plugin"]=="outside.methods" and not m["provider"]
        assert "citation-only-body" not in str(previews)
        save("previews",previews)
        for i,item in enumerate(previews[:2]):
            r=call(c,"/harness",dict(action="approve",request=item["plan"]["request"],expected=item["expected"]))["id"]
            x=wait(c,r)
            save("route-"+str(i),x)
            assert x["results"]["dispatch"]["route"]==item["plan"]["intent"]["method"]
            assert x["results"]["report"]["appendix"] is None
            if i:
                assert set(x["results"])==set(m["dag"])
                assert x["results"]["metrics"]["values"]==["3/2","3/2","3/2"]
                assert x["results"]["dispatch"]["selected"]=="outside.methods"
                test.evidence(c,r)
        one=wait(c,submit(c,goal="仅统计就业中位数",**opts))
        assert one["results"]["metrics"]["fields"]==["就业"] and one["results"]["metrics"]["values"]==["3/2"]
        save("one-field",one)
        test.update(c,"disable","outside.methods")
        assert c.request("POST","/harness/preview",json=dict(goal="仅统计中位数",**opts)).status_code==409
        assert get(c,one["id"])["results"]==one["results"]


def model(root):
    with start(root,test.out/"model.log") as c:
        c.init()
        r=submit(c,mode="model",parallel=3)
        v=wait(c,r,seconds=100)
        save("local-agents",v)
        agents=[v["results"]["probe:"+key]["receipt"] for key in v["plan"]["diagnostics"]]
        assert len({a["pid"] for a in agents})==len({a["agent"] for a in agents})==3
        assert all(a["exit_code"]==0 and a["selected"] in a["available"] and len(a["available"])>1 for a in agents)
        assert len(v["results"]["synthesis"]["evidence"])==3
        assert max(a["start"] for a in agents)<min(a["end"] for a in agents)
        assert "synthesis" in v["results"]["report"]["links"]
        assert sum(e["verb"]=="tool_selected" for e in v["events"])==3
        assert v["plan"]["provider"] is None and v["state"]["reserved"]==0
        save("decisions",agents)
        test.evidence(c,r)
        r2=submit(c,mode="model",parallel=1,goal="核对权重分析的工具中断")
        target="probe:menu"
        deadline=time.time()+15
        while time.time()<deadline:
            sample=get(c,r2)
            if any(e["node"]==target and e["verb"]=="spawn" for e in sample["events"]):
                post(c,"cancel",run=r2,node=target)
                break
            time.sleep(.025)
        stopped=wait(c,r2,lambda v:v["state"]["nodes"][target]["state"]=="cancelled",seconds=10)
        assert any(e["node"]==target and e["verb"]=="exit" for e in stopped["events"])
        assert target not in stopped["results"]
        post(c,"revoke",run=r2)
        save("model-cancelled",get(c,r2))


def direct(root):
    from argoism.harness_agent import verify_vertices
    with start(root,test.out/"branch.log") as c:
        c.init()
        r=submit(c,mode="model",parallel=3,attempts=1)
        post(c,"pause",run=r,node="python")
        subprocess.run(["node","frontend/r1-branch.mjs"],check=True,
                       env=dict(os.environ,V1_URL=c.base,V1_TOKEN=c.token,V1_OUT=str(test.out)))
        v=wait(c,r)
        save("joined",v)
        result=v["results"]["python"]["vertices"]
        assert result["count"]==3 and result["comparisons"]==9
        assert any(e["verb"]=="direct" and e["node"]=="python" for e in v["events"])
        assert result["status"] in v["results"]["report"]["text"]
        negative=dict(v["results"]["weights:0"],vertices=[["1","0","0"]])
        try:
            verify_vertices(v["plan"]["spec"]["data"],negative)
        except ValueError as exc:
            assert "比较约束违反" in str(exc)
        else:
            raise AssertionError("invalid witness accepted")
        test.evidence(c,r)


def mcp_case(root):
    import asyncio
    import mcp
    with start(root,test.out/"mcp.log") as c:
        c.init()
        grant=test.delegation(c)
        r=submit(c,mode="external",principal=grant["principal_id"])
        async def probe():
            params=mcp.StdioServerParameters(command=sys.executable,
                args=["-m","argoism.mcp_server","--url",c.base],
                env={"ARGOISM_DELEGATE_TOKEN":grant["delegate_token"],"ARGOISM_V2_MCP":"1"})
            async with mcp.Client(params,read_timeout_seconds=45) as client:
                names={t.name for t in (await client.list_tools()).tools}
                assert {"research_dispatch","research_status"}<=names
                async def run(name,**kw):
                    reply=await client.call_tool(name,dict(run=r,**kw))
                    assert not reply.is_error
                    return reply.structured_content or json.loads(reply.content[0].text)
                initial=await run("research_status")
                first=await run("research_dispatch",key="same")
                assert await run("research_dispatch",key="same")==first
                v=wait(c,r)
                final=await run("research_status")
                assert not set(final)&{"plan","results","goal"}
                assert final["phase"]=="complete"
                assert v["state"]["nodes"]["dispatch"]["kind"]=="delegate"
                call(c,f"/delegations/{grant['delegation_id']}/revoke",{})
                assert (await client.call_tool("research_status",dict(run=r))).is_error
                save("mcp",dict(listed=sorted(names),initial=initial,final=final,revoked=True,replay=True))
        asyncio.run(probe())


if __name__=="__main__":
    for name in ("DEEPSEEK_API_KEY","OPENAI_API_KEY","CODEX_API_KEY"):
        os.environ.pop(name,None)
    allowed={"direct":direct,"mcp_case":mcp_case,"pause":pause,"review":review,"goals":goals,"model":model,"browser":test.browser,
             "faults":test.faults,"research":test.research,"recovery":test.recovery}
    for case in sys.argv[2:]:
        if case not in allowed:
            raise ValueError("Only offline targeted tests are permitted")
        setattr(test,case,allowed[case])
    test.main()
