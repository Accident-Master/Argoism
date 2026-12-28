"""Synthetic A0 only. Inject abandoned attempts, never fabricate engine receipts."""
import secrets
from concurrent.futures import ThreadPoolExecutor

import pytest

from argoism import r6 as r, r61, r61_evidence as ev
from argoism.core import Problem, now, uid
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from tests.test_r6_guards import NODE, _env, _make_small_csv, _stage_import_grant


def test_protocol_and_evidence():
    p=dict(schema="research.protocol.v1",kind="empirical",mode="exploration",proof_method="m")
    b={"methods":{"m":{"proof_status":"needs_reevaluation"}}}
    ev.protocol(None,b,p)
    assert not ev.proof(None,b,p)["verified"]
    with pytest.raises(Problem):
        ev.protocol(None,b,dict(p,require_proof=True))
    for x in ({"状态":"blocked"},{"核验通过":False},{"ok":False}):
        assert ev.blocked(x) and not ev.publication(x)
    assert not ev.payload_ok({"a":[float("inf")]})
    assert not ev.payload_ok({"a":"\0"})
    assert not ev.publication({"核验通过":True})
    t=dict(title="边际效应",sample="合成",unit="元",note="95% 区间",
           rows=[dict(label="模型一",estimate=-.01,low=-.2,high=.1,n=22)])
    assert ev.publication({"table":t})["points"]==[["模型一",-.01,-.2,.1]]
    t["rows"][0]["low"]=1
    assert not ev.publication({"table":t})


def test_cross_engine_contract():
    nodes=[NODE,dict(NODE,id="check",engine="Stata",source="display 1",deps={"verify":"table"})]
    config=dict(engines=["Python","Stata"],limits=dict(per_call=10))
    assert r.validate(nodes,config)==["verify","check"]
    nodes[1]["deps"]["verify"]="wrong"
    with pytest.raises(Problem):
        r.validate(nodes,config)


def test_claim_race_and_unknown(tmp_path):
    with _env(tmp_path) as (ledger,_,c,token,oid,_,_):
        g=_stage_import_grant(c,oid,token,_make_small_csv(leading_zero=True))
        a={"X-R6":secrets.token_hex()}
        o={"Authorization":"Bearer "+token}
        task=None
        def call(headers,op,version=0,code=200,**kw):
            q=dict(schema="research.v1",op=op,version=version,key=uid(),**kw)
            if task:q["id"]=task
            res=c.post("/api/v1/r6",headers=headers,json=q)
            if code is None:return res.status_code
            assert res.status_code==code,(op,res.status_code,res.json().get("error_code"))
            return res.json()
        agent=call(a,"connect",alias="R61")["actor"]
        task=call(a,"goal",goal="计算异常")["id"]
        grant=g["grant_id"]
        x=call(o,"bind",1,scope="合成",grant=grant,agents=[agent],split=True,limits={"calls":1})
        assert x["clock"]["seconds"]==3600 and not x["clock"]["started"]
        call(a,"plan",2,nodes=[NODE],target="核对",reason="首次",assumptions="无")
        x=call(a,"request",3)
        call(o,"approve",4,digest=x["proposal"],confirm=True)
        call(a,"start",5)
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(lambda _:call(a,"claim",6,None,node="verify"),range(2)))==[200,409]
        with ledger.connection(write=True) as sql:
            s=Records(sql,actor_for(sql,oid))
            rec=s.latest(r.K,task)
            b=rec["body"]
            b["dispatch"]="auto"
            b["spent"]=1
            b["state"]["verify"]=dict(status="running",attempt="lost")
            b["attempts"].append(dict(id="lost",node="verify",engine="Python",start=now(-200),
                                      status="running",revision=1))
            r.save(s,rec,b,"fixture","run","verify")
        for _ in range(2):r61.dispatch(ledger,oid,task)
        x=call(o,"status")
        assert x["unknown"]==["verify"] and x["spent"]==1 and not x["ready"]
        call(o,"reconcile",8,409,node="verify",attempt="lost",note="检查记录")
        x=call(o,"reconcile",8,node="verify",attempt="lost",note="测试隔离进程已失联",confirm=True)
        assert x["attempts"][0]["status"]=="unknown" and not x["ready"]
        call(o,"restore",9,409,node="verify",decision=x["events"][-1]["id"],expected_revision=1,impact=[],confirm=True)
        assert c.post("/api/v1/r6/package",headers=a,json=dict(id=task)).status_code in (401,403)
        call(a,"renew_preview",9,403,seconds=600,reason="禁止")
        with ledger.connection(write=True) as sql:
            sql.execute("UPDATE data_grants SET revoked_at=? WHERE id=?",(now(),grant))
        assert not call(o,"status")["can_read"]
        call(o,"renew_preview",9,409,seconds=600,reason="禁止")
        call(a,"brief",9,403)
        call(o,"stop",9)
        r61.dispatch(ledger,oid,task)
        assert call(o,"status")["spent"]==1


@pytest.mark.parametrize("status",["done","failed","running"])
def test_fifth_branch_recovery(status):
    """Synthetic state matrix, never an assertion about the old live study."""
    attempt=dict(id="fifth",node="sim_88",status=status,start=now(-150),
                 revision=1,engine="Python",program="v1",diagnostic="执行中断" if status=="failed" else "")
    b=dict(phase="active",events=[],questions={},spent=5,attempts=[attempt],limits=dict(per_call=60,calls=6,retries=1),
           state=dict(sim_88=dict(status=status,attempt="fifth"),report=dict(status="planned")),
           plan=dict(nodes=dict(sim_88=NODE,report=dict(NODE,deps=dict(sim_88="table")))),signatures={})
    r.protect(b)
    assert r.ready(b)==(["report"] if status=="done" else [])
    assert r61.unknown(b)==(["sim_88"] if status=="running" else [])
    if status=="done":
        b["spent"]=6
        assert not r.ready(b) and "耗尽" in r.blockers(b)["report"]
        attempt["result"]={"payload":{"核验通过":False}}
        r.protect(b)
        assert b["state"]["sim_88"]["status"]=="blocked"
        assert not r.ready(b)
