"""Boundary and stale-command tests. Synthetic A0, no model calls."""
import secrets
import time

import pytest
from fastapi.testclient import TestClient

from argoism.api import create_app
from argoism.core import uid
from argoism.r6 import validate
from argoism.r5_preflight import fixed_design_issue
from tests.test_r5_contracts_and_policy import _make_small_csv
from tests.test_live_01 import _env
from tests.test_live_r1_gates import _stage_import_grant

NODE=dict(id="verify",title="核对",question="检查键",engine="Python",source='print("{}")',
          success="按键校验",deps={},output="table",seconds=10,seed=7)


def test_old_design_and_dag():
    issue=fixed_design_issue(_make_small_csv(leading_zero=True))
    print(issue)
    assert "吸收" in issue and "秩" in issue
    from argoism.core import Problem
    config=dict(engines=["Python"],limits=dict(per_call=20))
    for deps in ({"missing":"table"},{"verify":"table"},{"verify":"wrong"}):
        with pytest.raises(Problem):
            validate([dict(NODE,deps=deps)],config)
    assert validate([NODE],config)==["verify"]


def test_policy(tmp_path):
    with _env(tmp_path) as (_,_,c,token,oid,_,_):
        g=_stage_import_grant(c,oid,token,_make_small_csv(leading_zero=True))
        a={"X-R6":secrets.token_hex()}
        other={"X-R6":secrets.token_hex()}
        o={"Authorization":"Bearer "+token}

        def call(actor,op,code=200,**args):
            data=dict(schema="research.v1",op=op,**args)
            r=c.post("/api/v1/r6",headers=actor,json=data)
            print(op,r.status_code,r.json().get("error_code",""))
            assert r.status_code==code,r.text[:160]
            return r.json()

        aid=call(a,"connect",alias="agent")["actor"]
        call(other,"connect",alias="other")
        for exp in (False,True):
            goal=dict(version=0,key=uid(),goal="城市变化")
            r=call(a,"goal",**goal)
            assert call(a,"goal",**goal)["version"]==1
            task=r["id"]
            call(other,"status",403,id=task)
            def send(actor,op,code=200,**args):
                nonlocal r
                v=call(actor,op,code,id=task,key=uid(),version=r["version"],**args)
                if code==200:
                    r=v
                return v
            send(o,"bind",grant=g["grant_id"],scope="本机描述",agents=[aid],
                 limits=dict(calls=1,seconds=2 if exp else 180))
            if exp:
                time.sleep(2.1)
                call(a,"status",403,id=task)
                assert call(o,"status",id=task)["blocked"]
                continue
            spec=dict(reason="初版",target="年度",assumptions="不插值")
            send(a,"plan",409,nodes=[NODE,dict(NODE,id="second")],**spec)
            send(a,"plan",nodes=[NODE],**spec)
            send(a,"request")
            send(a,"approve",403,confirm=True,digest=r["proposal"])
            send(o,"approve",409,digest="wrong",confirm=True)
            send(o,"approve",confirm=True,digest=r["proposal"])
            send(a,"start")
            call(a,"claim",409,id=task,key=uid(),node="verify",version=2)
            send(a,"claim",node="verify")
            lease=r["state"]["verify"]["lease"]
            for attr in ("success","source","input","receipt"):
                send(a,"run",409,node="verify",lease=lease,**{attr:"fake"})
            send(a,"heartbeat",node="verify",lease=lease)
            send(a,"ask",node="verify",lease=lease,note="问题",impact="口径",recommendation="复核")
            send(o,"answer",409,node="verify",question="outdated",choice="keep")
            send(o,"answer",node="verify",question=r["questions"]["verify"]["id"],choice="keep")
            send(o,"pause")
            send(a,"claim",409,node="verify")
            send(o,"revoke")
            call(a,"status",403,id=task)
            assert r["spent"]==0

def test_publish_attempts_to_method_library(tmp_path):
    with _env(tmp_path) as (_,_,c,token,oid,_,_):
        g=_stage_import_grant(c,oid,token,_make_small_csv(leading_zero=True))
        a={"X-R6":secrets.token_hex()}
        o={"Authorization":"Bearer "+token}
        state={}
        def send(actor,op,**args):
            data=dict(schema="research.v1",op=op,id=state.get("id"),key=uid(),version=state.get("version",0),**args)
            res=c.post("/api/v1/r6",headers=actor,json=data)
            assert res.status_code==200,(op,res.status_code,res.text[:180])
            if op!="discover":
                state.clear()
                state.update(res.json())
            return res.json()
        agent=send(a,"connect",alias="analyst")["actor"]
        send(a,"goal",goal="本地方法沉淀")
        send(o,"bind",agents=[agent],scope="限定虚构数据",grant=g["grant_id"],engines=["Python"],limits=dict(calls=2))
        for idx,program in enumerate(('raise ValueError("test")','print(\'{"rows_checked":true}\')')):
            send(a,"plan",nodes=[dict(NODE,source=program)],assumptions="原样读取",target="程序可执行性",
                 reason="检查方法库来源",change="repair" if idx else "first")
            assert state["phase"]=="draft"
            send(a,"request")
            send(o,"approve",digest=state["proposal"],confirm=True)
            send(a,"start")
            send(a,"claim",node="verify")
            send(a,"run",node="verify",lease=state["state"]["verify"]["lease"])
            send(o,"status")
            attempt=state["attempts"][-1]
            assert attempt["status"]==("done" if idx else "failed"),attempt["diagnostic"]
            send(o,"candidate",expected_revision=state["revision"],execution_revision=attempt["revision"],
                 receipt=attempt.get("receipt"),node="verify",attempt=attempt["id"],note="保留来源待复核")
            mid=state["candidates"][attempt["id"]]
            assert any(m["id"]==mid for m in send(o,"discover")["methods"])
            from argoism.mixed_records import Records
            from argoism.study_service import actor_for
            from argoism import research_assets
            with c.app.state.ledger.connection() as sql:
                method=Records(sql,actor_for(sql,oid)).get(mid,research_assets.METHOD)["body"]
            assert method["status"]=="candidate" and not method["proof"]
            assert method["implementations"]["Python"]==program and method["location"].endswith(attempt["id"])
            print("catalog",attempt["status"],mid,method["status"])
        assert state["spent"]==2
