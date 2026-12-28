"""Isolated CLI exercise. Only the fixture / test Owner uses HTTP. No GUI input."""
import asyncio, json, os, subprocess, sys, tempfile, threading, time, uuid
from pathlib import Path
import httpx2 as httpx, uvicorn
from argoism.api import create_app
from argoism.core import now
from argoism.r6_lab import create

OUT=Path(sys.argv[1])
OUT.mkdir(exist_ok=False)
def save(name,data):
    (OUT/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")

def key():
    return uuid.uuid4().hex

def owner(path,q=None,**kwargs):
    r=http.request("GET" if q is None and not kwargs else "POST",path,json=q,
                   headers={"Authorization":"Bearer "+token,"Idempotency-Key":key()},**kwargs)
    assert r.status_code==200,(path,r.status_code,r.text[:250])
    return r.json()

def city():
    raw=b"code,year,value\n001,2020,10\n001,2021,14\n001,2023,19\n002,2020,20\n002,2021,\n002,2022,23\n003,2020,8\n003,2021,6\n003,2022,9\n"
    (OUT/"city.csv").write_bytes(raw)
    t=owner("/uploads/stage?access_tier=A0&synthetic=true",files={"file":("city.csv",raw,"text/csv")})
    ds=owner("/datasets/import",dict(file_token=t["file_token"],name="虚构城市年度指标",data_layer="D1",
        access_tier="A0",synthetic=True,grain="panel",key_spec={"key_fields":["code","year"]},source_note="R6 synthetic"))
    oid=owner("/identity")["principal_id"]
    sj=ds["snapshot_id"]
    ss=owner("/sessions",dict(purpose="city",bindings=[dict(dataset_id=ds["dataset_id"],snapshot_id=sj)]))
    return owner("/grants",dict(principal_id=oid,session_id=ss["session_id"],snapshot_id=sj,capability="compute",
        selector=dict(columns=["code","year","value"],key_filters=[],purpose="city",destination="local"),
        purpose="city",destination="local",expires_at=now(3600)))["grant_id"]

class Agent:
    def __init__(self,alias):
        self.p=subprocess.Popen([sys.executable,"-m","argoism.r6_client","--alias",alias],
              stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding="utf8")
        children.append(self.p)
        self.alias=alias
        self.id=self.send("connect")["actor"]
    def send(self,op,**q):
        data=dict(op=op,**q)
        self.p.stdin.write(json.dumps(data)+"\n")
        self.p.stdin.flush()
        value=json.loads(self.p.stdout.readline())
        print(self.alias,op,value.get("version"),value.get("error_code","ok"),flush=True)
        if value.get("window"):
            windows.add(value["window"].get("pid"))
            print(value["window"])
        return value

async def mcp(task):
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client, StdioServerParameters
    async with stdio_client(StdioServerParameters(command=sys.executable,args=["-m","argoism.r6_client","--mcp","--alias","Alpha"],env=dict(os.environ))) as (r,w):
        async with ClientSession(r,w) as session:
            await session.initialize()
            for op in ("status","approve"):
                result=await session.call_tool("research",dict(op=op,arguments={"id":task}))
                data=json.loads(result.content[0].text)
                print("stdio",op,data.get("id"),data.get("error_code"))
                assert (data.get("id")==task if op=="status" else data.get("error_code")=="DENIED")

PY="""import csv,json,collections
try:
    with open('../input.csv','ab'):
        raise AssertionError("writable projection")
except PermissionError:
    pass
rows=list(csv.DictReader(open('../input.csv',encoding='utf-8-sig')))
keys={(r['code'],r['year']) for r in rows}
assert len(keys)==len(rows) and ('001','2020') in keys
years=sorted({r['year'] for r in rows})
print(json.dumps({'keys':len(keys),'missing':{y:sum(not r['value'] for r in rows if r['year']==y) for y in years}}))
"""
DO="""import delimited using "../input.csv", clear varnames(1) stringcols(1)
isid code year
assert strlen(code)==3
sort code year
by code: gen change=value-value[_n-1] if year==year[_n-1]+1
quietly summarize change
local n=r(N)
local s=r(sum)
file open f using "result.json", write text replace
file write f "{" _char(34) "n" _char(34) ": " "`n'" ", " _char(34) "sum" _char(34) ": " "`s'" "}"
file close f
"""
def node(k,title,engine,source,deps=()):
    return dict(id=k,title=title,question=title,engine=engine,source=source,deps={x:"table" for x in deps},
                output="table",success="非空 JSON，人工复核",seconds=60,seed=1)

def exercise():
    grant=city()
    a,b=Agent("Alpha"),Agent("Beta")
    g=a.send("goal",goal="核对城市年度缺失与相邻年份变化",key=key(),version=0)
    assert g["window"]["ok"]
    task=g["id"]
    attach=a.send("attach",id=task)
    assert attach["window"]["pid"]==g["window"]["pid"]
    def status():
        return a.send("status",id=task)
    def admin(op,**args):
        data=owner("/r6",dict(schema="research.v1",op="status",id=task))
        if op=="status":return data
        return owner("/r6",dict(schema="research.v1",op=op,id=task,version=data["version"],key=key(),**args))
    def act(op,agent=a,**args):
        q=dict(id=task,version=status()["version"],key=key(),**args)
        result=agent.send(op,**q)
        if result.get("error_code")=="STALE":
            q.update(version=status()["version"])
            result=agent.send(op,**q)
        assert not result.get("error_code"),result.get("message")
        return result
    admin("bind",agents=[a.id,b.id],grant=grant,scope="城市面板，探索可比性",flexible=True,limits=dict(calls=9))
    asyncio.run(mcp(task))
    nodes=[node("audit","主键与缺失","Python",PY),node("change","相邻年变化","Stata",DO),
           node("collect","汇合","join","",["audit","change"])]
    def plan(change,target="年度可比城市"):
        return act("plan",nodes=nodes,target=target,assumptions="缺失不填零，断年不比较",reason=change,change=change)
    plan("first")
    assert a.send("preflight",id=task)["phase"]=="draft"
    assert a.send("search",id=task,query="code")["fields"]
    pr=act("request")
    admin("approve",digest=pr["proposal"],confirm=True)
    act("start")
    def lease(k,agent=a):
        return act("claim",agent,node=k)["state"][k]["lease"]
    def run(k,l,agent=a):
        return act("run",agent,node=k,lease=l)
    def wait():
        for _ in range(150):
            r=admin("status")
            if all(x["status"]!="running" for x in r["state"].values()):
                save("current.json",r)
                print("receipts",[(x["node"],x["status"],str(x.get("result",{}).get("diagnosis"))[:60]) for x in r["attempts"]])
                return r
            time.sleep(.6)
        raise TimeoutError
    old=lease("audit")
    admin("take");admin("return")
    assert a.send("run",id=task,key=key(),version=status()["version"],node="audit",lease=old)["error_code"]=="STALE_LEASE"
    l=lease("audit")
    q=act("ask",node="audit",lease=l,note="是否保留空值",impact="影响完整性",recommendation="保留")["questions"]["audit"]
    admin("defer",node="audit",question=q["id"])
    admin("answer",node="audit",question=q["id"],choice="keep")
    x=lease("audit");y=lease("change",b)
    act("progress",node="audit",lease=x,note="正在检查唯一性")
    run("audit",x);run("change",y,b)
    r=wait()
    assert r["spent"]==2 and all(t["status"]=="done" for t in r["attempts"])
    p={t["node"]:t["result"]["payload"] for t in r["attempts"]}
    assert p=={"audit":{"keys":9,"missing":{"2020":0,"2021":1,"2022":0,"2023":0}},"change":{"n":3,"sum":5}},p
    receipt=r["state"]["change"]["receipt"]
    admin("release",expected_revision=r["revision"],execution_revision=r["attempts"][1]["revision"],node="change",receipt=receipt,summary="三对相邻年，变化合计 5")
    assert status()["released"][receipt].endswith("5")
    assert "result" not in status()["attempts"][0]
    managed=subprocess.run([sys.executable,"-m","argoism.r6_client","--alias","Alpha","--managed",task],
                           stdout=subprocess.PIPE,timeout=50,check=True)
    assert json.loads(managed.stdout)["state"]["collect"]["status"]=="done"
    print("managed join done")
    cursor=status()["version"]
    save("original.json",admin("status"))
    i=admin("instruct",expected_revision=status()["revision"],note="先检查年份断档")["instructions"][0]
    for v in ("read","working"):
        act("ack",instruction=i["id"],state=v)
    nodes.insert(0,node("gap","断档检查","Python","raise ValueError('exercise')"))
    nodes.append(node("report","合并两路核对表","Python",
        """import json
d=json.load(open('../dependencies.json'))
print(json.dumps({'keys':d['audit']['keys'],'missing':d['audit']['missing'],'pairs':d['change']['n'],'total':d['change']['sum']}))
""",["audit","change"]))
    plan("supplement")
    run("gap",lease("gap"))
    assert wait()["state"]["gap"]["status"]=="failed"
    nodes[0]["source"]=PY.split("print(")[0]+"""print(json.dumps({'gaps':sum(int(y)>min(int(z) for c,z in keys if c==code) and (code,str(int(y)-1)) not in keys for code,y in keys)}))"""
    plan("repair")
    run("gap",lease("gap"))
    r=wait()
    assert r["attempts"][-1]["result"]["payload"]["gaps"]==1
    assert r["spent"]==4 and r["state"]["audit"]["status"]=="reused"
    act("ack",instruction=i["id"],state="completed")
    run("report",lease("report"))
    r=wait()
    assert r["attempts"][-1]["result"]["payload"]==dict(**p["audit"],pairs=3,total=5)
    assert r["spent"]==5
    resumed=Agent("Alpha")
    assert resumed.id==a.id
    events=resumed.send("events",id=task,after=cursor)["events"]
    assert [e["seq"] for e in events]==list(range(cursor+1,r["version"]+1))
    save("resumed.json",events)
    save("repaired.json",r)
    excess=a.send("plan",id=task,key=key(),version=r["version"],nodes=nodes+[node("extra","超预算","Python",PY)],
                  target="更改样本",assumptions="缺失不填零，断年不比较",reason="超预算")
    assert excess["error_code"]=="BLOCKED" and "次数不足" in excess["message"]
    assert plan("broader","更改样本")["phase"]=="draft"
    assert a.send("claim",node="audit",version=status()["version"],id=task,key=key())["error_code"]=="BLOCKED"
    assert act("request")["phase"]=="review"
    admin("reject",note="原样本不变")
    act("start")
    admin("archive")
    assert a.send("claim",node="audit",version=status()["version"],id=task,key=key())["error_code"]=="BLOCKED"
    save("archived.json",admin("status"))
    task=a.send("goal",goal="单独撤权检查",key=key(),version=0)["id"]
    windows.add(a.send("attach",id=task)["window"]["pid"])
    admin("bind",agents=[a.id],grant=grant,scope="不执行")
    admin("revoke")
    assert status()["error_code"]=="DENIED"
    print("PASS")

children=[]
windows=set()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
    root=Path(tmp)/"lab"
    port,rid=create(root)
    token=(root/"inst"/"owner.token").read_text().strip()
    server=uvicorn.Server(uvicorn.Config(create_app(root/"inst"),host="127.0.0.1",port=port,access_log=False))
    t=threading.Thread(target=server.run,daemon=True);t.start()
    while not server.started:time.sleep(.05)
    with httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1",timeout=120,trust_env=False) as http:
        try: exercise()
        finally:
            for p in children:
                p.stdin.close()
                p.wait(10)
            import psutil
            for pid in windows:
                if pid and psutil.pid_exists(pid):
                    p=psutil.Process(pid)
                    cmd=" ".join(p.cmdline()).casefold()
                    if p.name().casefold()=="argohost.exe" and "--profile lab" in cmd and "webview2_profile" in cmd:
                        p.terminate()
                        p.wait(8)
            server.should_exit=True;t.join(10)
