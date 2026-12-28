"""Live-01-R1a: receipt reconciliation across dropped responses, tracking loss, restart and replay.

These tests use the real Live routes, real R5 delegate HTTP route and the real SQLite
ledger. Only the MCP transport is replaced by an in-process stand-in; no estimator runs.
"""
from contextlib import contextmanager
from pathlib import Path
import json
import threading
import time
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from argoism import live_routes as lr
from argoism import r5_contracts as r5c
from argoism import r5_pilot
from argoism.api import create_app
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from tests.test_live_01 import _env, _hdr, _seed_awaiting_run


@contextmanager
def _prepared(monkeypatch, tmp_path, *, metadata=False):
    """Isolated synthetic_practice fixture with the R5 coordinator disabled."""
    monkeypatch.setattr(r5_pilot, "start", lambda ledger: None)
    with _env(tmp_path) as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id, metadata=metadata)
        yield ledger, broker, client, otok, owner_id, proj_id, ckey, rid


def _headers(otok):
    return _hdr(otok, str(uuid.uuid4()))


def _intent(client, ckey, window, action="run-approved", alias="audit"):
    r = client.post("/api/v1/live/client/intent", headers={"X-Argo-Live-Client": ckey},
                    json={"action": action, "alias": alias, "window_session_id": window})
    assert r.status_code == 200, r.text
    return r.json()


def _authorize(client, otok, request_id, rid, alias="audit"):
    r = client.post(f"/api/v1/live/intents/{request_id}/authorize", headers=_headers(otok),
                    json={"pilot_run_id": rid, "alias": alias})
    assert r.status_code == 200, r.text
    return r.json()


def _ready(client, otok, rq):
    body = {k: rq[k] for k in ("request_id", "handshake_nonce", "window_session_id", "pilot_run_id", "plan_id", "pairing_id", "frozen_spec_digest")}
    body["view_state"] = "visible_focused"
    return client.post("/api/v1/live/ui-ready", headers=_headers(otok), json=body)


def _triggered_request(client, ckey, otok, rid, win):
    """First-use flow: intent -> Owner confirmation -> exact handshake -> automatic trigger."""
    first = _intent(client, ckey, win)
    assert first["state"] == "awaiting_owner_confirm"
    detail = _authorize(client, otok, first["request_id"], rid)
    assert detail["state"] == "awaiting_window" and detail["handshake_nonce"]
    return client, first["request_id"], detail, win


def _views(client, ckey, otok, request_id, rid):
    """Read owner detail, client status, CLI status output and ledger."""
    owner = client.get(f"/api/v1/live/intents/{request_id}", headers=_headers(otok))
    assert owner.status_code == 200, owner.text
    clientst = client.get(f"/api/v1/live/client/status/{request_id}", headers={"X-Argo-Live-Client": ckey})
    assert clientst.status_code == 200, clientst.text
    cli = _intent(client, ckey, "", action="status", alias="audit")
    snap = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid}", headers=_headers(otok)).json()
    return owner.json(), clientst.json(), cli, snap


def _assert_views_agree(owner, cli, *, state, started, receipt, is_terminal):
    for name, view in (("owner", owner), ("client", cli)):
        assert view["state"] == state, (name, view.get("state"), state)
        assert view["started"] is started, (name, view.get("started"))
        assert view["trigger_receipt_id"] == receipt, (name, view.get("trigger_receipt_id"))
        assert view["is_terminal"] is is_terminal, (name, view.get("is_terminal"))


def _r5_trigger(client, token, rid):
    r = client.post(f"/api/v1/r5/delegate/pilots/{rid}/execute", headers=_hdr(token, "live-exec-" + rid), json={})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data.get("receipt_id")
    return data


def _make_standin(client, *, lose_response=False, tracking="interrupted", reject=False, unknown_without_r5=False):
    calls = {"dispatch": 0, "r5": 0, "receipts": [], "tokens": []}

    async def standin(port, run, token, on_step, stop):
        calls["dispatch"] += 1
        calls["tokens"].append(token)
        assert not stop()
        if reject:
            on_step("r5_request_execute", "failed", "单次执行触发被明确拒绝", "r5_request_execute", None)
            return {"triggered": False, "reason": "execute_rejected"}
        if unknown_without_r5:
            raise TimeoutError("synthetic transport loss before any confirmed commit")
        data = _r5_trigger(client, token, run)
        calls["r5"] += 1
        calls["receipts"].append(data["receipt_id"])
        if lose_response:
            raise TimeoutError("synthetic response lost after the R5 ledger committed")
        on_step("r5_request_execute", "done", "已取得唯一执行回执", "r5_request_execute", data["receipt_id"])
        return {"triggered": True, "tracking": tracking, "last_phase": data.get("phase") or "active", "receipt_id": data["receipt_id"]}

    return standin, calls


def _wait_worker_done(client, ckey, request_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = client.get(f"/api/v1/live/client/status/{request_id}", headers={"X-Argo-Live-Client": ckey}).json()
        if not last.get("worker_active") and last.get("state") not in ("triggering",):
            return last
        time.sleep(0.03)
    return last


@pytest.mark.parametrize("lose_response", [False, True])
def test_r1a_receipt_survives_dropped_response_and_tracks_interruption(tmp_path, monkeypatch, lose_response):
    with _prepared(monkeypatch, tmp_path) as (ledger, b, client, otok, oid, pid, ckey, rid):
        win = "r1a-" + uuid.uuid4().hex
        standin, calls = _make_standin(client, lose_response=lose_response, tracking="interrupted")
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, win)
            ready = _ready(client, otok, detail)
            assert ready.status_code == 200, ready.text
            st = _wait_worker_done(client, ckey, req_id)
            assert calls["dispatch"] == 1 and calls["r5"] == 1
            owner, cli, status_view, snap = _views(client, ckey, otok, req_id, rid)
            receipt = calls["receipts"][0]
            _assert_views_agree(owner, cli, state="triggered", started=True, receipt=receipt, is_terminal=False)
            assert owner["receipt_status"] == "confirmed" and cli["receipt_status"] == "confirmed"
            assert owner["tracking_state"] == "interrupted" and cli["tracking_state"] == "interrupted"
            assert owner["phase"] == "active" and cli["phase"] == "active" and snap["run"]["phase"] == "active"
            assert owner["message"] == cli["message"] and "状态跟踪已中断" in cli["message"]
            assert owner["pilot_run_id"] == cli["pilot_run_id"] == rid
            assert snap["run"]["delegate_trigger"]["receipt_id"] == receipt
            # One actual trigger event, one receipt; the stale "failed" claim is never written.
            with ledger.connection() as sql:
                records = Records(sql, actor_for(sql, oid))
                saved = records.latest(r5c.PILOT_RUN_KIND, rid)["body"]
                assert saved["nodes"]["preflight_recheck"]["state"] == "waiting"  # fixture never runs the estimator
            trig_events = [e for e in snap["pilot_events"] if e.get("verb") == "delegate_triggered"]
            assert len(trig_events) == 1
            assert snap["run"]["budget_used"] == {"stata_main": 0, "python_check": 0, "stata_ref": 0}
            assert not any(e.get("status") == "failed" and e.get("actor") == "local_client" for e in snap["live_events"])
            reconciler_evs = [e for e in snap["live_events"] if e.get("actor") == "receipt_reconciler"]
            if lose_response:
                # A dropped response after R5 commit MUST recover through receipt reconciliation.
                assert reconciler_evs, "expected receipt_reconciler recovery event after dropped response"
                assert any(e.get("action") == "reconcile_receipt" and e.get("receipt_id") == receipt and e.get("request_id") == req_id for e in reconciler_evs)
            else:
                # Under concurrent status polling, a read can legitimately observe the committed R5
                # receipt before the callback updates the request stream. Deterministic timing is
                # pinned separately in test_r1a_receipt_reconciler_barrier_timing; here verify that
                # any reconciler event is strictly a factual receipt recovery for this request.
                for ev in reconciler_evs:
                    assert ev.get("action") == "reconcile_receipt", ev
                    assert ev.get("receipt_id") == receipt and ev.get("request_id") == req_id
            # Same request replay: 200, same receipt, no second dispatch / no R5 call.
            again = client.post(f"/api/v1/live/client/trigger/{req_id}", headers={"X-Argo-Live-Client": ckey})
            assert again.status_code == 200
            assert again.json()["deduplicated"] is True and again.json()["trigger_receipt_id"] == receipt
            assert again.json()["state"] == "triggered"
            for _ in range(3):
                owner2, cli2, _, _ = _views(client, ckey, otok, req_id, rid)
                assert owner2["state"] == cli2["state"] == "triggered"
            assert calls["dispatch"] == 1 and calls["r5"] == 1
            # New intent and follow are read-only; they never dispatch again and cannot steal this receipt.
            ren = _intent(client, ckey, win, alias="audit")
            assert ren["state"] == "reused_receipt" and ren["started"] is False and ren["trigger_receipt_id"] == receipt
            assert ren["receipt_status"] == "reused"
            follow = _intent(client, ckey, win, action="follow", alias="audit")
            assert follow["state"] in ("observing", "history") and follow["started"] is False
            assert calls["dispatch"] == 1 and calls["r5"] == 1
            # Old pairing replaced => old authorization/inert; no new research action.
            assert client.post("/api/v1/live/pairings", headers=_headers(otok), json={"pilot_run_id": rid, "alias": "audit", "allow_execute": True}).status_code == 200
            old_body = _ready(client, otok, detail)
            assert old_body.status_code == 409 and calls["dispatch"] == 1
            watch = _intent(client, ckey, win, action="watch", alias="audit")
            assert client.post(f"/api/v1/live/client/trigger/{watch['request_id']}", headers={"X-Argo-Live-Client": ckey}).status_code == 403


def test_r1a_explicit_rejection_is_distinct_from_receipt_unknown(tmp_path, monkeypatch):
    with _prepared(monkeypatch, tmp_path / "reject") as (ledger, b, client, otok, oid, pid, ckey, rid):
        win = "r1a-" + uuid.uuid4().hex
        standin, calls = _make_standin(client, reject=True)
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, win)
            assert _ready(client, otok, detail).status_code == 200
            st = _wait_worker_done(client, ckey, req_id)
            owner, cli, status_view, snap = _views(client, ckey, otok, req_id, rid)
            _assert_views_agree(owner, cli, state="failed", started=False, receipt=None, is_terminal=True)
            assert owner["receipt_status"] == cli["receipt_status"] == "rejected"
            assert "提交执行前未获放行" in cli["message"] and owner["message"] == cli["message"]
            assert calls["dispatch"] == 1 and calls["r5"] == 0
            assert snap["run"]["phase"] == "awaiting_delegate" and not snap["run"]["delegate_trigger"]
            # Replay is refused: a known rejection is not a receipt.
            again = client.post(f"/api/v1/live/client/trigger/{req_id}", headers={"X-Argo-Live-Client": ckey})
            assert again.status_code == 409 and again.json()["error_code"] == "LIVE_REQUEST_NOT_EXECUTABLE"
            assert calls["dispatch"] == 1

    with _prepared(monkeypatch, tmp_path / "unknown") as (ledger, b, client, otok, oid, pid, ckey, rid):
        win = "r1a-" + uuid.uuid4().hex
        standin, calls = _make_standin(client, unknown_without_r5=True)
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, win)
            assert _ready(client, otok, detail).status_code == 200
            st = _wait_worker_done(client, ckey, req_id)
            assert st["state"] == "receipt_unknown", st
            owner, cli, status_view, snap = _views(client, ckey, otok, req_id, rid)
            _assert_views_agree(owner, cli, state="receipt_unknown", started=False, receipt=None, is_terminal=False)
            assert owner["receipt_status"] == cli["receipt_status"] == "unknown"
            assert owner["needs_reconcile"] is True and cli["needs_reconcile"] is True
            assert "核对原任务" in cli["message"] and owner["message"] == cli["message"]
            # Replaying an unknown request must NOT dispatch again; it returns 409 LIVE_RECEIPT_UNKNOWN.
            again = client.post(f"/api/v1/live/client/trigger/{req_id}", headers={"X-Argo-Live-Client": ckey})
            assert again.status_code == 409 and again.json()["error_code"] == "LIVE_RECEIPT_UNKNOWN"
            assert calls["dispatch"] == 1 and calls["r5"] == 0
            # The persisted receipt later appears (e.g. delayed commit): read path reconciles and updates.
            data = _r5_trigger(client, calls["tokens"][0], rid)
            calls["r5"] += 1  # count the explicit delayed R5 POST as well as the stand-in path
            owner, cli, status_view, snap = _views(client, ckey, otok, req_id, rid)
            _assert_views_agree(owner, cli, state="triggered", started=True, receipt=data["receipt_id"], is_terminal=False)
            assert owner["receipt_status"] == cli["receipt_status"] == "confirmed"
            assert owner["tracking_state"] == cli["tracking_state"] == "interrupted"
            assert calls["dispatch"] == 1 and calls["r5"] == 1
            assert len([e for e in snap["pilot_events"] if e.get("verb") == "delegate_triggered"]) == 1


def test_r1a_restart_reads_back_and_reconciles_unfinished_and_tracking_interruption(tmp_path, monkeypatch):
    with _prepared(monkeypatch, tmp_path) as (ledger, broker, client, otok, oid, pid, ckey, rid):
        win = "r1a-" + uuid.uuid4().hex
        standin, calls = _make_standin(client, tracking="interrupted")
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, win)
            assert _ready(client, otok, detail).status_code == 200
            st = _wait_worker_done(client, ckey, req_id)
            assert st["state"] == "triggered" and st["tracking_state"] == "interrupted"
            receipt = calls["receipts"][0]
    # The previous app context (and its Windows worker.lock) is now closed; reopen the same ledger.
    with TestClient(create_app(ledger.root)) as client2:
        owner = client2.get(f"/api/v1/live/intents/{req_id}", headers=_headers(otok)).json()
        cli = client2.get(f"/api/v1/live/client/status/{req_id}", headers={"X-Argo-Live-Client": ckey}).json()
        _assert_views_agree(owner, cli, state="triggered", started=True, receipt=receipt, is_terminal=False)
        assert cli["tracking_state"] == "interrupted" and "状态跟踪已中断" in cli["message"]
        again = client2.post(f"/api/v1/live/client/trigger/{req_id}", headers={"X-Argo-Live-Client": ckey})
        assert again.status_code == 200
        assert again.json()["trigger_receipt_id"] == receipt and again.json()["state"] == "triggered"
        assert again.json()["deduplicated"] is True
        assert client2.get(f"/api/v1/live/intents/{req_id}", headers=_headers(otok)).json()["receipt_status"] == "confirmed"
    # Simulate a crash/restart where the request stayed "triggering" but R5 had committed.
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, oid))
        rec = s.latest("live_request_v1", req_id)
        s.append("live_request_v1", dict(rec["body"], state="triggering", tracking_state="active"), stream=req_id, previous=rec["id"])
    with TestClient(create_app(ledger.root)) as client3:
        cli = client3.get(f"/api/v1/live/client/status/{req_id}", headers={"X-Argo-Live-Client": ckey}).json()
        assert cli["state"] == "triggered" and cli["started"] is True and cli["trigger_receipt_id"] == receipt
        assert cli["tracking_state"] == "interrupted"
        assert cli["is_terminal"] is False


def test_r1a_other_delegate_or_request_cannot_claim_receipt(tmp_path, monkeypatch):
    with _prepared(monkeypatch, tmp_path / "foreign") as (ledger, b, client, otok, oid, pid, ckey, rid):
        win = "r1a-" + uuid.uuid4().hex
        first = _intent(client, ckey, win)
        detail = _authorize(client, otok, first["request_id"], rid)
        # Mark the pairing as owned by this request (as _try_start_trigger would persist).
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, oid))
            pr = s.latest("live_pairing_v1", detail["pairing_id"])
            s.append("live_pairing_v1", dict(pr["body"], trigger_request_id=first["request_id"]), stream=detail["pairing_id"], previous=pr["id"])
            # Plant a receipt committed by a different delegate/idempotency key on the same run.
            run = s.latest(r5c.PILOT_RUN_KIND, rid)
            rb = dict(run["body"], delegate_trigger={"delegate_id": "someone-else-delegate", "idempotency_key": "someone-else-key", "receipt_id": "foreign-receipt-0001", "at": "2026-12-22T01:00:00+00:00"}, phase="active")
            s.append(r5c.PILOT_RUN_KIND, rb, stream=rid, previous=run["id"])
        calls = {"n": 0}
        async def standin(*a, **k):
            calls["n"] += 1
            raise AssertionError("must not dispatch when a foreign delegate already triggered the run")
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            # The run is no longer awaiting_delegate; handshake gate refuses to trigger.
            ready = _ready(client, otok, detail)
            assert ready.status_code == 409
            assert calls["n"] == 0
        # A fresh read of the original request never attributes the foreign receipt to this request.
        owner = client.get(f"/api/v1/live/intents/{first['request_id']}", headers=_headers(otok)).json()
        cli = client.get(f"/api/v1/live/client/status/{first['request_id']}", headers={"X-Argo-Live-Client": ckey}).json()
        assert owner["state"] == "awaiting_window" and cli["state"] == "awaiting_window"
        assert owner.get("started") is False and owner.get("trigger_receipt_id") is None
        assert cli.get("started") is False and cli.get("trigger_receipt_id") is None
        # And the evidence verifier explicitly classifies it as another delegate's receipt.
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, oid))
            ev = lr._receipt_evidence(s, s.latest("live_request_v1", first["request_id"])["body"], s.latest(r5c.PILOT_RUN_KIND, rid)["body"])
            assert ev["kind"] == "other_delegate"


def test_r1a_tracking_terminal_updates_request_state_from_real_phase(tmp_path, monkeypatch):
    """When the R5 run actually reaches a terminal phase, the request follows the true outcome."""
    with _prepared(monkeypatch, tmp_path) as (ledger, b, client, otok, oid, pid, ckey, rid):
        win = "r1a-" + uuid.uuid4().hex
        standin_calls = {"n": 0}

        async def standin(port, run, token, on_step, stop):
            standin_calls["n"] += 1
            data = _r5_trigger(client, token, run)
            on_step("r5_request_execute", "done", "已取得唯一执行回执", "r5_request_execute", data["receipt_id"])
            time.sleep(0.15)
            # The engine's owner-side coordinator would normally advance the run; emulate only that persisted
            # terminal phase transition on the test ledger (no estimation, no budget increase).
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, oid))
                rec = s.latest(r5c.PILOT_RUN_KIND, run)
                rb = dict(rec["body"], phase="complete", three_way={"three_way_match": True, "core": {"b": 1.0, "lower": 0.9, "upper": 1.1, "se": 0.05}, "sample": {"N": 100, "G": 10, "df": 9}})
                s.append(r5c.PILOT_RUN_KIND, rb, stream=run, previous=rec["id"])
            return {"triggered": True, "tracking": "terminal", "last_phase": "complete", "receipt_id": data["receipt_id"]}

        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, win)
            assert _ready(client, otok, detail).status_code == 200
            deadline = time.monotonic() + 5
            st = None
            while time.monotonic() < deadline:
                st = client.get(f"/api/v1/live/client/status/{req_id}", headers={"X-Argo-Live-Client": ckey}).json()
                if st["state"] == "completed":
                    break
                time.sleep(0.03)
            assert st["state"] == "completed", st
            owner = client.get(f"/api/v1/live/intents/{req_id}", headers=_headers(otok)).json()
            _assert_views_agree(owner, st, state="completed", started=True, receipt=st["trigger_receipt_id"], is_terminal=True)
            assert st["tracking_state"] == "terminal" and owner["tracking_state"] == "terminal"
            assert st["phase"] == "complete"
            assert standin_calls["n"] == 1


@pytest.mark.parametrize("poll_before_ack", [False, True])
def test_r1a_receipt_reconciler_barrier_timing(tmp_path, monkeypatch, poll_before_ack):
    """Deterministically reproduce both interleavings between R5 commit and callback ack."""
    with _prepared(monkeypatch, tmp_path) as (ledger, b, client, otok, oid, pid, ckey, rid):
        win = "r1a-bar-" + uuid.uuid4().hex
        committed = threading.Event()
        release = threading.Event()
        calls = []

        async def standin(port, run, token, on_step, stop):
            data = _r5_trigger(client, token, run)
            calls.append(data["receipt_id"])
            committed.set()
            if not release.wait(6):
                raise AssertionError("barrier timeout waiting to release callback ack")
            on_step("r5_request_execute", "done", "已取得唯一执行回执", "r5_request_execute", calls[0])
            return {"triggered": True, "tracking": "interrupted", "last_phase": "active", "receipt_id": calls[0]}

        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, win)
            ready = _ready(client, otok, detail)
            assert ready.status_code == 200 and committed.wait(6)
            try:
                if poll_before_ack:
                    resp = client.get(f"/api/v1/live/client/status/{req_id}", headers={"X-Argo-Live-Client": ckey})
                    assert resp.status_code == 200, resp.text
            finally:
                release.set()
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline and b.is_worker_running(rid):
                time.sleep(0.02)
            assert not b.is_worker_running(rid)
            owner, cli, _, snap = _views(client, ckey, otok, req_id, rid)
            receipt = calls[0]
            _assert_views_agree(owner, cli, state="triggered", started=True, receipt=receipt, is_terminal=False)
            assert owner["receipt_status"] == cli["receipt_status"] == "confirmed"
            assert owner["tracking_state"] == cli["tracking_state"] == "interrupted"
            assert len(calls) == 1
            assert sum(1 for e in snap["pilot_events"] if e.get("verb") == "delegate_triggered") == 1
            assert snap["run"]["budget_used"] == {"stata_main": 0, "python_check": 0, "stata_ref": 0}
            reconciler_evs = [e for e in snap["live_events"] if e.get("actor") == "receipt_reconciler"]
            if poll_before_ack:
                assert [e.get("action") for e in reconciler_evs] == ["reconcile_receipt"]
                assert reconciler_evs[0].get("receipt_id") == receipt
                assert reconciler_evs[0].get("request_id") == req_id
                assert "对账：" in (reconciler_evs[0].get("note") or "")
            else:
                assert reconciler_evs == []
                assert any(e.get("actor") == "local_client" and e.get("action") == "run-approved" and e.get("status") == "done" for e in snap["live_events"])
            # Same-request replay never dispatches again.
            again = client.post(f"/api/v1/live/client/trigger/{req_id}", headers={"X-Argo-Live-Client": ckey})
            assert again.status_code == 200 and again.json()["deduplicated"] is True and again.json()["trigger_receipt_id"] == receipt
            assert len(calls) == 1
