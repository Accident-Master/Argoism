"""Local intent policy. One durable queue: r6.study.v1 and its immutable attempts."""
import base64
import csv
import io
import json
import re
from pathlib import Path

from . import access, datasets, tabular, r6, r61
from .access_contracts import Session, Grant
from .auth import owner, identity
from .contracts import ImportDataset
from .core import Problem, now, sha, digest
from .mixed_records import Records
from .study_service import actor_for

SOURCE="r63.personal.v1"
CONTROL="r63.control.v1"
CLIENT="r63.client.v1"
DRAFT="r63.desk.v1"
OPS="catalog submit task pause_all resume_all pause_one resume_one cancel_task update comment results materials save_draft read_draft bind_client unlink register fixed reference assign_client retry_materials".split()
OWNER_ONLY={"register","bind_client","unlink","read_draft","save_draft","resume_all","resume_one",
            "cancel_task","fixed","reference","assign_client"}
check=r6.check


def policy(s):
    record=s.latest(CONTROL,s.owner)
    return record["body"] if record else {"paused":False,"epoch":0}


def locked(s):
    return policy(s)["paused"]


def executing(b):
    return any(st["status"]=="running" for st in b["state"].values())


def register(ledger,auth,q):
    """Use normal upload, DVC, dictionary, workspace, journal and compute-grant checks.
    Version families preserve input files as independent immutable D1 datasets."""
    with ledger.connection() as sql:
        principal=owner(identity(sql,auth))
    check(q.get("classification")=="synthetic_A0","练习环境仅接收明确指定的虚构 A0 面板","DENIED")
    name=q["name"]
    check(re.fullmatch(r"[^/\\:\x00]{1,148}\.csv",name,re.I),"请添加 UTF-8 CSV 文件")
    raw=base64.b64decode(q["content"],validate=True)
    fields=next(csv.reader(io.StringIO(raw.decode("utf-8-sig"))),[])
    keys=q.get("keys") or [next((f for f in fields if f.lower() in choices),"") for choices in
                           (("code","firm","firm_id","id","企业代码","企业编号"),("year","年度","年份"))]
    check(len(keys)==len(set(keys))==2 and all(keys),"缺少企业及年份主键，请明确指定两列")
    names,rows=tabular.read_csv(raw,keys)
    check(bool(rows) and all(re.fullmatch("[0-9]{4}",k[1]) for k in rows),"年份请使用四位年度，主键不能为空")
    family=digest([principal.id,name.casefold(),keys])
    units=q.get("units",{})
    check(isinstance(units,dict) and all(k in names and isinstance(v,str) for k,v in units.items()),"请核对变量单位")
    key=digest([family,sha(raw)]+([units] if units else []))
    def existing(s):
        return next((a["body"] for a in s.history(SOURCE) if a["body"]["id"]==key),None)
    with ledger.connection() as sql:
        found=existing(Records(sql,principal))
        if found:return found
    file=datasets.stage(ledger,auth,key,name,raw,True)
    meta=ImportDataset(file_token=file["file_token"],name=name,data_layer="D1",access_tier="A0",
        synthetic=True,grain="panel",key_spec=dict(key_fields=keys),columns_meta={k:dict(unit=v) for k,v in units.items()},
        source_note="自管本地 · 来源未核实 · 虚构练习 · 禁止外传")
    ds=datasets.import_dataset(ledger,auth,key,meta)
    scope="自管面板 · 本机研究 · "+name
    ref={k:ds[k] for k in ("snapshot_id","dataset_id")}
    ses=access.create_session(ledger,auth,key,Session(purpose=scope,bindings=[ref]))
    end=now(86400*30)
    g=access.create_grant(ledger,auth,key,Grant(session_id=ses["session_id"],principal_id=principal.id,
        snapshot_id=ds["snapshot_id"],capability="compute",purpose=scope,destination="local",
        selector=dict(columns=names,purpose=scope,destination="local"),expires_at=end))
    from .r5_contracts import ALLOWED_13
    fixed=None
    if set(ALLOWED_13)<=set(names):
        fixed=access.create_grant(ledger,auth,"fixed-"+key,Grant(session_id=ses["session_id"],principal_id=principal.id,
            snapshot_id=ds["snapshot_id"],capability="compute",purpose=scope,destination="local",
            selector=dict(columns=ALLOWED_13,purpose=scope,destination="local"),expires_at=end))["grant_id"]
    with ledger.connection(write=True) as sql:
        s=Records(sql,owner(identity(sql,auth)))
        found=existing(s)
        if found:return found
        old=s.latest(SOURCE,family)
        item=dict(**ds,id=key,name=name,keys=keys,fields=names,rows=len(rows),source="自管本地 · 来源未核实",fixed=fixed,
                  version=old["version"]+1 if old else 1,parent=old and old["body"]["snapshot_id"],
                  session_id=ses["session_id"],grant=g["grant_id"],hash=sha(raw),expires=end)
        s.append(SOURCE,item,stream=family,previous=old and old["id"])
        return item


def node(key,title,code,parents=()):
    return dict(id=key,title=title,question=title,deps={k:"json" for k in parents},
                engine="Python",source=code,seconds=45,seed=63,output="json",success="核验通过且可追溯")


# This is a closed grammar, not a keyword classifier. Every token must be consumed.
_GOAL=re.compile(
    r"(?:请)?(?:用我的企业面板|(?:仅用|只用|使用|用)?(?:(?P<year>[0-9]{4})年样本|全样本|全部样本))?"
    r"(?:计算|研究|分析)?(?P<x>[\w.]+?)(?:和|与)(?P<y>[\w.]+?)的"
    r"(?:(?:Pearson|皮尔逊)?相关(?:性|系数)?|关系|关联)"
    r"(?:，保留所有结果)?(?:，生成Word和图表)?[。？]?", re.I)
# Only untransformed names belong here. Derived columns require their own exact name.
_ALIASES=(("数字化","数字化转型","digital","digit","digitalization"),
          ("生产率","全要素生产率","tfp","tfp_lp","productivity"))


def specification(goal,fields):
    match=_GOAL.fullmatch(re.sub(r"\s+", "",goal))
    if not match or len(fields)<4:return
    x,y=match["x"],match["y"]
    selected=[]
    for token in (x,y):
        if re.search("[与和]",token):return
        if token in fields[2:]:
            selected.append(token)
            continue
        names=next((group for group in _ALIASES if token in group and not token.isascii()),())
        if token.isascii():names=(token.casefold(),)
        found=[c for c in fields[2:] if c.casefold() in names]
        if len(found)!=1:return
        selected.append(found[0])
    if len(set(selected))!=2:return
    if match["year"] and fields[1].casefold() not in ("year","年度","年份"):return
    return dict(columns=selected,year=match["year"],method="Pearson",missing="complete_pairs",
                controls=[],delivery="local_word_tables_figures")


def plan(goal,fields):
    spec=specification(goal,fields)
    if spec:return _pearson_nodes(spec,fields[1])


def _pearson_nodes(spec,year_key):
    pairs,year=spec["columns"],spec["year"]
    intro=f"""import csv,json,math
x,y={pairs!r}
key,year={year_key!r},{year!r}
rows=list(csv.DictReader(open('../input.csv',encoding='utf-8-sig')))
if year:rows=[r for r in rows if r[key]==year]
a=[(float(r[x]),float(r[y])) for r in rows if r[x].strip() and r[y].strip()]
n=len(a)
assert n>=4 and all(math.isfinite(v) for row in a for v in row)
"""
    data=intro+"""print(json.dumps(dict(n=n,missing=len(rows)-n)))"""
    corr=intro+"""u,v=zip(*a)
mx,my=sum(u)/n,sum(v)/n
r=sum((i-mx)*(j-my) for i,j in a)/math.sqrt(sum((i-mx)**2 for i in u)*sum((j-my)**2 for j in v))
assert abs(r)<=1+1e-10
print(json.dumps(dict(r=r,n=n)))"""
    check_code=intro+"""deps=json.load(open('../dependencies.json',encoding='utf8'))
assert n==deps['sample']['n']==deps['association']['n']
u,v=zip(*a)
b=(n*sum(i*j for i,j in a)-sum(u)*sum(v))/math.sqrt((n*sum(i*i for i in u)-sum(u)**2)*(n*sum(j*j for j in v)-sum(v)**2))
assert abs(b-deps['association']['r'])<1e-8
label='r('+x+','+y+')'
if len(label)>60:label='Pearson r'
"""
    if year:
        check_code+="""print(json.dumps({'table':{'title':year+' 年 · '+x+' 与 '+y,'unit':'Pearson r',
'sample':year+' 年 · N='+str(n),'shape':'point','note':'仅使用该年度完整数对，未加控制变量。两式复核通过，不推断因果。',
'rows':[dict(label=label,estimate=b)]}}))"""
    else:
        check_code+="""groups={}
for line in rows:
 if line[x].strip() and line[y].strip():
  groups.setdefault(line[key],[]).append((float(line[x]),float(line[y])))
out=[]
for g in groups:
 sub=[(i,j) for h in groups if h!=g for i,j in groups[h]]
 if len(sub)<3:continue
 p,q=zip(*sub)
 m,t=sum(p)/len(p),sum(q)/len(q)
 den=sum((i-m)**2 for i in p)*sum((j-t)**2 for j in q)
 if den:out.append(sum((i-m)*(j-t) for i,j in sub)/math.sqrt(den))
assert len(out)>1
print(json.dumps({'table':{'title':x+' 与 '+y+' · 描述性关联','unit':'Pearson r','sample':'N='+str(n),
'note':'两式复核通过。端点是逐年剔除与全样本的范围，不是置信区间。不能推断因果。',
'rows':[dict(label=label,estimate=b,low=min(out+[b]),high=max(out+[b]))]}}))"""
    return [node("sample","核对完整样本",data),node("association","估计相关系数",corr),
            node("verify","单年交叉复算" if year else "交叉复算与逐年检验",check_code,["sample","association"])]


def binding(s,client,ids,enabled=True):
    check(s.latest(r6.PAIR,client),"未知客户端")
    old=s.latest(CLIENT,client)
    record=dict(enabled=enabled,assets=sorted(set(ids)),at=now())
    return s.append(CLIENT,record,stream=client,previous=old and old["id"])


def allows(s,b):
    if not b.get("intent"):return True
    client=b["intent"].get("client")
    if not client:return True
    grant=s.latest(CLIENT,client)
    return bool(grant and grant["id"]==b["intent"].get("binding") and grant["body"]["enabled"])


def candidates(s,b):
    if b["agents"] or b["phase"]!="planning":return []
    return [dict(id=p["stream"],alias=p["body"]["alias"]) for p in s.heads(r6.PAIR)
            if (g:=s.latest(CLIENT,p["stream"])) and g["body"]["enabled"]
            and b["intent"]["source"] in g["body"]["assets"]]


def reference(ledger,s,gid):
    g=next((x for x in r6.sources(ledger,s) if x["grant_id"]==gid),None)
    check(g,"本机面板许可已失效","DENIED")
    prev=next((a["body"] for a in s.history(SOURCE) if a["body"]["grant"]==gid),None)
    if prev:return prev
    ref={k:g[k] for k in ("session_id","snapshot_id","grant_id")}
    projection=r6.assets.materialize_asset_grant(ledger,s,s.actor,ref)
    key=digest(["reference",s.owner,ref])
    body=dict(id=key,name=g["dataset_name"],keys=g["key_fields"],fields=[x["name"] for x in g["columns"]],
              rows=projection["count"],version=1,source="已登记资产 · 沿用原投影",
              snapshot_id=g["snapshot_id"],session_id=g["session_id"],grant=gid,expires=g["expires_at"])
    s.append(SOURCE,body,stream=key)
    return body


def compile_plan(ledger,s,b,q,who):
    nodes=q.get("nodes")
    if nodes is None:
        numeric={k["name"] for k in b["fields"] if k["role"]=="numeric"}
        # Resolve explicit names before filtering, so an unusable named column
        # cannot silently fall through to another numeric column.
        fields=b["keys"]+[k["name"] for k in b["fields"] if k["role"]!="key"]
        spec=specification(b["goal"],fields)
        if spec and not numeric.issuperset(spec["columns"]):spec=None
        reason="本机仅处理两列完整数对的 Pearson 相关。样本、方法、字段或交付要求需客户端确认。"
        if not spec and _GOAL.fullmatch(re.sub(r"\s+", "",b["goal"])):
            reason="目标列缺失、不可用或有歧义，请客户端核对列名及变量口径。"
        if spec and not (q.get("methods") or q.get("protocol") or q.get("assumptions")):
            payload=r6.projection(ledger,s,b)
            pairs=spec["columns"]
            rows=csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
            years=[r[fields[1]] for r in rows if (not spec["year"] or r[fields[1]]==spec["year"])
                   and all(r[k].strip() for k in pairs)]
            if len(years)>=4 and (spec["year"] or len(set(years))>=2):
                nodes=_pearson_nodes(spec,fields[1])
            else:
                reason="所选范围的完整数对或可复核年度不足，请客户端核对样本。"
    if nodes is None:
        # Previous plans and receipts stay in changes/attempts and immutable history.
        b.update(phase="planning",state={},signatures={},planning_reason=reason)
        b.pop("plan",None)
        return
    b.pop("planning_reason",None)
    change=dict(nodes=nodes,target=b["goal"],reason=q.get("reason","用户明确启动"),
                assumptions=q.get("assumptions","本机探索 · 不推断因果"),change=q.get("change","initial"))
    if q.get("protocol"):change["protocol"]=q["protocol"]
    r6.propose(ledger,s,b,change,who)
    if b.get("pending"):
        r6.adopt(b,False)
    b["phase"]="active"


def submit(ledger,s,who,grant,source,q):
    key=q["key"]
    check(isinstance(key,str) and 0<len(key)<=120,"需要稳定请求标识")
    task=digest(["r63",s.owner,who,key])
    rec=s.latest(r6.K,task)
    if rec:
        check(rec["body"]["intent"]["request"]==digest(q),"同一请求不能更改研究内容")
        return rec["body"]
    goal=q["goal"].strip()
    check(0<len(goal)<=2000 and not set(q)-set("op schema key goal source nodes assumptions protocol methods".split()),
          "请仅指定研究目标、数据与研究程序")
    check(not re.search("上传|外发|付费|删除原|公开发布",goal),"外发、费用或覆盖不在本机研究范围内","DENIED")
    b=dict(id=task,goal=goal,phase="planning",revision=0,spent=0,events=[],changes=[],attempts=[],state={},
           questions={},instructions=[],released={},requests={},agents=[who] if grant else [],
           dispatch="auto",delivery=dict(materials=True,export=True),methods={x["id"]:x["body"] for x in
             s.heads(r6.assets.METHOD) if x["id"] in q.get("methods",[])},
           intent=dict(request=digest(q),source=source["id"],workspace=source["session_id"],at=now(),
                       client=who if grant else None,binding=grant and grant["id"]))
    r6.attach(ledger,s,b,dict(grant=source["grant"],scope=goal,flexible=True,limits=dict(calls=16)))
    check(b["asset"]["snapshot_id"]==source["snapshot_id"],"引用版本已变化")
    b.update(approved_at=now(),until=source["expires"])
    selected=[z for z in s.heads(CLIENT) if not grant and z["body"]["enabled"] and source["id"] in z["body"]["assets"]]
    if len(selected)==1:
        own_client=selected[0]
        # A device binding permits work on its granted snapshots only.
        b["agents"]=[own_client["stream"]]
        b["intent"].update(client=own_client["stream"],binding=own_client["id"])
    compile_plan(ledger,s,b,q,who)
    r6.save(s,None,b,who,"submit",note="用户意图 · 本机计算与归档")
    return b


def describe(s,b):
    from .material62 import KIND
    why=r6.valid(s,b)
    from . import paper_jobs
    terminal=b["phase"] in r6.FINAL
    completed=bool(b["state"]) and all(st["status"] in r6.SUCCESS for st in b["state"].values())
    failures=[k for k,st in b["state"].items() if st["status"] in ("failed","blocked","cancelled")]
    paper=s.latest(KIND,digest(["study",b["id"]])) if completed and not why and not terminal else None
    ready=bool(paper and paper["body"]["revision"]==b["revision"])
    job=paper_jobs.current(s,b) if completed and not why and not terminal and not ready else None
    job_state=job["body"]["state"] if job else None
    # A crashed renderer cannot keep an individually suspended study draining forever.
    active=executing(b) or (job_state=="running" and job["body"]["until"]>now())
    paused=bool(b.get("suspended") or b["phase"]=="paused")
    blocked=locked(s) or paused
    unknown=bool(r61.unknown(b))
    planning=b["phase"]=="planning"
    if terminal:stage="已停止"
    elif why:stage=why
    elif unknown:stage="等待对账"
    elif ready:stage="已完成"
    elif blocked:stage="暂停中" if active else "已暂停"
    elif planning:stage="等待研究客户端提交方案"
    elif failures:stage="等待客户端修正"
    elif job_state=="failed":stage="排版失败"
    elif job_state=="retrying":stage="等待重试排版"
    elif completed:stage="整理图表" if r6.ev.export_mode(b)=="results" else "等待补充结构化表格"
    elif b["phase"]!="active":stage="已暂停"
    else:stage="正在估计" if active else "正在检查数据"
    retry=job["id"] if job_state=="failed" and not blocked else None
    return dict(id=b["id"],goal=b["goal"],stage=stage,version=len(b["events"]),paused=paused,
                revision=b["revision"],running=active,finished=completed,materials=ready,blocked=why,
                planning=planning,reason=b.get("planning_reason") if planning and not why else None,
                can_pause=not (why or unknown or terminal or paused or ready),
                can_resume=paused and not (why or unknown or terminal or active or locked(s)),
                publication=job_state,error=job and job["body"].get("error"),retry_ticket=retry,
                waiting=failures,spent=b["spent"],next="materials" if ready else "retry_materials" if retry else
                "update" if planning or failures else "task")


def principal(sql,auth,token):
    check(bool(auth)!=bool(token),"请使用单一身份","DENIED")
    if auth:return Records(sql,owner(identity(sql,auth))),"Owner",None
    check(len(token)==64,"请绑定当前设备","DENIED")
    oid=sql.execute("SELECT id FROM principals WHERE kind='owner' AND state='active'").fetchone()
    check(oid,"请先创建个人空间")
    s=Records(sql,actor_for(sql,oid[0]))
    who=digest(token)
    grant=s.latest(CLIENT,who)
    check(grant and grant["body"]["enabled"],"本机研究客户端未绑定或已撤销","DENIED")
    return s,who,grant


def handle(ledger,q,auth,token):
    check(not ledger.team and q.get("schema")==r6.VERSION,"请使用对应工作区")
    op=q["op"].removeprefix("flow.")
    check(op in OPS,"未知研究操作")
    check(len(r6.canonical(q))<=(23*1024*1024 if op=="register" else 300000),"请求过大")
    if op=="register":
        check(auth and not token,"添加文件须由本机研究员选择","DENIED")
        return register(ledger,auth,q)
    with ledger.connection(write=True) as sql:
        s,who,grant=principal(sql,auth,token)
        own=who=="Owner"
        check(own or op not in OWNER_ONLY,"需要研究员身份","DENIED")
        control=policy(s)
        def visible(b):
            return b.get("intent") and (own or (who in b["agents"] and not r6.valid(s,b) and b["phase"]!="revoked"))
        if op in ("pause_all","resume_all"):
            check(own or op=="pause_all","只有研究员能恢复全局执行","DENIED")
            if op=="resume_all":check(q.get("epoch")==control["epoch"],"暂停版本已变化")
            prev=s.latest(CONTROL,s.owner)
            check(q.get("epoch")==control["epoch"],"请先刷新暂停状态")
            new=dict(paused=op=="pause_all",epoch=control["epoch"]+1,by=who,at=now())
            s.append(CONTROL,new,stream=s.owner,previous=prev and prev["id"])
            return new
        if op in ("bind_client","unlink"):
            check(own,"仅研究员可修改信任","DENIED")
            ids=q.get("assets",[]) if op=="bind_client" else []
            check(set(ids)<={x["body"]["id"] for x in s.history(SOURCE)},"引用不存在")
            return binding(s,q["agent"],ids,op=="bind_client")["body"]
        if op in ("read_draft","save_draft"):
            from .r6_client import protect
            check(own,"草稿仅本人可见","DENIED")
            project=q.get("id") or "home"
            if project!="home":
                rec=s.latest(r6.K,project)
                check(rec and not r6.valid(s,rec["body"]),"草稿不可用","DENIED")
            key=digest([s.owner,project])
            d=s.latest(DRAFT,key)
            if op=="save_draft":
                value={k:str(q.get(k,""))[:2000] for k in ("text","node","source","intentKey")}
                encrypted=protect(json.dumps(value).encode(),True)
                s.append(DRAFT,dict(box=base64.b64encode(encrypted).decode()),stream=key,previous=d and d["id"])
                return dict(saved=True)
            return json.loads(protect(base64.b64decode(d["body"]["box"]),False)) if d else {}
        if op=="reference":return reference(ledger,s,q["grant"])
        if op=="catalog":
            sources=[a["body"] for a in s.history(SOURCE) if own or a["body"]["id"] in grant["body"]["assets"]]
            eligible=r6.sources(ledger,s)
            allowed={g["grant_id"] for g in eligible}
            known={a["grant"] for a in sources} | {a.get("fixed") for a in sources}
            items=[describe(s,a["body"]) for a in reversed(s.heads(r6.K)) if visible(a["body"])]
            return dict(tools=["flow."+x for x in OPS if own or x not in OWNER_ONLY],
                references=[dict(name=g["dataset_name"],grant=g["grant_id"],snapshot=g["snapshot_id"])
                            for g in eligible if g["grant_id"] not in known] if own else [],
                control=control,agent=who,studies=items,sources=[{k:a[k] for k in
                ("id","name","version","keys","rows","fields","snapshot_id","source","expires")} for a in sources if a["grant"] in allowed],
                clients=[dict(id=x["stream"],alias=x["body"]["alias"],policy=(s.latest(CLIENT,x["stream"]) or {}).get("body"))
                         for x in s.heads(r6.PAIR)] if own else [],
                methods=[dict(id=a["id"],name=a["body"].get("name",a["stream"])) for a in s.heads(r6.assets.METHOD)])
        if op in ("submit","fixed"):
            source=next((a["body"] for a in s.history(SOURCE) if a["body"]["id"]==q["source"]),None)
            check(source and (own or source["id"] in grant["body"]["assets"]),"请由研究员添加此数据版本","DENIED")
            if op=="fixed":
                from . import r5_pilot as p
                check(own and source.get("fixed"),"需选择有固定 13 列的本人项目","DENIED")
                project=s.latest("r4_project_v1",q["project"])
                check(project,"研究项目不存在")
                req=dict(batch_kind="synthetic_practice",grant_id=source["fixed"],execution_trigger="owner_immediate",
                         allow_materials=True,allow_export=True)
                from .core import journal
                access.effective_grant(sql,s.actor,source["session_id"],source["fixed"],source["snapshot_id"],"compute")
                def schedule(operation):
                    pv=p.preview_pilot(ledger,s,q["project"],req)
                    check(pv.get("expected"),pv.get("reason","无法核对固定方案"))
                    return p.approve_pilot(ledger,s,q["project"],dict(request=req,expected=pv["expected"]))
                return journal(sql,s.owner,"flow.fixed",digest([q["project"],source["id"]]),req,schedule)
            b=submit(ledger,s,who,grant,source,q)
            check(visible(b),"此研究不在委托范围","DENIED")
            return describe(s,b)
        rec=s.latest(r6.K,q["id"])
        check(rec and visible(rec["body"]),"研究不可用","DENIED")
        b=rec["body"]
        if op=="task":
            result=describe(s,b)
            result.update(control=control,instructions=[] if result["blocked"] else b["instructions"],
                          events=[] if result["blocked"] else b["events"][max(0,int(q.get("after",0))):])
            if not result["blocked"] and b["phase"] not in r6.FINAL:
                result.update(state={k:{"status":x["status"],"receipt":x.get("receipt")} for k,x in b["state"].items()},
                              fields=b["fields"],plan=b.get("plan"),issues=[dict(node=x["node"],error=x.get("diagnostic"))
                              for x in b["attempts"] if x["status"]=="failed" and x["revision"]==b["revision"] and not result["planning"]])
            return result
        if op in ("results","materials"):
            from .material62 import KIND
            check(not r6.valid(s,b) and b["phase"] not in r6.FINAL,"许可已关闭","DENIED")
            check(b["phase"]!="planning","等待可信客户端提交方案")
            packet=r6.ev.packet(b)
            check(b["phase"]!="planning" and not packet["incomplete"],"研究尚未完成")
            if op=="results":return dict(tables=packet["tables"],revision=b["revision"],id=b["id"])
            paper=s.latest(KIND,digest(["study",b["id"]]))
            check(paper and paper["body"]["revision"]==b["revision"],"材料整理中")
            return dict(id=b["id"],edition=paper["body"]["edition"],sha=paper["body"]["sha"],local_only=True)
        check(b["phase"] not in r6.FINAL and q["version"]==rec["version"],"研究版本已改变")
        if op=="retry_materials":
            from .paper_jobs import retry
            retry(s,b,q["ticket"])
            return describe(s,b)
        if op=="assign_client":
            check(not r6.valid(s,b) and q["agent"] in {c["id"] for c in candidates(s,b)},
                  "请先委托可使用该面板的本机客户端","DENIED")
            b["agents"]=[q["agent"]]
            b["intent"].update(client=q["agent"],binding=s.latest(CLIENT,q["agent"])["id"])
        elif op=="pause_one":
            check(describe(s,b)["can_pause"],"当前研究不可暂停")
            b["suspended"]=True
        elif op=="resume_one":
            check(own and describe(s,b)["can_resume"],"请由研究员核对权限及在途尝试","DENIED")
            b["suspended"]=False
            if b["phase"]=="paused":b["phase"]="active"
        elif op=="cancel_task":
            check(own,"仅研究员可停止","DENIED")
            b["phase"]="stopped"
        elif op=="comment":
            check(0<len(q["note"].strip())<=1000 and not r6.valid(s,b),"请核对意见与权限")
            b["instructions"].append(dict(id=r6.uid(),node=q.get("node",""),revision=b["revision"],
                text=q["note"],sender=who,state="pending"))
        elif op=="update":
            check(not control["paused"] and not b.get("suspended") and not executing(b)
                and not r6.valid(s,b) and not b.get("holds") and b["phase"] in ("planning","active")
                and not b.get("questions") and q.get("epoch")==control["epoch"],"需要安全点和最新研究状态")
            check((q.get("nodes") or own and q.get("goal")) and q.get("reason"),"请提供完整节点及修改理由")
            if q.get("goal"):
                check(own and 0<len(q["goal"].strip())<=2000,"改题须来自本人")
                target=q["goal"].strip()
                check(not re.search("上传|外发|付费|删除原|公开发布",target),"目标越出本机研究范围","DENIED")
                if target!=b["goal"]:
                    b.update(goal=target,scope=target,signatures={})
            compile_plan(ledger,s,b,q,who)
        else:raise Problem(422,"INVALID","未知操作")
        r6.save(s,rec,b,who,op,note=q.get("reason","")[:500])
        return describe(s,b)
