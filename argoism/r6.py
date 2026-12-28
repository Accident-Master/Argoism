"""Research v1. Authority and receipts live only in immutable Owner streams."""
import copy
import difflib
import re
import time
from graphlib import TopologicalSorter, CycleError

from fastapi import APIRouter, Request, Header, BackgroundTasks

from . import research_assets as assets, research_runtime as rt, access
from .core import Problem, digest, uid, now, canonical
from .auth import owner, identity
from .mixed_records import Records
from .study_service import actor_for

from . import r61, r61_evidence as ev
router = APIRouter(prefix="/api/v1/r6")
K = "r6.study.v1"
PAIR = "r6.client.v1"
VERSION = "research.v1"
AGENT = "draft plan request start claim heartbeat progress run ask ack".split()
OWNER = "trust approve_draft hold revise resume_branch bind approve reject pause take return stop revoke answer defer instruct release archive reconcile skip cancel restore candidate renew renew_preview".split()
READ = ["discover","status","events","history","preflight","search","brief","wait"]
LIMITS = dict(seconds=900, concurrency=2, calls=8, retries=1, per_call=60)
_last_seen = {}  # Ephemeral transport activity, never authority.
FINAL = {"revoked","stopped","archived"}
LIVE = {"claimed","running"}
SUCCESS = {"done","reused"}


def check(ok, msg, code="BLOCKED"):
    if not ok:
        raise Problem(403 if code=="DENIED" else 409, code, msg)


def sources(ledger,s):
    return [a for a in assets.list_authorized_sources(ledger,s)
            if a["eligible"] and a["synthetic"] and a["destination"]=="local"
            and a["capability"]=="compute"]


def projection(ledger,s,b):
    m = assets.materialize_asset_grant(ledger,s,s.actor,b["asset"])
    check(m["view_hash"]==b["input"] and m["manifest_hash"]==b["manifest"],"快照或投影已变更")
    return m["payload_bytes"]


def valid(s,b):
    from .intent63 import allows
    if not allows(s,b):
        return "客户端委托已撤销"
    a=b.get("asset")
    if not a:
        return "等待负责人选择计算切片"
    try:
        g=access.effective_grant(s.sql,s.actor,a["session_id"],a["grant_id"],a["snapshot_id"],"compute")
        if g["destination"]!="local" or digest(g["selector_json"])!=b["selector"]:
            return "授权范围已改变"
    except Problem:
        return "计算授权已失效"
    if now()>=b["until"]:
        return "研究期限已到"
    return ""


def attach(ledger,s,b,q):
    source=next((a for a in sources(ledger,s) if a["grant_id"]==q["grant"]),None)
    check(source,"无此虚构 A0 本地计算许可")
    a={k:source[k] for k in ("session_id","snapshot_id","grant_id")}
    m=assets.materialize_asset_grant(ledger,s,s.actor,a)
    split=q.get("split") is True
    limits={**LIMITS,**({"seconds":3600} if split else {}),**q.get("limits",{})}
    if split:
        seconds=q.get("proposal_seconds",1800)
        check(type(seconds)==int and 1<=seconds<=86400,"提案期限无效")
        b["proposal_until"]=min(now(seconds),source["expires_at"])
    check(limits.keys()==LIMITS.keys() and all(type(v)==int and (0 if k=="retries" else 1)<=v<=
        dict(seconds=86400,concurrency=6,calls=100,retries=5,per_call=120)[k] for k,v in limits.items()),"预算无效")
    engines=q.get("engines",["Python","Stata"])
    check(engines and set(engines)<=set(rt.DEFAULTS),"引擎无效")
    b.update(asset=a,fields=source["columns"],keys=source["key_fields"],name=source["dataset_name"],
             input=m["view_hash"],selector=digest(m["grant_selector_json"]),manifest=m["manifest_hash"],
             rows=m["count"],limits=limits,until=b.get("proposal_until") or min(now(limits["seconds"]),source["expires_at"]),
             engines=engines,scope=q["scope"],flexible=q.get("flexible") is True)


def validate(nodes,b):
    check(isinstance(nodes,list) and 0<len(nodes)<=80,"需要 1 至 80 个节点")
    by={}
    for n in nodes:
        check(isinstance(n,dict) and set(n)==set("id title question deps engine source output success seconds seed".split())
              | (set(n)&{"method","deviation","optional"}),"节点字段不符合 research.v1")
        k=n["id"]
        check(k not in ("constructor","prototype","toString","valueOf","hasOwnProperty") and re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,50}",k) and k not in by,"节点 ID 无效或重复")
        check(type(n.get("optional",False))==bool,"可选标记无效")
        check(n["engine"] in b["engines"]+["join"] and type(n["seconds"])==int and
              0<n["seconds"]<=b["limits"]["per_call"] and type(n["seed"])==int,"引擎或预算越界")
        check(all(isinstance(n[x],str) and n[x].strip() for x in ("title","success","question","output"))
              and isinstance(n["deps"],dict),"缺少问题、类型或判据")
        if n["engine"]=="join":
            check(n["deps"] and n["source"]=="","汇合只收集真实依赖产物")
        else:
            rt.prepare(rt.DEFAULTS[n["engine"]],n["source"])
        by[k]=n
    for n in nodes:
        for k,t in n["deps"].items():
            check(k in by and t==by[k]["output"],"依赖缺失或产物类型不符")
    try:
        return list(TopologicalSorter({k:list(n["deps"]) for k,n in by.items()}).static_order())
    except CycleError:
        raise Problem(422,"CYCLE","计划存在循环依赖")


def propose(ledger,s,b,q,who):
    nodes=q["nodes"]
    order=validate(nodes,b)
    check(all(isinstance(q.get(x),str) and q[x].strip() for x in ("reason","assumptions","target")),"请说明修订理由、关键假设与研究口径")
    old=b.get("plan",{})
    locks={e:rt.environment(ledger,rt.DEFAULTS[e]) for e in {n["engine"] for n in nodes}-{"join"}}
    by={n["id"]:n for n in nodes}
    for n in nodes:
        if n.get("method"):
            check(n["method"] in b["methods"] and n.get("deviation"),"方法版本或偏离说明缺失")
    proposal=dict(nodes=by,target=q["target"],assumptions=q["assumptions"],locks=locks,
                  input=b["input"],scope=b["scope"])
    if "protocol" in q or old.get("protocol"):
        proto=q.get("protocol",old.get("protocol"))
        ev.protocol(s,b,proto)
        proposal["protocol"]=proto
    # Compare against the approved version even across several drafts.
    if not old and b.get("pending"):
        old=b["pending"]["plan"]
    diff=list(difflib.unified_diff(canonical(old).splitlines(),canonical(proposal).splitlines(),lineterm=""))
    delta={}
    for k,n in by.items():
        prior=old.get("nodes",{}).get(k,{}).get("source","")
        if prior!=n["source"]:
            delta[k]=list(difflib.unified_diff(prior.splitlines(),n["source"].splitlines(),lineterm=""))
    signatures={}
    changed=[]
    for k in order:
        n=by[k]
        signatures[k]=digest([b.get("signature_asset",b["asset"]),b["input"],b["selector"],proposal["target"],proposal["assumptions"],
                              n,locks.get(n["engine"]),[signatures[j] for j in n["deps"]]]+([proposal["protocol"]] if "protocol" in proposal else []))
        if signatures[k]!=b.get("signatures",{}).get(k):
            changed.append(k)
    check(sum(by[k]["engine"]!="join" for k in changed)+b["spent"]<=b["limits"]["calls"],"剩余引擎次数不足")
    repairs={}
    if q.get("change")=="repair":
        for k,last in failed_attempts(b).items():
            if (k in by and k in delta and digest(by[k]["source"])!=last["program"]
                    and by[k]["engine"]==last["engine"]):
                check(not exhausted(b,k),"重试已耗尽")
                repairs[k]=last["id"]
    b["pending"]=dict(repairs=repairs,plan=proposal,by=who,diff=diff,code_diff=delta,reason=q["reason"],
                      signatures=signatures,changed=changed,removed=list(set(old.get("nodes",{}))-set(by)))
    # Fixed programs, scope/estimand changes and non-technical revisions always require Owner.
    auto=(b["flexible"] and b["phase"]=="active" and q.get("change") in ("repair","supplement")
          and old==b.get("plan") and not b["pending"]["removed"] and old["target"]==proposal["target"]
          and old.get("protocol")==proposal.get("protocol") and old["assumptions"]==proposal["assumptions"] and old["locks"]==locks
          and not b["questions"] and all(k not in old["nodes"] or
              {a:v for a,v in n.items() if a!="source"}==
              {a:v for a,v in old["nodes"][k].items() if a!="source"} for k,n in by.items())
          and all(k not in old["nodes"] or old["nodes"][k]["source"]==by[k]["source"] or
                  k in repairs for k in by))
    if auto:
        adopt(b,False)
    else:
        b["phase"]="draft"


def decisions(b):
    """Replay Owner vetoes by stable ID, even across deletion and later reintroduction."""
    held={}
    for e in b["events"]:
        if e["actor"]!="Owner":
            continue
        k,op=e["node"],e["action"]
        if op=="restore":
            held.pop(k,None)
        elif op in ("skip","cancel","reconcile") or (op=="answer" and e["note"].split()[:1]==["reject"]):
            held[k]=e
    return held


def failed_attempts(b):
    latest={t["node"]:t for t in b["attempts"]}
    return {k:t for k,t in latest.items() if t["status"]=="failed"}


def exhausted(b,k):
    return sum(t["node"]==k and t["status"]=="failed" for t in b["attempts"])>b["limits"]["retries"]


def approved_repair(b,k,last):
    """Trace only uninterrupted, adopted bindings after this exact failure."""
    node=b["plan"]["nodes"][k]
    signature=b["signatures"].get(k)
    if (not signature or exhausted(b,k) or b["spent"]>=b["limits"]["calls"]
            or node["engine"]!=last["engine"] or digest(node["source"])==last["program"]):
        return False
    version=b["revision"]
    for change in reversed(b["changes"]):
        if (version<=last["revision"] or change["version"]!=version
                or change.get("approved_by") not in ("Owner","exploration")
                or change.get("signatures",{}).get(k)!=signature):
            return False
        # Signatures bind node, input, execution lock and transitive dependencies.
        # An unrelated supplement can inherit the repair, a removal/rebind cannot.
        if k in change.get("repairs",{}):
            return change["repairs"][k]==last["id"] and change["plan"]["nodes"][k]==node
        version-=1
    return False


def hold_state(event):
    return dict(status="skipped" if event["action"]=="skip" else "cancelled",decision=event)


def protect(b):
    # Older records may already have a queued node after an unrelated edit.
    held=decisions(b)
    failed=failed_attempts(b)
    for k,st in b["state"].items():
        if st["status"] in SUCCESS and any(a["id"]==st.get("attempt") and
                ev.reasons(a) for a in b["attempts"]):
            st.update(status="blocked",blocked="历史产物核验受阻")
        if st["status"] not in ("planned","claimed","cancelled","skipped","failed"):
            continue
        if k in held:
            b["state"][k]=hold_state(held[k])
        elif k in failed:
            last=failed[k]
            if not approved_repair(b,k,last):
                b["state"][k]=dict(status="failed",attempt=last["id"],receipt=None)
            elif st.get("repair_of")!=last["id"] or st["status"]=="failed":
                # Also repair older restored records without resurrecting a lease.
                b["state"][k]=dict(status="planned",repair_of=last["id"])


def affected(nodes,k):
    impact={k}
    for name in TopologicalSorter({i:list(n["deps"]) for i,n in nodes.items()}).static_order():
        if impact.intersection(nodes[name]["deps"]):
            impact.add(name)
    return sorted(impact)


def blockers(b):
    nodes=b.get("plan",{}).get("nodes",{})
    reasons={}
    for h in b.get("holds",{}):
        if h in nodes:
            for k in affected(nodes,h):
                reasons[k]=f"研究员暂停 · {h}"
    for k in TopologicalSorter({i:list(n["deps"]) for i,n in nodes.items()}).static_order():
        st=b["state"][k]
        status=st["status"]
        if status in ("skipped","cancelled"):
            reasons[k]={"skip":"研究员已跳过","answer":"研究员已拒绝"}.get(
                st.get("decision",{}).get("action"),"研究员已取消")
        elif status=="failed":
            reasons[k]="重试已耗尽" if exhausted(b,k) else "失败，等待修订程序"
        elif status=="waiting":
            reasons[k]="等待研究员答复"
        elif status in ("planned","claimed"):
            unmet=[d for d in nodes[k]["deps"] if b["state"][d]["status"] not in SUCCESS]
            if unmet:
                d=next((i for i in unmet if i in reasons),unmet[0])
                reasons[k]=f"依赖 {d} 未满足 · "+reasons.get(d,"等待成功回执")
            elif exhausted(b,k):
                reasons[k]="重试已耗尽"
            elif nodes[k]["engine"]!="join" and b["spent"]>=b["limits"]["calls"]:
                reasons[k]="引擎次数已耗尽"
    return reasons


def _execution_identity(node):
    # Compare the node itself, not inherited dependency signatures or presentation edits.
    if not node:
        return None
    return digest({k:node.get(k) for k in ("source","engine","deps","seed","method","output")})


def _track_revisions(b,previous,change):
    for key,hold in list(b.get("holds",{}).items()):
        if hold["op"]!="revise":
            continue
        item=next((x for x in b["instructions"] if x["id"]==hold.get("instruction")),None)
        if not item or item["state"] in ("rejected","superseded","completed"):
            continue
        before=_execution_identity(previous.get(key))
        after=_execution_identity(change["plan"]["nodes"].get(key))
        if before==after:
            continue
        adopted=(change["approved_by"]=="Owner" and after is not None and after!=item["baseline"]
                 and item.get("worker")==change["by"] and item["state"]=="working")
        event=dict(revision=change["version"],before=before,after=after,submitter=change["by"],
                   approval=change["approved_by"],adopted=adopted,plan_digest=digest(change["plan"]))
        item["revisions"].append(event)
        change.setdefault("instructions",[]).append(item["id"])
        item["approved_revision"]=change["version"] if adopted else None
        if after is None:
            _close_gate(b,key,"removed")
            del b["holds"][key]


def _close_gate(b,key,action,hold=None):
    if hold is None:hold=b.get("holds",{}).get(key,{})
    for item in b["instructions"]:
        if not item.get("gate") or item["node"]!=key or item["state"] in ("completed","rejected","superseded"):
            continue
        item.update(closed_by=action,closed_revision=b["revision"])
        approved=item.get("approved_revision")
        if (action=="resume_branch" and item["id"]==hold.get("instruction") and approved
                and item.get("study")==b["id"] and item["state"]=="working"
                and item["revisions"][-1]["after"]==_execution_identity(b["plan"]["nodes"].get(key))
                and b["state"][key]["status"] not in ("skipped","cancelled")):
            item.update(state="completed",resolved_revision=approved,resumed_revision=b["revision"],
                        reason=f"研究员恢复分支 · 采纳 R{approved}，计算状态见节点")
        else:
            item.update(state="superseded",reason={"resume_branch":"恢复时无可关联的已批准修改",
                "removed":"节点已移除","cancel":"研究员取消","skip":"研究员跳过","reject":"研究员拒绝",
                "stop":"研究已停止","revoke":"委托已撤销"}.get(action,"研究员已更新指令"))


def adopt(b,human):
    previous=b.get("plan",{}).get("nodes",{})
    p=b.pop("pending")
    b["revision"]+=1
    b["plan"]=p["plan"]
    b["signatures"]=p["signatures"]
    b["questions"]={}
    b["changes"].append(dict(**p,version=b["revision"],approved_by="Owner" if human else "exploration"))
    states={}
    held=decisions(b)
    failed=failed_attempts(b)
    for k,n in b["plan"]["nodes"].items():
        prev=b["state"].get(k,{})
        if k in held:
            states[k]=hold_state(held[k])
        elif k in failed:
            last=failed[k]
            if approved_repair(b,k,last):
                states[k]=dict(status="planned",repair_of=last["id"])
            else:
                states[k]=dict(status="failed",attempt=last["id"],receipt=None)
        elif k not in p["changed"] and prev.get("status")=="blocked":
            states[k]=prev
        elif k not in p["changed"] and prev.get("status") in SUCCESS:
            states[k]=dict(prev,status="reused")
        else:
            states[k]=dict(status="planned",obsolete=prev.get("receipt") or prev.get("obsolete"))
    b["state"]=states
    _track_revisions(b,previous,b["changes"][-1])
    b["phase"]="approved" if human else "active"


def ready(b):
    if b["phase"]!="active" or b.get("suspended"):
        return []
    blocked=blockers(b)
    return [k for k,x in b["state"].items() if x["status"]=="planned"
            and k not in b["questions"] and k not in blocked]


def save(s,r,b,who,action,k="",note=""):
    seq=len(b["events"])+1
    b["events"].append(dict(id=uid(),seq=seq,at=now(),actor=who,action=action,node=k,
                            revision=b["revision"],note=note))
    return s.append(K,b,stream=b["id"],previous=r and r["id"])


def view(s,b,who,after=0):
    own=who=="Owner"
    reason=valid(s,b)
    phase=b["phase"]
    closed=phase in FINAL or bool(reason)
    permitted=not reason and phase!="revoked" and (own or who in b["agents"])
    states=copy.deepcopy(b["state"])
    for k,reason_text in blockers(b).items():
        states[k]["blocked"]=reason_text
    if own:
        for k,st in states.items():
            if st.get("decision"):
                st["impact"]=affected(b["plan"]["nodes"],k)
    attempts=copy.deepcopy(b["attempts"])
    if b.get("intent"):
        in_use={v.get("attempt") for v in states.values()}
        attempts=[a for a in attempts if a["id"] in in_use or
                  (phase!="planning" and a["revision"]==b["revision"])]
    for a in attempts:
        if a["engine"]!="join" and a.get("status") in ("failed","done"):
            a["process_ok"]=ev.observed_process(a)
        if not own:
            a.pop("result",None)
    out={k:b[k] for k in ("id","goal","phase","revision","agents","spent","events","questions","instructions")}
    out["events"]=b["events"][after:]
    if own:
        out.update(draft=b.get("draft"),holds=b.get("holds",{}),delivery=b.get("delivery"),
                   trusted=[a for a in b["agents"] if s.latest(TRUST,a)])
    if b.get("generation") and not own:
        out["events"]=[e for e in out["events"] if e["seq"]>=b.get("epoch_start",1)]
    if permitted or own:
        out.update({k:b[k] for k in ("asset","fields","keys","name","rows","limits","input","scope","engines","until",
                   "flexible","methods","plan","pending","changes") if k in b})
        out.update(state=states,attempts=attempts)
        if permitted or (own and not reason):
            out["released"]={k:v for k,v in b["released"].items() if own or (not b.get("pending") and
                any(x.get("receipt")==k and x["status"] in SUCCESS for x in states.values()))}
            out["release_origins"]={a["receipt"]:dict(node=a["node"],revision=a["revision"],attempt=a["id"])
                                    for a in attempts if a.get("receipt") in out["released"]}
        if own:
            out["candidates"]=b.get("candidates",{})
        if own and (not r61.historical(s,b) or (b.get("delivery") and not permitted)):
            for a in attempts:
                a.pop("result",None)
    out.update(clock=r61.clock(s,b),unknown=r61.unknown(b))
    if b.get("intent"):
        from .intent63 import describe,policy,candidates
        out.update(work=describe(s,b),control=policy(s))
        if own and not closed:out["available_clients"]=candidates(s,b)
        if not permitted:
            return dict(id=b["id"],goal=b["goal"],phase=phase,blocked=reason or "委托已撤销",
                        version=len(b["events"]),work=out["work"],control=out["control"],revision=b["revision"],
                        schema=VERSION,actor=who,events=[],instructions=[],state={},attempts=[],ready=[],
                        clock=out["clock"],next=[],retry=False,questions={},spent=b["spent"],unknown=[])
    if own:out["timing"]=r61.timing(b)
    if own:
        out["export_mode"]=ev.export_mode(b) if permitted and r61.historical(s,b) else None
        p=(b.get("pending") or b).get("plan",{}).get("protocol",{})
        out.update(missing=[k for k in ev.COMMON+ev.SPEC.get(p.get("kind"),[]) if not p.get(k)],
                   proof=ev.proof(s,b,p) if p else None)
        for a in attempts:
            if a.get("result"):
                a["consistency"]=ev.simulation(a["result"].get("payload"))
                if a["status"]=="done" and states.get(a["node"],{}).get("status") in SUCCESS:
                    a["table"]=ev.publication(a["result"].get("payload"))
        out.update(renewals=b.get("renewals",[]),can_read=r61.historical(s,b))
    if b.get("pending"):
        out["proposal"]=digest(b["pending"])
    out["ready"]=ready(b) if permitted else []
    if b.get("agents"):
        out["clients"]=[dict(id=c["stream"],alias=c["body"]["alias"],recent=time.monotonic()-_last_seen.get(c["stream"],-100)<15) for c in s.heads(PAIR)
                        if c["stream"] in b["agents"]]
    if not own:
        for x in states.values():
            if x.get("worker")!=who:
                x.pop("lease",None)
    actions={"draft":["request"],"review":["approve","reject"],"approved":["start"],
             "active":["claim","progress","ask","run","plan"],"planning":["plan"],
             "paused":["return"],"human":["return"]}.get(phase,[])
    if phase=="active" and not closed:
        actions=["plan"] if not any(x["status"] in LIVE for x in states.values()) else []
        if out["ready"] and sum(x["status"] in LIVE for x in states.values())<b["limits"]["concurrency"]:
            actions.append("claim")
        if any(x["status"]=="claimed" and x["worker"]==who for x in states.values()):
            actions.extend(["run","heartbeat","progress","ask"])
        if any(i["state"] not in ("completed","rejected","superseded") for i in b["instructions"]):
            actions.append("ack")
    if phase=="unpaired" and not own:
        actions=["draft"]
        closed=False
    return dict(**out,version=len(b["events"]),schema=VERSION,actor=who,
                blocked=reason or ("令牌已撤销" if phase=="revoked" else ""),
                next=[] if closed else [x for x in actions if own or x in AGENT],retry="status")


def finish(ledger,oid,task,k,attempt,who,job,raw):
    def control():
        with ledger.connection() as sql:
            s=Records(sql,actor_for(sql,oid))
            b=s.latest(K,task)["body"]
            return "running" if b["phase"]=="active" and not valid(s,b) else "stop"
    try:
        result=rt.execute(ledger,job,raw,control) if control()=="running" else {}
    except Exception as exc:
        result=dict(success=False,diagnosis=type(exc).__name__)
    result,facts=ev.process_facts(result)
    contradiction=(ev.simulation(result.get("payload")) or {}).get("errors")
    with ledger.connection(write=True) as sql:
        s=Records(sql,actor_for(sql,oid))
        r=s.latest(K,task)
        b=r["body"]
        st=b["state"][k]
        if st.get("attempt")!=attempt or st["status"]!="running" or attempt in b.get("interrupted",[]):
            return
        a=next(x for x in b["attempts"] if x["id"]==attempt)
        a.update(facts)
        veto=bool(contradiction) or facts["study_blocked"]
        a["study_blocked"]=veto
        ok=(facts["process_ok"] is True and facts["structure_ok"] and result.get("success")
            and not veto and b["phase"]=="active" and not valid(s,b))
        st.update(status="done" if ok else "failed",receipt=digest([attempt,result]) if ok else None)
        if b.get("intent") and (valid(s,b) or b["phase"] in FINAL):
            result={"success":False,"diagnosis":"已隔离未获准的迟到结果"}
        a.update(end=now(),status=st["status"],result=result,receipt=st["receipt"],
                 diagnostic="统计一致性矛盾" if contradiction else "研究自检阻断" if veto else "ok" if ok else (
                    "产物结构无效" if facts["structure_ok"] is False else "执行中断" if not result else
                    ("程序错误" if result.get("exit") or result.get("command") else "产物或运行环境异常")))
        save(s,r,b,"runtime",st["status"],k,a["diagnostic"])
    r61.wake.set()


def bound_result(b,k,q):
    st=b["state"].get(k,{})
    t=next((a for a in b["attempts"] if a["id"]==st.get("attempt")),None)
    check(st.get("status") in SUCCESS and t and t["status"]=="done" and t["node"]==k
          and q.get("receipt") and t["receipt"]==q["receipt"]==st["receipt"]
          and t["revision"]==q.get("execution_revision")
          and b["changes"][t["revision"]-1]["signatures"][k]==b["signatures"][k],
          "结果不属于本节点当前有效的执行版本")
    return t


TRUST="r62.client.trust"


def prepare_draft(ledger,s,b,q):
    author=b.get("author")
    check(b["phase"]=="unpaired" and b.get("draft") and author in b["agents"] and
          s.latest(TRUST,author),"需先核对客户端身份与拟案")
    check(q.get("version")==len(b["events"]) and q.get("scope","").strip(),"请核对最新范围","STALE")
    attach(ledger,s,b,dict(q,split=True,flexible=False))
    b.update(phase="planning",agents=[author],methods={})
    propose(ledger,s,b,b["draft"],author)
    b["delivery"]=dict(materials=q.get("materials") is True,export=q.get("export") is True,
                       destination="local",reader="Owner",external=False)
    check(not b["delivery"]["export"] or b["delivery"]["materials"],"未批准材料")
    frozen={k:b[k] for k in ("id","goal","agents","pending","asset","selector","manifest","input",
                             "fields","keys","limits","engines","scope","delivery","revision","rows","name")}
    frozen.update(version=q["version"],data_until=r61.grant(s,b)["expires_at"],repair=False)
    return dict(frozen=frozen,digest=digest(frozen))


def mutate(ledger,s,r,b,q,who,bg):
    op=q["op"]
    k=q.get("node","")
    phase=b["phase"]
    st=b["state"].get(k)
    if "note" in q:
        check(isinstance(q["note"],str) and len(q["note"])<=1000,"意见需为千字内文本")
    if k:
        check(st,"节点不存在")
    check(phase not in FINAL,"历史已锁定")
    reason=valid(s,b)
    if op not in ("draft","trust","approve_draft","bind","stop","revoke","reconcile","archive","goal","renew","reject"):
        check(not reason,reason,"DENIED")
    if op in ("claim","run","start","return","plan","restore","approve","resume_branch","renew","approve_draft"):
        from .intent63 import locked
        check(not locked(s) and not b.get("suspended"),"研究已暂停")
    if b.get("intent") and op in ("claim","run","plan","start","renew","return","approve","bind","pause","take"):
        check(who==r61.SCHED,"请使用受限的 flow 工具")
    if op in AGENT and who not in ("Owner",r61.SCHED):
        check(who in b["agents"],"未获得本项目委托","DENIED")
    running=[x for x in b["state"].values() if x["status"]=="running"]
    if op in ("release","instruct","candidate","cancel","skip","restore"):
        check(not b.get("pending"),"待审方案尚未执行，暂不可操作结果或节点")
    if op in ("instruct","release","candidate"):
        check(q.get("expected_revision")==b["revision"],"请重新核对批准版本","STALE")
    if op in ("plan","approve","reject","archive","bind"):
        check(not running and not any(x["status"]=="claimed" for x in b["state"].values()),"等待已领取任务完成或释放")
    if op=="goal":
        check(isinstance(q["goal"],str) and len(q["goal"])<=4000,"研究目标过长")
        if who=="Owner" and q.get("agent"):
            check(s.latest(TRUST,q["agent"]),"请先信任客户端")
            b["agents"]=[q["agent"]]
    elif op=="draft":
        check(phase=="unpaired" and who in b["agents"],"仅可在授权前拟案")
        validate(q["nodes"],dict(engines=["Python","Stata"],limits={"per_call":120}))
        check(all(isinstance(q.get(f),str) and q[f].strip() for f in ("target","reason","assumptions")),"缺少拟案口径")
        b.update(author=who,draft={k:q[k] for k in ("target","reason","assumptions","nodes","protocol") if k in q})
    elif op=="approve_draft":
        preview=prepare_draft(ledger,s,b,q)
        check(q.get("confirm") is True and q.get("digest")==preview["digest"],"需重新核对批准对象","STALE")
        adopt(b,True)
        b.update(approval=preview["digest"],approved_at=now(),dispatch="auto",phase="active",
                 until=min(now(b["limits"]["seconds"]),preview["frozen"]["data_until"]))
        b.pop("draft")
    elif op in ("hold","revise","resume_branch"):
        check(phase=="active" and st and q.get("expected_revision")==b["revision"],"请先核对活动节点")
        holds=b.setdefault("holds",{})
        prior=holds.get(k,{})
        if op=="resume_branch":
            check(k in holds and not any(b["state"][i]["status"]=="running" for i in affected(b["plan"]["nodes"],k)),
                  "请等待安全点")
            del holds[k]
        else:
            holds[k]=dict(op=op,revision=b["revision"],at=now())
            for i in affected(b["plan"]["nodes"],k):
                if b["state"][i]["status"]=="claimed":
                    b["state"][i]=dict(status="planned")
        _close_gate(b,k,op,prior)
        if op=="revise":
            check(q.get("note","").strip(),"请说明修订要求")
            check(st["status"] not in ("skipped","cancelled"),"请先处理已停止节点")
            iid=uid()
            holds[k]["instruction"]=iid
            b["instructions"].append(dict(id=iid,study=b["id"],node=k,text=q["note"],revision=b["revision"],
                sender=who,request=digest([who,q["key"]]),state="pending",gate=True,
                baseline=_execution_identity(b["plan"]["nodes"][k]),revisions=[]))
    elif op=="renew":
        r61.renew(ledger,s,b,q)
        b["epoch_start"]=len(b["events"])+1
    elif op=="bind":
        check(phase=="unpaired" and q["scope"].strip() and q["agents"],"仅首次绑定")
        clients={x["stream"] for x in s.heads(PAIR)}
        check(set(q["agents"])<=clients,"未连接")
        attach(ledger,s,b,q)
        b.update(agents=q["agents"],phase="planning",
                 methods={a["id"]:a["body"] for a in s.heads(assets.METHOD)
                          if a["id"] in q.get("methods",[])})
    elif op=="plan":
        check(phase in ("draft","planning","active","approved") and not b["questions"],"请先处理未决问题")
        propose(ledger,s,b,q,who)
    elif op=="request":
        check(phase=="draft","请先提交计划")
        b["phase"]="review"
    elif op=="approve":
        check(phase=="review" and q.get("confirm") is True and q.get("digest")==digest(b["pending"]),"审批对象已改变")
        projection(ledger,s,b)
        if not b["revision"] and "proposal_until" in b:
            b.update(approved_at=now(),until=min(now(b["limits"]["seconds"]),r61.grant(s,b)["expires_at"]))
        adopt(b,True)
        b["dispatch"]="auto" if q.get("auto") is True else "manual"
        if b["dispatch"]=="auto":b["phase"]="active"
    elif op=="reject":
        if phase=="unpaired" and b.get("draft"):
            check(q.get("note","").strip(),"请填写退回原因")
            b.pop("draft")
            save(s,r,b,who,op,k,q["note"])
            return
        check(phase in ("review","draft"),"未待批")
        b.pop("pending")
        b["phase"]="approved" if b["revision"] else "planning"
    elif op=="start":
        check(phase=="approved","未获批")
        projection(ledger,s,b)
        b["phase"]="active"
    elif op=="claim":
        check(k in ready(b),"节点尚未就绪")
        check(sum(x["status"] in LIVE for x in b["state"].values())<b["limits"]["concurrency"],"并发已满")
        st.update(status="claimed",worker=who,lease=uid(),expires=now(60))
    elif op in ("run","heartbeat","progress","ask"):
        check(not set(q).intersection({"success","result","status","receipt","elapsed","source","input","program"}),
              "结果、代码与输入由冻结契约和执行器提供")
        if op=="ask":
            check(all(isinstance(q.get(x),str) and q[x].strip() for x in ("note","impact","recommendation")),"请示缺少影响或建议")
        check(phase=="active" and st and st["status"]=="claimed" and st["worker"]==who
              and st["lease"]==q.get("lease") and st["expires"]>now(),"租约失效","STALE_LEASE")
        check(k not in blockers(b),"节点或相依任务已阻塞")
        if op=="ask":
            b["questions"][k]=dict(id=uid(),revision=b["revision"],text=q["note"],impact=q["impact"],
                                   recommendation=q["recommendation"],deferred=False)
            st.update(status="waiting")
        elif op=="run":
            n=b["plan"]["nodes"][k]
            engine=n["engine"]
            proto=b["plan"].get("protocol",{})
            check(not proto.get("require_proof") or ev.proof(s,b,proto)["verified"],"必要证明已失效")
            raw=projection(ledger,s,b)
            deps={d:b["state"][d]["receipt"] for d in n["deps"]}
            attempt=uid()
            a=dict(id=attempt,node=k,actor=who,start=now(),revision=b["revision"],status="running",
                   program=digest(n["source"]),input=b["input"],seed=n["seed"],dependencies=deps,
                   engine=engine,proposer=b["changes"][-1]["by"],generation=b.get("generation",0),verification="not_independently_verified",accepted=False)
            if engine=="join":
                receipt=digest([attempt,deps])
                st.update(status="done",attempt=attempt,receipt=receipt)
                a.update(status="done",receipt=receipt,end=now(),result=dict(payload=deps))
            else:
                check(b["spent"]<b["limits"]["calls"],"次数已耗尽")
                check(sum(x["node"]==k and x["status"]=="failed" for x in b["attempts"])<=b["limits"]["retries"],"重试已耗尽")
                upstream={}
                for dep,receipt in deps.items():
                    prior=next(t for t in b["attempts"] if t["id"]==b["state"][dep]["attempt"])
                    check(prior["status"]=="done" and receipt and receipt==prior["receipt"],"上游回执不匹配")
                    upstream[dep]=prior["result"]["payload"]
                a["dependencies_hash"]=digest(upstream)
                job=dict(upstream=upstream,source=n["source"],manifest=rt.DEFAULTS[engine],seconds=n["seconds"],
                         environment=b["plan"]["locks"][engine],input=b["input"],pilot=False)
                check(rt.environment(ledger,job["manifest"])==job["environment"],"环境锁已变化")
                st.update(status="running",attempt=attempt)
                b["spent"]+=1
                bg.add_task(finish,ledger,s.owner,b["id"],k,attempt,who,job,raw)
            b["attempts"].append(a)
        else:
            st["expires"]=now(60)
    elif op in ("pause","take","stop","revoke","return"):
        if op=="return":
            check(phase in ("paused","human") and not running,"仍在等待执行器停止")
            b["phase"]="active"
        else:
            check(op in ("stop","revoke") or phase in ("active","paused"),"当前无法暂停或接手")
            if op in ("stop","revoke"):
                for key in b.get("holds",{}):_close_gate(b,key,op)
            b["phase"]={"pause":"paused","take":"human","stop":"stopped","revoke":"revoked"}[op]
            for x in b["state"].values():
                if x["status"]=="claimed":
                    x.update(status="planned")
    elif op in ("answer","defer"):
        question=b["questions"].get(k)
        check(question and question["revision"]==b["revision"] and question["id"]==q["question"],"问题已过时")
        if op=="defer":
            question["deferred"]=True
        else:
            check(q["choice"] in ("keep","revise","reject"),"无效决定")
            if q["choice"]=="reject":
                _close_gate(b,k,"reject")
                b.get("holds",{}).pop(k,None)
            st["status"]="cancelled" if q["choice"]=="reject" else "planned"
            if q["choice"]=="revise":
                check(not running and all(x["status"]!="claimed" for x in b["state"].values()),"等待其他领取结束")
                b["phase"]="planning"
            del b["questions"][k]
    elif op=="instruct":
        check(q.get("note"),"请填写意见")
        receipt=q.get("receipt")
        execution=bound_result(b,k,q) if receipt is not None else None
        b["instructions"].append(dict(id=uid(),node=k,receipt=receipt,text=q["note"],revision=b["revision"],
                                      execution_revision=execution and execution["revision"],state="pending"))
    elif op=="ack":
        i=next((x for x in b["instructions"] if x["id"]==q["instruction"]),None)
        check(i and (i["revision"]==b["revision"] or (i["state"]=="working" and q["state"] in ("completed","rejected"))) and q["state"] in
              {"pending":["read","rejected"],"read":["working","rejected"],"working":["completed","rejected"]}.get(i["state"],[])
              and i.get("worker",who)==who and (q["state"]!="rejected" or q.get("note")),"指令已过时或缺少拒绝原因")
        if i.get("gate"):
            check(q["state"]!="completed","修订指令须由研究员核准实际变更后恢复分支")
            check(b.get("holds",{}).get(i["node"],{}).get("instruction")==i["id"] and
                  i["revision"]==b["revision"] and not b.get("pending"),"指令已变更，请核对当前修订")
        if b.get("delivery") and q["state"]=="completed":
            check(q.get("note","").strip(),"请关联处理依据")
            i["resolved_revision"]=b["revision"]
        i.update(state=q["state"],worker=who,reason=q.get("note"))
    elif op in ("skip","cancel"):
        check(st and st["status"]=="planned" and (op=="cancel" or b["plan"]["nodes"][k].get("optional")),"仅可跳过可选的未开始节点")
        _close_gate(b,k,op)
        b.get("holds",{}).pop(k,None)
        st["status"]="skipped" if op=="skip" else "cancelled"
    elif op=="restore":
        event=decisions(b).get(k)
        check(st and st["status"] in ("skipped","cancelled") and event and phase in ("approved","active"),
              "只能明确恢复当前批准版中已跳过或取消的工作")
        check(event["action"]!="reconcile","未知尝试已隔离，不能重新投递")
        check(q.get("confirm") is True and q.get("expected_revision")==b["revision"]
              and q.get("decision")==event["id"] and q.get("impact")==affected(b["plan"]["nodes"],k),
              "请核对决定、版本及相依节点后再恢复")
        check(not exhausted(b,k) and (b["plan"]["nodes"][k]["engine"]=="join"
              or b["spent"]<b["limits"]["calls"]),"没有可用执行或重试额度")
        restored=dict(status="planned")
        last=failed_attempts(b).get(k)
        if last:
            check(approved_repair(b,k,last),"当前执行绑定缺少对应最近失败的获准修复，请重新提交修订")
            projection(ledger,s,b)
            engine=b["plan"]["nodes"][k]["engine"]
            check(rt.environment(ledger,rt.DEFAULTS[engine])==b["plan"]["locks"][engine],
                  "修复执行环境已改变，请重新核对")
            restored["repair_of"]=last["id"]
        b["state"][k]=restored
    elif op=="reconcile":
        check(st and st["status"]=="running" and q.get("note","").strip(),"请先核实未知任务")
        a=next(x for x in b["attempts"] if x["id"]==st["attempt"])
        check(a["id"] in b.get("interrupted",[]) or a["start"]<now(-b["limits"]["per_call"]-60),"尚未超时")
        a.update(status="unknown",end=now())
        st.update(status="cancelled")
        check(q.get("attempt")==a["id"] and q.get("confirm") is True,"请确认执行身份及对账依据")
        a["reconciliation"]=q["note"]
    elif op=="release":
        execution=bound_result(b,k,q)
        check(isinstance(q.get("summary"),str) and q["summary"].strip(),"仅可披露已核对的摘要")
        b["released"][execution["receipt"]]=q["summary"]
    elif op=="candidate":
        check(st and q.get("note") and not b.get("pending"),"请先结束方案修订并填写评审")
        attempt=next((a for a in b["attempts"] if a["node"]==k
                      and a["id"]==q.get("attempt",st.get("attempt"))),None)
        check(attempt and attempt["status"] in ("done","failed") and attempt["engine"]!="join",
              "只登记有执行记录的研究程序")
        check(st.get("attempt")==attempt["id"] and q.get("execution_revision")==attempt["revision"]
              and attempt.get("receipt")==q.get("receipt"),"尝试版本或回执不匹配")
        revision=b["changes"][attempt["revision"]-1]
        spec=revision["plan"]
        node=spec["nodes"][k]
        check(digest(node["source"])==attempt["program"],"尝试与冻结版本不匹配")
        # Owner-authored catalog entry, with the original program author and attempt attached.
        entry=assets.modify(s,dict(action="method",method=dict(
            name=node["title"]+(" · 失败记录" if attempt["status"]=="failed" else " · 待复核"),
            origin="user",author="Owner 登记 · 方案 "+revision["by"],
            source="research.v1/"+b["id"]+"/R"+str(attempt["revision"]),
            location=k+"/"+attempt["id"],license="本机虚构 A0 练习，未授权外发",
            estimand=spec["target"],assumptions=spec["assumptions"],
            theory="本次探索未绑定理论证明",literature="未声明文献，复用前需补充",
            reason=q["note"],counterexample=attempt["diagnostic"]+" · 仅本次尝试，适用边界待复核",
            implementations={attempt["engine"]:node["source"]})),ledger)
        b.setdefault("candidates",{})[attempt["id"]]=entry["id"]
    elif op=="archive":
        check(not b["questions"] and b["state"] and phase=="active" and
              all(x["status"] in SUCCESS|{"failed","cancelled","skipped"} for x in b["state"].values()),"仍有待办")
        b["phase"]="archived"
    else:
        raise Problem(422,"INVALID","未知操作")
    note=q.get("note","")
    if op=="answer":
        note=q["choice"]+" "+note
    if op=="restore":
        note="恢复决定 "+event["id"]+" · 影响 "+", ".join(q["impact"])
    save(s,r,b,who,op,k,note[:1000])
    protect(b)


@router.post("")
def service(q:dict,request:Request,background_tasks:BackgroundTasks,
            authorization:str=Header(""),x_r6:str=Header("")):
    try:
        until=time.monotonic()+min(20,max(0,int(q.get("timeout",12)))) if q.get("op")=="wait" else 0
        while True:
            result=handle(request.app.state.ledger,q,background_tasks,authorization,x_r6)
            if not until or result["events"] or result["blocked"] or time.monotonic()>=until:break
            time.sleep(.75)
        if q["op"] not in READ and q["op"] not in ("flow.task","flow.catalog","flow.results","flow.materials","flow.read_draft","flow.save_draft"):r61.wake.set()
        return result
    except (KeyError,ValueError,TypeError,AttributeError,StopIteration,OverflowError):
        raise Problem(422,"INVALID","字段缺失或类型不正确")


def handle(ledger,q,bg,auth,token):
    if str(q.get("op","")).startswith("flow."):
        from .intent63 import handle as intent
        return intent(ledger,q,auth,token)
    check(q.get("schema")==VERSION and len(canonical(q))<=300000,"协议或请求大小无效")
    op=q["op"]
    check(not (auth and token),"禁止混用身份")
    with ledger.connection(write=True) as sql:
        if auth:
            s=Records(sql,owner(identity(sql,auth)))
            who="Owner"
        else:
            check(len(token)==64,"请先配对","DENIED")
            who=digest(token)
            oid=sql.execute("SELECT id FROM principals WHERE kind='owner' LIMIT 1").fetchone()
            check(oid,"请先初始化个人空间")
            s=Records(sql,actor_for(sql,oid[0]))
            pair=s.latest(PAIR,who)
            if op=="connect" and not pair:
                check(re.fullmatch(r"[\w.-]{1,36}",q["alias"]),"别名无效")
                pair=s.append(PAIR,dict(alias=q["alias"],at=now()),stream=who)
            check(pair and op in AGENT+READ+["connect","goal"],"受限客户端无权操作","DENIED")
            _last_seen[who]=time.monotonic()
        own=who=="Owner"
        if op in ("discover","connect"):
            studies=[dict(completed=bool(r["body"].get("state")) and not r["body"].get("pending") and
                          all(x["status"] in SUCCESS for x in r["body"]["state"].values()),
                          proposed=bool(r["body"].get("draft")),id=r["stream"],goal=r["body"]["goal"],phase=r["body"]["phase"],
                          version=r["version"]) for r in s.heads(K) if own or (who in r["body"]["agents"] and r["body"]["phase"]!="revoked" and (r["body"]["phase"]=="unpaired" or not valid(s,r["body"])))]
            out=dict(schema=VERSION,actor=who,studies=studies,features=["split","auto","protocol.v1","brief","wait","attach"],tools=READ+AGENT+["goal"]+(OWNER if own else []),
                     contract="Python stdout object / Stata result.json; ../input.csv; ../dependencies.json keyed by direct dependency; join receipts",cost=0)
            if own:
                out.update(sources=sources(ledger,s),clients=[dict(id=r["stream"],trusted=bool(s.latest(TRUST,r["stream"])),**r["body"]) for r in s.heads(PAIR)],
                           methods=[dict(id=a["id"],name=a["body"].get("name",a["stream"])) for a in s.heads(assets.METHOD)])
            from .intent63 import OPS, OWNER_ONLY
            out["tools"].extend("flow."+x for x in OPS if own or x not in OWNER_ONLY)
            return out
        check(isinstance(q.get("key"),str) and 0<len(q["key"])<128 or op in READ or op=="renew_preview","需要幂等键")
        if op=="trust":
            check(own and q.get("confirm") is True and s.latest(PAIR,q["agent"]),"请核实配对身份")
            if not s.latest(TRUST,q["agent"]):
                s.append(TRUST,dict(by=who,at=now()),stream=q["agent"])
            return dict(trusted=True)
        task=digest([who,q["key"]]) if op=="goal" else q["id"]
        r=s.latest(K,task)
        if not r:
            check(op=="goal" and q["goal"].strip(),"任务不存在")
            b=dict(id=task,goal=q["goal"],phase="unpaired",revision=0,spent=0,agents=[] if own else [who],
                   events=[],changes=[],attempts=[],state={},questions={},instructions=[],released={},requests={})
        else:
            b=r["body"]
        check(own or who in b["agents"],"非本项目委托","DENIED")
        if not own and b["phase"]!="unpaired":
            check(not valid(s,b) and b["phase"]!="revoked","授权不可用","DENIED")
        protect(b)
        if op=="preview_draft":
            check(own,"需要负责人","DENIED")
            return prepare_draft(ledger,s,copy.deepcopy(b),q)
        if op=="renew_preview":
            check(own,"需要负责人","DENIED")
            return r61.preview(ledger,s,b,q)
        if op=="search":
            check(not valid(s,b),"未获许可","DENIED")
            text=str(q.get("query","")).casefold()
            return dict(id=task,version=r["version"],schema=VERSION,phase=b["phase"],actor=who,
                        name=b["name"],fields=[f for f in b["fields"] if text in str(f).casefold()],
                        methods={i:x for i,x in b["methods"].items() if text in str(x).casefold()})
        if op=="history" and own:
            return dict(history=[dict(id=x["id"],version=x["version"],event=x["body"]["events"][-1])
                         for x in s.history(K) if x["stream"]==task])
        for k,x in b["state"].items():
            if x["status"]=="claimed" and x["expires"]<=now():
                x.update(status="planned")
                r=save(s,r,b,"runtime","expired",k)
        if op=="preflight":
            check(b.get("pending") or b.get("plan"),"尚无计划")
            projection(ledger,s,b)
            active=(b.get("pending") or b)["plan"]
            for e,env in active["locks"].items():
                check(rt.environment(ledger,rt.DEFAULTS[e])==env,"执行环境已改变")
        if op not in READ:
            key=digest([who,q["key"]])
            if key in b["requests"]:
                check(b["requests"][key]==digest(q),"幂等键已用于不同请求")
            else:
                check(q.get("version")==len(b["events"]),"版本已变更，请读取最新状态","STALE")
                b["requests"][key]=digest(q)
                mutate(ledger,s,r,b,q,who,bg)
        response=view(s,b,who,int(q.get("after",0)))
        if op in ("brief","wait"):return r61.brief(response)
        if op=="events":
            return {k:response[k] for k in ("id","schema","actor","version","revision","events","phase","ready","blocked","next","retry")}
        return response

@router.post("/package")
def package(q:dict,request:Request,authorization:str=Header("")):
    """Owner-only, render outside the database transaction, recheck before release."""
    import base64, os, subprocess
    from pathlib import Path
    ledger=request.app.state.ledger
    def collect():
        with ledger.connection() as sql:
            s=Records(sql,owner(identity(sql,authorization)))
            rec=s.latest(K,q.get("id"))
            check(rec,"找不到研究")
            b=rec["body"]
            check(b.get("delivery",{"export":True})["export"],"未批准导出","DENIED")
            check(not valid(s,b) and r61.historical(s,b) and b["phase"] not in ("revoked","stopped"),
                  "导出需要有效授权","DENIED")
            check(q.get("confirm") is True and q.get("version")==len(b["events"]) and
                  q.get("revision")==b["revision"],"版本已变化，请重新核对","STALE")
            projection(ledger,s,b)
            protect(b)
            data=ev.packet(b)
            p=data.get("protocol") or {}
            data["proof"]=ev.proof(s,b,p)
            check(not p.get("require_proof") or data["proof"]["verified"],"证明失效")
            data["style"]="journal" if q.get("style")=="journal" else "academic"
            return canonical(data).encode()
    packet=collect()
    check(len(packet)<8000000,"复审材料过大")
    exe=Path(os.environ.get("ARGO_RENDER_PY",""))
    check(exe.is_file(),"请配置独立出版环境")
    try:
        z=subprocess.run([str(exe),"-I",str(Path(__file__).with_name("r61_render.py"))],
                         input=packet,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=60)
    except (OSError,subprocess.TimeoutExpired):
        raise Problem(409,"RENDER","本地渲染失败，未交付文件")
    check(z.returncode==0 and z.stdout.startswith(b"PK"),"渲染未完成，请检查格式、私有路径或环境")
    check(packet==collect(),"渲染期间授权或版本变化")
    return dict(data=base64.b64encode(z.stdout).decode(),name="Argoism-"+uid()+".zip")
