"""Owner intent preservation across legitimate R6 plan changes, only temporary synthetic data."""
import json,os,secrets
from pathlib import Path
from tests.test_r6_guards import _env,_stage_import_grant,_make_small_csv,NODE,uid
def node(k):
    return dict(NODE,id=k,title=k,source="""import csv,json
rows=list(csv.DictReader(open('../input.csv',encoding='utf-8-sig')))
print(json.dumps(dict(audited=len(rows))))""")

def test_owner_decisions_survive_plan_replacement(tmp_path):
    evidence={}
    with _env(tmp_path) as (_,_,c,token,oid,_,_):
        grant=_stage_import_grant(c,oid,token,_make_small_csv(leading_zero=True))["grant_id"]
        agent={"X-R6":secrets.token_hex()}
        owner={"Authorization":"Bearer "+token}
        rec={}
        def req(w,op,code=200,**kw):
            data=dict(schema="research.v1",op=op,version=rec.get("version",0),key=uid(),id=rec.get("id"),**kw)
            r=c.post("/api/v1/r6",headers=w,json=data)
            assert r.status_code==code,(op,r.status_code,r.json().get("message"))
            if code==200:
                rec.clear()
                rec.update(r.json())
            else:
                result["denials"].append([op,code,r.json().get("error_code")])
            return r.json()

        def run(name):
            lease=req(agent,"claim",node=name)["state"][name]["lease"]
            req(agent,"run",node=name,lease=lease)
            req(owner,"status")
            return rec["attempts"][-1]

        def revise(nodes,change="supplement"):
            req(agent,"plan",nodes=nodes,target="核对行数",assumptions="不改变样本",reason="核对",change=change)
            if rec["phase"]=="draft":
                req(agent,"request")
                req(owner,"approve",confirm=True,digest=rec["proposal"])
                req(agent,"start")
            assert rec["phase"]=="active"

        def snapshot():
            return {k:rec[k] for k in ("phase","revision","ready","spent","state")}

        aid=req(agent,"connect",alias="research")["actor"]
        for case in ("cancel","skip","reject","repair_sibling"):
            result=evidence[case]={"denials":[]}
            rec.clear()
            req(agent,"goal",goal=case)
            req(owner,"bind",agents=[aid],engines=["Python"],grant=grant,scope="行数检查",flexible=True,
                limits=dict(calls=8,retries=1))
            base=node("counts")
            if case=="skip":
                base["optional"]=True
            if case=="repair_sibling":
                base["source"]="raise ValueError('failed')"
            child=dict(node("summary"),engine="join",deps={"counts":"table"},source="")
            end=dict(child,id="end",deps={"summary":"table"})
            sibling=dict(node("peer"),source="raise ValueError('peer')")
            nodes=[base,child,end,sibling]
            revise(nodes,"first")
            old=req(agent,"claim",node="counts")["state"]["counts"]["lease"]
            if case in ("cancel","skip"):
                req(owner,"take")
                req(owner,"return")
                req(owner,case,node="counts")
            elif case=="reject":
                req(agent,"ask",node="counts",lease=old,note="继续吗",impact="执行范围",recommendation="等待答复")
                req(owner,"answer",node="counts",question=rec["questions"]["counts"]["id"],choice="reject")
            else:
                req(agent,"run",node="counts",lease=old)
            req(owner,"status")
            original=rec["state"]["counts"]
            assert original["status"]==dict(skip="skipped",repair_sibling="failed").get(case,"cancelled")
            result["before"]=snapshot()

            def protected():
                req(owner,"status")
                before=snapshot()
                assert not set(rec["ready"]).intersection({"counts","summary","end"})
                assert rec["state"]["counts"]==original
                for k in ("summary","end"):
                    assert "counts" in rec["state"][k]["blocked"]
                    req(agent,"claim",409,node=k)
                req(agent,"claim",409,node="counts")
                req(agent,"run",409,node="counts",lease=old)
                req(owner,"status")
                assert snapshot()==before and not any(a.get("receipt") for a in rec["attempts"] if a["node"]=="counts")

            nodes.append(node("extra"))
            revise(nodes)
            assert rec["revision"]==2 and rec["phase"]=="active"
            protected()
            assert rec["spent"]==result["before"]["spent"]
            result["after"]=snapshot()
            if case=="cancel":
                assert run("extra")["result"]["payload"]=={"audited":144}
            if case in ("cancel","repair_sibling"):
                assert run("peer")["status"]=="failed"
                nodes[3]=node("peer")
                revise(nodes,"repair")
                assert "peer" in rec["ready"]
                protected()
            if case=="repair_sibling":
                revise(nodes,"repair")
                protected()
                broken=dict(base,source="raise ValueError('second')")
                nodes[0]=broken
                revise(nodes,"repair")
                assert run("counts")["status"]=="failed"
                revise(nodes+[node("more")])
                assert "counts" not in rec["ready"] and "耗尽" in rec["state"]["counts"]["blocked"]
                req(agent,"claim",409,node="counts")
                req(agent,"plan",409,nodes=[node("counts"),*nodes[1:]],change="repair",
                    target="核对行数",assumptions="不改变样本",reason="额度不足")
            else:
                if case=="cancel":
                    revise(nodes[3:],"remove")
                    nodes[0]=dict(base,title="同 ID 改名")
                    revise(nodes,"reinsert")
                    protected()
                    assert rec["state"]["extra"]["status"]=="reused"
                decision=original["decision"]
                restore=dict(node="counts",decision=decision["id"],impact=original["impact"],
                             expected_revision=rec["revision"],confirm=True)
                req(agent,"restore",403,**restore)
                req(owner,"restore",409,**dict(restore,impact=[]))
                req(owner,"restore",409,**dict(restore,expected_revision=0))
                req(owner,"restore",**restore)
                assert "counts" in rec["ready"]
                req(agent,"run",409,node="counts",lease=old)
                if case=="cancel":
                    assert run("counts")["result"]["payload"]=={"audited":144}
                    assert "summary" in rec["ready"] and "end" not in rec["ready"]
                    assert run("summary")["status"]=="done" and "end" in rec["ready"]
            result.update(final=snapshot(),events=rec["events"],approvals=[j["approved_by"] for j in rec["changes"]])
            print(case,original["status"],"preserved; rejected requests",len(result["denials"]))
            if os.getenv("R6_TEST_EVIDENCE"):
                (Path(os.environ["R6_TEST_EVIDENCE"])/(case+".json")).write_text(
                    json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
