"""Astra's restore_repair regression, exercising the real isolated Python executor."""
import json
import os
import secrets
import time
from datetime import datetime
from pathlib import Path

from tests.test_r6_guards import NODE, _env, _make_small_csv, _stage_import_grant, uid

GOOD = """import csv,json
rows=list(csv.DictReader(open('../input.csv',encoding='utf-8-sig')))
print(json.dumps(dict(count=len(rows))))"""


def test_restore_approved_repair(tmp_path):
    with _env(tmp_path) as (_, _, c, token, oid, _, _):
        grant = _stage_import_grant(c, oid, token, _make_small_csv(leading_zero=True))
        owner = {"Authorization": "Bearer "+token}
        agent = {"X-R6": secrets.token_hex()}
        state, trace = {}, []

        def send(actor, op, expected=200, **args):
            nonlocal state
            request = dict(schema="research.v1", op=op, id=state.get("id"), key=uid(),
                           version=state.get("version", 0), **args)
            r = c.post("/api/v1/r6", headers=actor, json=request)
            answer = r.json()
            assert r.status_code == expected, (op, r.status_code, answer.get("message"))
            if r.is_success:
                state = answer
            st = state.get("state", {}).get("verify", {})
            trace.append(dict(op=op, actor="Owner" if actor is owner else "agent", http=r.status_code,
                              revision=state.get("revision"), version=state.get("version"),
                              status=st.get("status"), ready=state.get("ready"), spent=state.get("spent"),
                              repair=st.get("repair_of"), reason=answer.get("message"), receipt=st.get("receipt")))
            return answer

        def record():
            print(case, trace[-1]["status"], state["spent"], trace[-1]["reason"] or "OK")
            if os.environ.get("R6_TEST_EVIDENCE"):
                out = Path(os.environ["R6_TEST_EVIDENCE"])/("repair-"+case+".json")
                data = dict(trace=trace, attempts=state["attempts"], changes=state["changes"],
                            events=state["events"], limits=state["limits"])
                out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")

        def plan(nodes, kind):
            send(agent, "plan", nodes=nodes, target="键核对", assumptions="完整面板", reason=kind, change=kind)
            if state["phase"] == "draft":
                send(agent, "request")
                send(owner, "approve", confirm=True, digest=state["proposal"])
                send(agent, "start")

        def claim(k="verify"):
            return send(agent, "claim", node=k)["state"][k]["lease"]

        actor_id = send(agent, "connect", alias="QA")["actor"]
        for case in ("expire", "cancel", "skip", "reject", "supplement", "rebind", "budget"):
            state, trace = {}, []
            send(agent, "goal", goal="检查修复任务")
            send(owner, "bind", agents=[actor_id], engines=["Python"], scope="核对年度键",
                 flexible=True, grant=grant["grant_id"],
                 limits=dict(calls=2 if case=="budget" else 5, retries=1, seconds=20 if case=="expire" else 900))
            node = dict(NODE, optional=True) if case=="skip" else NODE
            extra = dict(NODE, id="extra", source=GOOD)
            peers = [extra] if case=="budget" else []
            plan([dict(node, source='raise ValueError("fixture")'), *peers], "first")
            old = claim()
            send(agent, "run", node="verify", lease=old)
            send(owner, "status")
            first = state["attempts"][0]
            assert first["status"]=="failed" and not first["receipt"] and state["spent"]==1
            assert "verify" not in state["ready"]
            send(agent, "claim", 409, node="verify")
            good = dict(node, source=GOOD)
            plan([good, *peers], "repair")
            assert state["state"]["verify"]["repair_of"]==first["id"] and "verify" in state["ready"]
            if case=="reject":
                old = claim()
                question = send(agent, "ask", node="verify", lease=old, note="继续吗", impact="计数",
                                recommendation="等待答复")["questions"]["verify"]
                send(owner, "answer", node="verify", question=question["id"], choice="reject")
            else:
                send(owner, "skip" if case=="skip" else "cancel", node="verify")
            send(owner, "status")
            held = state["state"]["verify"]
            assert held["status"]==("skipped" if case=="skip" else "cancelled")
            assert "verify" not in state["ready"] and state["spent"]==1
            send(agent, "claim", 409, node="verify")
            restore = dict(node="verify", confirm=True, expected_revision=state["revision"],
                           decision=held["decision"]["id"], impact=held["impact"])
            if case=="expire":
                deferred = state, trace, restore
                continue
            if case=="budget":
                send(agent, "run", node="extra", lease=claim("extra"))
                send(owner, "status")
                assert state["spent"]==2 and state["state"]["extra"]["status"]=="done"
                assert "额度" in send(owner, "restore", 409, **restore)["message"]
                send(agent, "claim", 409, node="verify")
                record()
                continue
            if case=="rebind":
                # An ordinary approval of a different binding is not an explicit repair.
                plan([dict(good, seed=98)], "revise")
                restore["expected_revision"] = state["revision"]
                assert "获准修复" in send(owner, "restore", 409, **restore)["message"]
                send(owner, "status")
                assert state["state"]["verify"]["status"]=="cancelled" and state["spent"]==1
                send(agent, "claim", 409, node="verify")
                record()
                continue
            if case=="supplement":
                plan([good, extra], "supplement")
                send(owner, "status")
                assert state["ready"]==["extra"] and state["state"]["verify"]==held
                child = dict(NODE, id="downstream", engine="join", deps={"verify":"table"}, source="")
                plan([good, extra, child], "supplement")
                send(owner, "status")
                assert state["ready"]==["extra"] and state["spent"]==1
                restore["expected_revision"] = state["revision"]
                send(owner, "restore", 409, **restore)
                restore["impact"] = state["state"]["verify"]["impact"]
                assert set(restore["impact"])=={"verify","downstream"}
            send(owner, "restore", 409, **dict(restore, decision=uid()))
            send(owner, "restore", 409, **dict(restore, impact=[]))
            send(owner, "restore", **restore)
            for actor in (None, agent, owner):
                if actor:
                    send(actor, "status")
                st = state["state"]["verify"]
                assert st["status"]=="planned" and st["repair_of"]==first["id"]
                assert "lease" not in st and "verify" in state["ready"]
                assert state["spent"]==1 and len(state["attempts"])==1
            fresh = claim()
            assert fresh!=old
            denied = send(agent, "run", 409, node="verify", lease=old)
            assert denied["error_code"]=="STALE_LEASE"
            send(agent, "run", node="verify", lease=fresh)
            send(owner, "status")
            a,b = state["attempts"]
            assert a==first and b["id"]!=a["id"] and b["status"]=="done" and b["receipt"]
            assert b["program"]!=a["program"] and b["result"]["payload"]=={"count":144}
            assert state["spent"]==2 and state["state"]["verify"]["receipt"]==b["receipt"]
            if case=="supplement":
                assert "downstream" in state["ready"]
            record()

        case="expire"
        state,trace,restore = deferred
        time.sleep(max(0, datetime.fromisoformat(state["until"]).timestamp()-time.time()+0.1))
        assert "期限" in send(owner, "restore", 403, **restore)["message"]
        send(agent, "claim", 403, node="verify")
        send(owner, "status")
        assert state["spent"]==1 and not state["ready"] and state["state"]["verify"]["status"]=="cancelled"
        record()
