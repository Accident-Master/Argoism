"""Bidirectional Researcher <-> Agent collaboration tests for Argoism Live / R5.

Covers:
  - verify_sample_keys end-to-end: owner sends -> independent claim -> executing -> preflight check -> completed -> next-step effect
  - stage_already_passed explicit rejection (no false completion)
  - unsupported intent rejection (no natural-language-to-code, shell, SQL, or auto-approve)
  - Agent proactive decision question -> decision-lock mismatch refused -> wrong-task refused -> retain branch -> revise branch creates revision proposal without mutating frozen run
  - safe-point pause_and_handoff (in-flight -> pause_requested -> handed_off blocks claims/trigger) and verified return_to_agent (checks digest, expiry, pairing, budget, stage)
  - competing clients, expired lease reclaim with bumped epoch, stale-epoch ack rejection, idempotent replay
  - privacy boundary: local_note never leaves server to delegate endpoints
  - client presence honestly reports waiting_client when disconnected
  - human review record persisted independently of automatic verification
  - strict browser-origin block on local client collab endpoints
"""
from contextlib import contextmanager
import uuid

import pytest

from argoism import live_collab as lcol
from argoism import r5_contracts as r5c
from argoism import r5_pilot
from argoism.core import now
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from tests.test_live_01 import _env, _hdr, _seed_awaiting_run


@contextmanager
def _prep(monkeypatch, tmp_path):
    monkeypatch.setattr(r5_pilot, "start", lambda ledger: None)
    with _env(tmp_path) as (ledger, broker, client, otok, oid, pid, ckey):
        rid = _seed_awaiting_run(ledger, oid, pid, metadata=True)
        yield ledger, broker, client, otok, oid, pid, ckey, rid


def _ohdr(otok):
    return _hdr(otok, str(uuid.uuid4()))


def _chdr(ckey):
    return {"X-Argo-Live-Client": ckey}


def test_collab_command_claim_execute_and_local_note_isolation(tmp_path, monkeypatch):
    with _prep(monkeypatch, tmp_path) as (ledger, broker, client, otok, oid, pid, ckey, rid):
        # Initially no client has polled -> honest waiting_client presence.
        ov0 = client.get(f"/api/v1/live/runs/{rid}/collab", headers=_ohdr(otok))
        assert ov0.status_code == 200
        assert ov0.json()["presence"]["state"] == "waiting_client"
        assert ov0.json()["presence"]["label"] == "等待客户端连接"
        assert ov0.json()["review_record"] is None

        # Unsupported intent rejected explicitly.
        bad = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "run_shell_command", "node_key": "argoism_scheduler"},
        )
        assert bad.status_code == 422 and bad.json()["error_code"] == "UNSUPPORTED_INTENT"

        # Browser origin blocked on local client collab endpoint.
        blocked = client.get(
            f"/api/v1/live/client/collab/poll?pilot_run_id={rid}",
            headers={**_chdr(ckey), "Origin": "https://evil.example"},
        )
        assert blocked.status_code == 403

        # Researcher sends verify_sample_keys with a local-only note.
        secret_note = "INTERNAL_LOCAL_NOTE_DO_NOT_LEAK_7788"
        idem = "cmd-keys-" + uuid.uuid4().hex
        sent = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "verify_sample_keys", "node_key": "argoism_scheduler", "note": secret_note, "idempotency_key": idem},
        )
        assert sent.status_code == 200, sent.text
        msg_id = sent.json()["msg"]["id"]
        assert sent.json()["msg"]["state"] == "queued"
        assert sent.json()["msg"]["local_note"] == secret_note

        # Idempotent replay returns exact same message without duplicating.
        replay = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "verify_sample_keys", "node_key": "argoism_scheduler", "note": secret_note, "idempotency_key": idem},
        )
        assert replay.status_code == 200 and replay.json()["deduplicated"] is True and replay.json()["msg"]["id"] == msg_id

        # Delegate polls: local_note MUST NOT leak!
        poll = client.get(f"/api/v1/live/client/collab/poll?pilot_run_id={rid}&after_seq=0&client_id=worker-a", headers=_chdr(ckey))
        assert poll.status_code == 200
        assert secret_note not in poll.text
        assert poll.json()["messages"][0]["id"] == msg_id

        # Presence is now connected.
        ov1 = client.get(f"/api/v1/live/runs/{rid}/collab", headers=_ohdr(otok)).json()
        assert ov1["presence"]["state"] == "connected"

        # Worker A claims atomically; Worker B cannot double-claim.
        c_a = client.post("/api/v1/live/client/collab/claim", headers=_chdr(ckey), json={"pilot_run_id": rid, "client_id": "worker-a"})
        assert c_a.status_code == 200 and c_a.json()["claimed"] is True
        epoch_a = c_a.json()["msg"]["lease_epoch"]
        c_b = client.post("/api/v1/live/client/collab/claim", headers=_chdr(ckey), json={"pilot_run_id": rid, "client_id": "worker-b"})
        assert c_b.status_code == 200 and c_b.json()["claimed"] is False

        # Wrong client cannot report on Worker A's lease.
        wrong_holder = client.post(
            f"/api/v1/live/client/collab/{msg_id}/report", headers=_chdr(ckey),
            json={"pilot_run_id": rid, "client_id": "worker-b", "lease_epoch": epoch_a, "status": "executing", "summary": "hijack"},
        )
        assert wrong_holder.status_code == 409 and wrong_holder.json()["error_code"] == "LEASE_HOLDER_MISMATCH"

        # Simulate Worker A crash + lease expiry -> Worker B reclaims with bumped epoch!
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, oid))
            rec = s.latest(lcol.LIVE_COLLAB_MSG_KIND, msg_id)
            s.append(lcol.LIVE_COLLAB_MSG_KIND, dict(rec["body"], lease_expires_at=now(-10)), stream=msg_id, previous=rec["id"])
        c_b2 = client.post("/api/v1/live/client/collab/claim", headers=_chdr(ckey), json={"pilot_run_id": rid, "client_id": "worker-b"})
        assert c_b2.status_code == 200 and c_b2.json()["claimed"] is True
        epoch_b = c_b2.json()["msg"]["lease_epoch"]
        assert epoch_b == epoch_a + 1

        # Late ack from zombie Worker A is rejected (stale epoch)!
        stale = client.post(
            f"/api/v1/live/client/collab/{msg_id}/report", headers=_chdr(ckey),
            json={"pilot_run_id": rid, "client_id": "worker-a", "lease_epoch": epoch_a, "status": "completed", "summary": "late"},
        )
        assert stale.status_code == 409 and stale.json()["error_code"] == "STALE_LEASE_EPOCH"

        # Metadata-only preflight MUST NOT pass verification.
        pf_meta = client.post("/api/v1/live/client/collab/preflight-check", headers=_chdr(ckey), json={"pilot_run_id": rid})
        assert pf_meta.status_code == 200 and pf_meta.json()["ok"] is False and pf_meta.json()["verification_status"] == "metadata_only"

        # Attach a real 17-col synthetic CSV -> 13-col compute grant so dual-layer preflight passes.
        from tests.test_live_r1_gates import _attach_real_csv_plan
        _attach_real_csv_plan(ledger, client, oid, otok, rid)
        pf = client.post("/api/v1/live/client/collab/preflight-check", headers=_chdr(ckey), json={"pilot_run_id": rid})
        assert pf.status_code == 200 and pf.json()["ok"] is True and pf.json()["verification_status"] == "verified"
        ev_dig = pf.json()["evidence_digest"]

        # Worker B completes and replays same ack idempotently.
        ack_key = "ack-final-b"
        done = client.post(
            f"/api/v1/live/client/collab/{msg_id}/report", headers=_chdr(ckey),
            json={
                "pilot_run_id": rid, "client_id": "worker-b", "lease_epoch": epoch_b,
                "status": "completed", "summary": "样本键只读核验通过",
                "evidence_digest": ev_dig, "next_stage_effect": "前置核验通过，放行下一步",
                "idempotency_key": ack_key,
            },
        )
        assert done.status_code == 200 and done.json()["msg"]["state"] == "completed"
        done2 = client.post(
            f"/api/v1/live/client/collab/{msg_id}/report", headers=_chdr(ckey),
            json={
                "pilot_run_id": rid, "client_id": "worker-b", "lease_epoch": epoch_b,
                "status": "completed", "summary": "样本键只读核验通过",
                "idempotency_key": ack_key,
            },
        )
        assert done2.status_code == 200 and done2.json()["deduplicated"] is True

        # State reflects real precheck effect on next step order.
        ov2 = client.get(f"/api/v1/live/runs/{rid}/collab", headers=_ohdr(otok)).json()
        assert ov2["state"]["precheck_status"] == "passed"
        assert ov2["state"]["precheck_digest"] == ev_dig
        assert "前置核验通过" in ov2["state"]["next_step_hint"]


def test_collab_stage_passed_rejection_and_historical_annotation(tmp_path, monkeypatch):
    with _prep(monkeypatch, tmp_path) as (ledger, broker, client, otok, oid, pid, ckey, rid):
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, oid))
            rec = s.latest(r5c.PILOT_RUN_KIND, rid)
            s.append(r5c.PILOT_RUN_KIND, dict(rec["body"], phase="complete"), stream=rid, previous=rec["id"])

        rej = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "verify_sample_keys", "node_key": "archive"},
        )
        assert rej.status_code == 200
        assert rej.json()["msg"]["state"] == "rejected"
        assert rej.json()["msg"]["status_reason"] == "STAGE_ALREADY_PASSED"

        ann = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "annotate_node", "node_key": "archive", "note": "历史节点核对无误"},
        )
        assert ann.status_code == 200 and ann.json()["msg"]["state"] == "recorded"
        # Annotations are never queued/claimable by delegate clients.
        cl = client.post("/api/v1/live/client/collab/claim", headers=_chdr(ckey), json={"pilot_run_id": rid, "client_id": "w1"})
        assert cl.status_code == 200 and cl.json()["claimed"] is False

        # Human review record is independent and persists explicitly (not auto-accepted).
        rv = client.post(f"/api/v1/live/runs/{rid}/review", headers=_ohdr(otok), json={"status": "reviewed_not_accepted", "note": "待补稳健性"})
        assert rv.status_code == 200 and rv.json()["review_record"]["auto_accepted"] is False
        snap = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid}", headers=_ohdr(otok)).json()
        assert snap["review_record"]["label"] == "已复核（未正式接纳）"


def test_collab_agent_question_decision_lock_retain_and_revise(tmp_path, monkeypatch):
    with _prep(monkeypatch, tmp_path) as (ledger, broker, client, otok, oid, pid, ckey, rid):
        rid2 = _seed_awaiting_run(ledger, oid, pid)
        plan_before = None
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, oid))
            rb = s.latest(r5c.PILOT_RUN_KIND, rid)["body"]
            plan_before = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]

        # Delegate raises decision question on rid.
        ask = client.post(
            "/api/v1/live/client/collab/ask", headers=_chdr(ckey),
            json={"pilot_run_id": rid, "node_key": "argoism_scheduler", "issue_code": "sample_scope_divergence", "idempotency_key": "q1"},
        )
        assert ask.status_code == 200
        qm = ask.json()["msg"]
        qid, dlock = qm["id"], qm["decision_lock"]

        # Wrong task reply refused!
        wrong_task = client.post(
            f"/api/v1/live/runs/{rid2}/collab/command", headers=_ohdr(otok),
            json={"intent": "reply_question", "question_id": qid, "decision_lock": dlock, "choice": "retain"},
        )
        assert wrong_task.status_code == 409 and wrong_task.json()["error_code"] == "WRONG_TASK"

        # Bad decision lock refused!
        bad_lock = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "reply_question", "question_id": qid, "decision_lock": "bad-lock", "choice": "retain"},
        )
        assert bad_lock.status_code == 409 and bad_lock.json()["error_code"] == "DECISION_LOCK_MISMATCH"

        # Valid retain reply -> client claims & reads exact retain branch.
        rep = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "reply_question", "question_id": qid, "decision_lock": dlock, "choice": "retain"},
        )
        assert rep.status_code == 200 and rep.json()["msg"]["decision"]["choice"] == "retain"
        cl = client.post("/api/v1/live/client/collab/claim", headers=_chdr(ckey), json={"pilot_run_id": rid, "client_id": "worker-q"})
        assert cl.json()["claimed"] is True and cl.json()["msg"]["decision"]["choice"] == "retain"

        # Second question answered with revise -> creates pending revision proposal WITHOUT mutating frozen plan!
        ask2 = client.post(
            "/api/v1/live/client/collab/ask", headers=_chdr(ckey),
            json={"pilot_run_id": rid, "node_key": "argoism_scheduler", "issue_code": "boundary_check_notice", "idempotency_key": "q2"},
        )
        qm2 = ask2.json()["msg"]
        rev_rep = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "reply_question", "question_id": qm2["id"], "decision_lock": qm2["decision_lock"], "choice": "revise"},
        )
        assert rev_rep.status_code == 200 and rev_rep.json()["msg"]["revision_id"]
        ov = client.get(f"/api/v1/live/runs/{rid}/collab", headers=_ohdr(otok)).json()
        assert len(ov["revisions"]) == 1
        assert ov["revisions"][0]["mutated_frozen_record"] is False
        assert ov["state"]["handoff_state"] == "handed_off"
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, oid))
            rb_after = s.latest(r5c.PILOT_RUN_KIND, rid)["body"]
            plan_after = s.latest(r5c.PILOT_PLAN_KIND, rb_after["plan_id"])["body"]
            assert plan_after == plan_before


def test_collab_safe_point_pause_handoff_and_verified_return(tmp_path, monkeypatch):
    with _prep(monkeypatch, tmp_path) as (ledger, broker, client, otok, oid, pid, ckey, rid):
        from tests.test_live_r1_gates import _attach_real_csv_plan
        _attach_real_csv_plan(ledger, client, oid, otok, rid)
        # Issue an active pairing so return_to_agent grant check passes.
        pair = client.post("/api/v1/live/pairings", headers=_ohdr(otok), json={"pilot_run_id": rid, "alias": "demo-h", "allow_execute": True})
        assert pair.status_code == 200

        # Mark one node as in-flight running -> pause_and_handoff MUST become pause_requested first!
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, oid))
            rec = s.latest(r5c.PILOT_RUN_KIND, rid)
            rb = dict(rec["body"], phase="active")
            rb["nodes"]["r3_execute"] = dict(rb["nodes"]["r3_execute"], state="running")
            s.append(r5c.PILOT_RUN_KIND, rb, stream=rid, previous=rec["id"])

        p_req = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "pause_and_handoff", "node_key": "r3_execute"},
        )
        assert p_req.status_code == 200
        assert p_req.json()["msg"]["state"] == "pause_requested"
        p_id = p_req.json()["msg"]["id"]

        # While r3_execute is still running, worker CANNOT prematurely force handed_off!
        cl_p = client.post("/api/v1/live/client/collab/claim", headers=_chdr(ckey), json={"pilot_run_id": rid, "client_id": "w1"})
        assert cl_p.json()["claimed"] is True
        early_p = client.post(
            f"/api/v1/live/client/collab/{p_id}/report", headers=_chdr(ckey),
            json={"pilot_run_id": rid, "client_id": "w1", "lease_epoch": cl_p.json()["msg"]["lease_epoch"], "status": "handed_off", "summary": "too early"},
        )
        assert early_p.status_code == 409 and early_p.json()["error_code"] == "STEP_STILL_RUNNING"

        # Once the running node exits (reaches safe point), safe-point handoff completes.
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, oid))
            rec = s.latest(r5c.PILOT_RUN_KIND, rid)
            rb_done = dict(rec["body"])
            rb_done["nodes"]["r3_execute"] = dict(rb_done["nodes"]["r3_execute"], state="done")
            s.append(r5c.PILOT_RUN_KIND, rb_done, stream=rid, previous=rec["id"])
        ack_p = client.post(
            f"/api/v1/live/client/collab/{p_id}/report", headers=_chdr(ckey),
            json={"pilot_run_id": rid, "client_id": "w1", "lease_epoch": cl_p.json()["msg"]["lease_epoch"], "status": "handed_off", "summary": "safe point"},
        )
        assert ack_p.status_code == 200 and ack_p.json()["msg"]["state"] == "handed_off"

        # While handed_off, verify_sample_keys cannot be claimed and preflight-check is blocked!
        client.post(f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok), json={"intent": "verify_sample_keys", "node_key": "r3_execute"})
        cl_blocked = client.post("/api/v1/live/client/collab/claim", headers=_chdr(ckey), json={"pilot_run_id": rid, "client_id": "w1"})
        assert cl_blocked.json()["claimed"] is False
        pf_blocked = client.post("/api/v1/live/client/collab/preflight-check", headers=_chdr(ckey), json={"pilot_run_id": rid})
        assert pf_blocked.status_code == 409 and pf_blocked.json()["error_code"] == "HANDOFF_ACTIVE"

        # Version mismatch on return_to_agent is rejected!
        bad_ret = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "return_to_agent", "expected_frozen_spec_digest": "wrong-digest"},
        )
        assert bad_ret.status_code == 409 and bad_ret.json()["error_code"] == "VERSION_MISMATCH"

        # Valid return_to_agent clears handoff and lets queued verify_sample_keys proceed!
        ok_ret = client.post(
            f"/api/v1/live/runs/{rid}/collab/command", headers=_ohdr(otok),
            json={"intent": "return_to_agent", "expected_phase": "active"},
        )
        assert ok_ret.status_code == 200
        assert ok_ret.json()["collab"]["state"]["handoff_state"] == "agent_active"
        cl_next = client.post("/api/v1/live/client/collab/claim", headers=_chdr(ckey), json={"pilot_run_id": rid, "client_id": "w1"})
        assert cl_next.json()["claimed"] is True
