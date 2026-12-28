"""Live 01-R1 focused regressions: request-bound handshake, first approval, and truthful lineage."""
from contextlib import contextmanager
import copy
import json
import os
import sys
import threading
import time
import uuid

import pytest

from argoism import live_contracts as lc
from argoism import live_cli
from argoism import live_routes as lr
from argoism import r5_contracts as r5c
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from tests.test_live_01 import _env, _hdr, _seed_awaiting_run


WIN = "win-r1-test-00000001"


def _intent(client, ckey, action, alias="", *, window=WIN):
    r = client.post(
        "/api/v1/live/client/intent",
        headers={"X-Argo-Live-Client": ckey},
        json={"action": action, "alias": alias, "window_session_id": window},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _detail(client, otok, request_id):
    r = client.get(f"/api/v1/live/intents/{request_id}", headers=_hdr(otok))
    assert r.status_code == 200, r.text
    return r.json()


def _ready_body(detail, *, window=WIN, **over):
    return {
        "request_id": detail["request_id"],
        "handshake_nonce": detail["handshake_nonce"],
        "window_session_id": window,
        "pilot_run_id": detail["pilot_run_id"],
        "plan_id": detail["plan_id"],
        "pairing_id": detail["pairing_id"],
        "frozen_spec_digest": detail["frozen_spec_digest"],
        "view_state": "visible_focused",
        **over,
    }


def _ready(client, otok, detail, **over):
    return client.post("/api/v1/live/ui-ready", headers=_hdr(otok), json=_ready_body(detail, **over))


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(0.02)
    raise AssertionError("condition was not reached before timeout")


@contextmanager
def _fake_chain(monkeypatch, *, outcome="complete", ledger=None):
    """Replace only the MCP stdio transport.

    For the "complete" outcome the fake records the same persisted R5 delegate receipt
    that a real r5_request_execute would commit (same delegate, idempotency key and
    receipt), because Live now attributes receipts only from the durable R5 run record.
    """
    state = {"calls": [], "done": threading.Event()}

    async def fake(port, pilot_run_id, token, on_step, stop_check):
        state["calls"].append({"port": port, "run": pilot_run_id})
        if outcome == "discover_failed":
            on_step("r5_discover", "failed", "受托范围发现失败", "r5_discover", None)
            return {"triggered": False, "reason": "discover_failed"}
        if ledger is not None:
            receipt = "receipt-r1-0001"
            with ledger.connection(write=True) as sql:
                owner_row = sql.execute("SELECT id FROM principals WHERE kind='owner' LIMIT 1").fetchone()
                s = Records(sql, actor_for(sql, owner_row[0]))
                rec = s.latest(r5c.PILOT_RUN_KIND, pilot_run_id)
                rb = dict(rec["body"])
                pr = lc.find_pairing_for_run(s, pilot_run_id) or {}
                rb["delegate_trigger"] = {
                    "delegate_id": pr.get("delegate_id"), "idempotency_key": f"live-exec-{pilot_run_id}",
                    "receipt_id": receipt, "at": lc.now(),
                }
                rb["phase"] = "complete"
                rb["updated_at"] = lc.now()
                s.append(r5c.PILOT_RUN_KIND, rb, stream=pilot_run_id, previous=rec["id"])
        on_step("r5_discover", "done", "已核对受托范围", "r5_discover", None)
        on_step("r5_get_plan", "done", "已读取冻结规格", "r5_get_plan", None)
        on_step("r5_request_execute", "done", "测试记录器：触发回执", "r5_request_execute", "receipt-r1-0001")
        state["done"].set()
        return {"triggered": True, "tracking": "terminal", "last_phase": "complete"}

    monkeypatch.setattr(lr, "_run_mcp_delegate_chain", fake)
    yield state


def _pair(client, otok, rid, alias="demo-r1", *, allow=True):
    r = client.post(
        "/api/v1/live/pairings",
        headers=_hdr(otok, str(uuid.uuid4())),
        json={"pilot_run_id": rid, "alias": alias, "allow_execute": allow, "ttl_seconds": 600},
    )
    assert r.status_code == 200, r.text
    return r.json()["pairing"]


def _request_state(client, ckey, request_id):
    r = client.get(f"/api/v1/live/client/status/{request_id}", headers={"X-Argo-Live-Client": ckey})
    assert r.status_code == 200, r.text
    return r.json()


def test_r1_handshake_bound_to_request_window_target_and_once(tmp_path, monkeypatch):
    with _env(tmp_path) as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        other = _seed_awaiting_run(ledger, owner_id, proj_id)
        _pair(client, otok, rid, "demo-r1")
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            watch = _intent(client, ckey, "watch", "demo-r1")
            assert watch.get("action") == "watch"
            assert _request_state(client, ckey, watch["request_id"])["started"] is False
            watch_detail = _detail(client, otok, watch["request_id"])
            assert watch_detail["handshake_nonce"] is None

            first = _intent(client, ckey, "run-approved", "demo-r1")
            assert first["state"] == "awaiting_window", first
            req = first["request_id"]
            ov = client.get("/api/v1/live/overview", headers=_hdr(otok)).json()
            assert ov["latest_focus"]["request_id"] == req and ov["latest_focus"]["needs_monitor"] is True
            detail = _detail(client, otok, req)
            assert detail["handshake_nonce"] and detail["window_session_id"] == WIN
            assert detail["pilot_run_id"] == rid and detail["pairing_id"] and detail["frozen_spec_digest"]

            pre = client.post(f"/api/v1/live/client/trigger/{req}", headers={"X-Argo-Live-Client": ckey})
            assert pre.status_code == 409 and pre.json()["error_code"] == "LIVE_UI_NOT_READY"
            assert fake["calls"] == []

            # A watch request/old alias/run readiness is not a handshake for this run-approved request.
            assert _ready(client, otok, {**detail, "request_id": watch["request_id"]}).status_code == 409
            assert _ready(client, otok, detail, handshake_nonce="not-the-request-nonce").status_code == 409
            assert _ready(client, otok, detail, window_session_id="win-another-window").status_code == 409
            assert _ready(client, otok, detail, pilot_run_id=other).status_code == 409
            assert _ready(client, otok, detail, frozen_spec_digest="0" * 64).status_code == 409
            assert _ready(client, otok, detail, view_state="visible_unfocused").status_code == 409
            assert fake["calls"] == []

            good = _ready(client, otok, detail)
            assert good.status_code == 200, good.text
            _wait_for(lambda: fake["done"].is_set() and _request_state(client, ckey, req)["state"] == "completed")
            assert len(fake["calls"]) == 1
            done = _request_state(client, ckey, req)
            assert done["trigger_receipt_id"] == "receipt-r1-0001" and done["started"] is True

            # Repeated trigger returns the original receipt and never invokes a second worker.
            again = client.post(f"/api/v1/live/client/trigger/{req}", headers={"X-Argo-Live-Client": ckey})
            assert again.status_code == 200, again.text
            assert again.json()["trigger_receipt_id"] == "receipt-r1-0001"
            assert client.post(f"/api/v1/live/client/trigger/{req}", headers={"X-Argo-Live-Client": ckey}).json().get("deduplicated") is True
            time.sleep(0.08)
            assert len(fake["calls"]) == 1

            snap = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid}", headers=_hdr(otok)).json()
            node = {n["key"]: n for n in snap["tree"]}
            assert "Antigravity 发起请求" not in node["antigravity_request"]["label"]
            assert node["antigravity_request"]["state"] == "done"
            assert node["mcp_delegate"]["state"] == "done"
            client_evs = [e for e in snap["live_events"] if e.get("actor") == "local_client"]
            assert client_evs and client_evs[-1]["status"] == "done"
            # Terminal tracking is recorded either by the background watcher or by the
            # unified reconciler when it observes the already-persisted terminal phase.
            assert any(e.get("actor") in ("mcp_status_watch", "receipt_reconciler") and e.get("status") == "done" for e in snap["live_events"])
            ov = client.get("/api/v1/live/overview", headers=_hdr(otok)).json()
            assert ov["latest_focus"]["needs_monitor"] is False


def test_r1_old_watch_ready_and_repair_cannot_authorize_new_request(tmp_path, monkeypatch):
    with _env(tmp_path) as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        # Unpaired first-use request must not be silently transferred to a later direct pairing.
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            pending = _intent(client, ckey, "run-approved", "prechosen")
            assert pending["state"] == "awaiting_owner_confirm", pending
            req0 = pending["request_id"]
            _pair(client, otok, rid, "prechosen")
            st = _request_state(client, ckey, req0)
            assert st["state"] == "superseded" and st["is_terminal"] is True
            d0 = _detail(client, otok, req0)
            assert d0["handshake_nonce"] is None
            assert client.post(f"/api/v1/live/client/trigger/{req0}", headers={"X-Argo-Live-Client": ckey}).status_code == 409
            assert fake["calls"] == []

            # A request bound to the old pairing is invalidated when the pairing is replaced.
            rq = _intent(client, ckey, "run-approved", "prechosen")
            assert rq["state"] == "awaiting_window"
            req = rq["request_id"]
            d = _detail(client, otok, req)
            _pair(client, otok, rid, "newpair")
            st = _request_state(client, ckey, req)
            assert st["state"] == "invalidated" and st["is_terminal"] is True
            stale = _ready(client, otok, d)
            assert stale.status_code == 409, stale.text
            assert client.post(f"/api/v1/live/client/trigger/{req}", headers={"X-Argo-Live-Client": ckey}).status_code == 409
            assert fake["calls"] == []


def test_r1_first_approval_resumes_original_request_after_owner_confirm(tmp_path, monkeypatch):
    with _env(tmp_path) as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            first = _intent(client, ckey, "run-approved", "demo-pilot")
            assert first["state"] == "awaiting_owner_confirm" and first.get("accepted") is True, first
            req = first["request_id"]
            before = _detail(client, otok, req)
            assert before["candidate_run_ids"] == [rid] and before["handshake_nonce"] is None
            assert client.post(f"/api/v1/live/client/trigger/{req}", headers={"X-Argo-Live-Client": ckey}).status_code in (403, 409)

            bad = client.post(
                f"/api/v1/live/intents/{req}/authorize", headers=_hdr(otok),
                json={"pilot_run_id": str(uuid.uuid4()), "alias": "demo-pilot"},
            )
            assert bad.status_code in (403, 409, 422)

            ok = client.post(
                f"/api/v1/live/intents/{req}/authorize", headers=_hdr(otok),
                json={"pilot_run_id": rid, "alias": "demo-pilot"},
            )
            assert ok.status_code == 200, ok.text
            assert ok.json()["state"] == "awaiting_window"
            detail = _detail(client, otok, req)
            assert detail["handshake_nonce"] and detail["pairing_id"] and detail["allow_execute"] is True
            assert _ready(client, otok, detail).status_code == 200
            _wait_for(lambda: fake["done"].is_set() and _request_state(client, ckey, req)["state"] == "completed")
            assert len(fake["calls"]) == 1


def test_r1_unpaired_ambiguous_wrong_alias_expired_and_cancelled(tmp_path, monkeypatch):
    with _env(tmp_path / "ambiguous") as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid1 = _seed_awaiting_run(ledger, owner_id, proj_id)
        rid2 = _seed_awaiting_run(ledger, owner_id, proj_id)
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            amb = _intent(client, ckey, "run-approved", "demo-pilot")
            assert amb["state"] == "ambiguous" and amb.get("accepted") is True, amb
            assert len(amb.get("candidate_run_ids", [])) == 2
            d_amb = _detail(client, otok, amb["request_id"])
            assert d_amb["needs_selection"] is True and d_amb["handshake_nonce"] is None
            assert len(d_amb["candidates"]) == 2
            assert fake["calls"] == []
            # The original ambiguous request is resolved only by an explicit Owner selection.
            chosen = client.post(
                f"/api/v1/live/intents/{amb['request_id']}/authorize", headers=_hdr(otok),
                json={"pilot_run_id": rid1, "alias": "demo-pilot"},
            )
            assert chosen.status_code == 200, chosen.text
            d1 = _detail(client, otok, amb["request_id"])
            assert d1["pilot_run_id"] == rid1 and d1["handshake_nonce"]
            assert _ready(client, otok, d1).status_code == 200
            _wait_for(lambda: fake["done"].is_set() and _request_state(client, ckey, amb["request_id"])["state"] == "completed")
            assert len(fake["calls"]) == 1 and fake["calls"][0]["run"] == rid1
            snap2 = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid2}", headers=_hdr(otok)).json()
            assert snap2["run"]["phase"] == "awaiting_delegate" and snap2["run"]["delegate_trigger"] is None

    with _env(tmp_path / "cancel") as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid1 = _seed_awaiting_run(ledger, owner_id, proj_id)
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            pick = _intent(client, ckey, "run-approved", "demo-pilot")
            cancel = client.post(
                f"/api/v1/live/intents/{pick['request_id']}/cancel", headers=_hdr(otok), json={}
            )
            assert cancel.status_code == 200 and cancel.json()["state"] == "cancelled"
            after_cancel = client.post(
                f"/api/v1/live/intents/{pick['request_id']}/authorize", headers=_hdr(otok),
                json={"pilot_run_id": rid1, "alias": "demo-pilot"},
            )
            assert after_cancel.status_code == 409
            assert fake["calls"] == []

            # Wrong alias never maps to an actively paired task.
            _pair(client, otok, rid1, "alpha")
            wrong = _intent(client, ckey, "run-approved", "beta")
            assert wrong["state"] in ("no_task", "alias_not_found") and wrong.get("accepted") is False

    with _env(tmp_path / "expired") as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        rq = _intent(client, ckey, "run-approved", "demo-expired")
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            rec = s.latest(lc.LIVE_REQUEST_KIND, rq["request_id"])
            s.append(lc.LIVE_REQUEST_KIND, dict(rec["body"], expires_at="2000-01-01T00:00:00+00:00"),
                     stream=rq["request_id"], previous=rec["id"])
        expired = _request_state(client, ckey, rq["request_id"])
        assert expired["state"] == "expired" and expired["is_terminal"] is True
        denied = client.post(
            f"/api/v1/live/intents/{rq['request_id']}/authorize", headers=_hdr(otok),
            json={"pilot_run_id": rid, "alias": "demo-expired"},
        )
        assert denied.status_code == 409


def test_r1_worker_failure_is_terminal_and_is_not_retried(tmp_path, monkeypatch):
    with _env(tmp_path) as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        _pair(client, otok, rid, "demo-r1")
        with _fake_chain(monkeypatch, outcome="discover_failed") as fake:
            rq = _intent(client, ckey, "run-approved", "demo-r1")
            req = rq["request_id"]
            assert _ready(client, otok, _detail(client, otok, req)).status_code == 200
            _wait_for(lambda: _request_state(client, ckey, req)["state"] == "failed")
            st = _request_state(client, ckey, req)
            assert st["started"] is False and st["trigger_receipt_id"] is None
            again = client.post(f"/api/v1/live/client/trigger/{req}", headers={"X-Argo-Live-Client": ckey})
            assert again.status_code in (200, 409)
            time.sleep(0.06)
            assert len(fake["calls"]) == 1
            snap = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid}", headers=_hdr(otok)).json()
            client_evs = [e for e in snap["live_events"] if e.get("actor") == "local_client"]
            assert client_evs and client_evs[-1]["status"] == "failed"


def test_r1_tree_gates_branches_and_background_tracking(tmp_path):
    with _env(tmp_path) as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            rec = s.latest(r5c.PILOT_RUN_KIND, rid)
            rb = dict(rec["body"])
            rb["phase"] = "active"
            rb["delegate_trigger"] = {"at": "2026-12-21T08:01:00+00:00", "receipt_id": "r-1", "delegate_id": "d", "idempotency_key": "k"}
            rb["nodes"]["preflight_recheck"].update(state="done", start="2026-12-21T08:01:00+00:00", end="2026-12-21T08:01:00+00:00")
            rb["nodes"]["r3_execute"].update(state="running", start="2026-12-21T08:01:01+00:00")
            s.append(r5c.PILOT_RUN_KIND, rb, stream=rid, previous=rec["id"])
            lc.append_live_event(s, rid, actor="local_client", action="run-approved", status="done", note="request received", request_id="req-test")
            lc.append_live_event(s, rid, actor="mcp_delegate", action="r5_discover", status="done", tool="r5_discover")
            lc.append_live_event(s, rid, actor="mcp_delegate", action="r5_request_execute", status="done", tool="r5_request_execute", receipt_id="r-1")
            lc.append_live_event(s, rid, actor="mcp_status_watch", action="status_poll", status="running", note="background")
        snap = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid}", headers=_hdr(otok)).json()
        tree = {n["key"]: n for n in snap["tree"]}
        assert tree["antigravity_request"]["label"] == "本机客户端请求"
        assert tree["antigravity_request"]["actor"] == "本机客户端"
        assert tree["mcp_delegate"]["state"] == "done"  # background status watcher does not reopen trigger node
        assert tree["argoism_scheduler"]["state"] == "running"
        for key in ("stata_main", "python_check"):
            assert tree[key]["has_real_record"] is False
            assert tree[key]["awaiting_record"] is True and tree[key]["state"] == "waiting"
            assert tree[key]["output_status"] == "等待分支记录"
        assert "accepted=false" not in str(tree["archive"]).lower()
        assert all("done" != str(n.get("output_status")) for n in tree.values())
        assert "accepted=false" not in str(snap).lower()

        # Independent R2 records produce real branch nodes with their own states.
        r2 = {"Stata": {"state": "running", "start": "2026-12-21T08:01:02+00:00"}, "Python": {"state": "done", "start": "2026-12-21T08:01:02+00:00", "end": "2026-12-21T08:01:04+00:00"}}
        tree2 = {n["key"]: n for n in lc.build_execution_tree(rb, {"asset": {}}, [], r2, results_readable=False, pairing_info=None)}
        assert tree2["stata_main"]["has_real_record"] is True and tree2["stata_main"]["state"] == "running"
        assert tree2["python_check"]["has_real_record"] is True and tree2["python_check"]["state"] == "done"
        # A pre-created R2 node that has never started is not independent branch evidence.
        waiting_only = {"Stata": {"state": "waiting"}, "Python": {"state": "waiting"}}
        tree3 = {n["key"]: n for n in lc.build_execution_tree(rb, {"asset": {}}, [], waiting_only, results_readable=False, pairing_info=None)}
        for key in ("stata_main", "python_check"):
            assert tree3[key]["has_real_record"] is False and tree3[key]["awaiting_record"] is True
            assert tree3[key]["state"] == "waiting" and tree3[key]["output_status"] == "等待分支记录"


def test_r1_pairing_expiry_invalidates_untriggered_intent(tmp_path, monkeypatch):
    with _env(tmp_path) as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            pr = _pair(client, otok, rid, "expiring-r1")
            rq = _intent(client, ckey, "run-approved", "expiring-r1")
            req = rq["request_id"]
            detail = _detail(client, otok, req)
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, owner_id))
                rec = s.latest(lc.LIVE_PAIRING_KIND, pr["id"])
                s.append(lc.LIVE_PAIRING_KIND, dict(rec["body"], expires_at="2000-01-01T00:00:00+00:00"),
                         stream=pr["id"], previous=rec["id"])
            st = _request_state(client, ckey, req)
            assert st["state"] == "invalidated" and st["terminal_reason"] == "pairing_expired"
            assert st["is_terminal"] is True and st["started"] is False
            assert _detail(client, otok, req)["handshake_nonce"] is None
            assert _ready(client, otok, detail).status_code == 409
            assert client.post(f"/api/v1/live/client/trigger/{req}", headers={"X-Argo-Live-Client": ckey}).status_code == 409
            assert fake["calls"] == []


def test_r1_handshake_expiry_and_blur_revocation_require_fresh_confirmation(tmp_path, monkeypatch):
    # Handshake TTL expiry: a once-accepted grant cannot be used after its short validity window.
    with _env(tmp_path / "expiry") as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        _pair(client, otok, rid, "ttl-r1")
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            original_start = lr._try_start_trigger
            monkeypatch.setattr(lr, "_try_start_trigger", lambda *a, **k: {
                "ok": True, "state": "awaiting_window", "status": "handshake_recorded", "started": False,
            })
            rq = _intent(client, ckey, "run-approved", "ttl-r1")
            req = rq["request_id"]
            detail = _detail(client, otok, req)
            assert _ready(client, otok, detail).status_code == 200
            assert broker.handshake_for(req) is not None
            with broker._lock:
                broker._handshakes[req]["expires_at"] = "2000-01-01T00:00:00+00:00"
            monkeypatch.setattr(lr, "_try_start_trigger", original_start)
            blocked = client.post(f"/api/v1/live/client/trigger/{req}", headers={"X-Argo-Live-Client": ckey})
            assert blocked.status_code == 409 and fake["calls"] == []
            # Only a fresh, still-visible handshake may re-arm the same original request.
            assert _ready(client, otok, detail).status_code == 200
            _wait_for(lambda: fake["done"].is_set() and _request_state(client, ckey, req)["state"] == "completed")
            time.sleep(0.06)
            assert len(fake["calls"]) == 1

    # Window blur/hide revokes readiness and rotates the request nonce.
    with _env(tmp_path / "blur") as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        _pair(client, otok, rid, "blur-r1")
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            original_start = lr._try_start_trigger
            monkeypatch.setattr(lr, "_try_start_trigger", lambda *a, **k: {
                "ok": True, "state": "awaiting_window", "status": "handshake_recorded", "started": False,
            })
            rq = _intent(client, ckey, "run-approved", "blur-r1")
            req = rq["request_id"]
            old = _detail(client, otok, req)
            assert _ready(client, otok, old).status_code == 200
            revoke = client.post("/api/v1/live/ui-handshake/revoke", headers=_hdr(otok),
                                 json={"request_id": req, "reason": "window_blur"})
            assert revoke.status_code == 200 and revoke.json()["handshake_rotated"] is True
            assert broker.handshake_for(req) is None
            monkeypatch.setattr(lr, "_try_start_trigger", original_start)
            assert _ready(client, otok, old).status_code == 409
            assert client.post(f"/api/v1/live/client/trigger/{req}", headers={"X-Argo-Live-Client": ckey}).status_code == 409
            assert fake["calls"] == []
            fresh = _detail(client, otok, req)
            assert fresh["handshake_nonce"] != old["handshake_nonce"] and fresh["revision"] > old["revision"]
            assert _ready(client, otok, fresh).status_code == 200
            _wait_for(lambda: fake["done"].is_set() and _request_state(client, ckey, req)["state"] == "completed")
            time.sleep(0.06)
            assert len(fake["calls"]) == 1
            assert _ready(client, otok, fresh).status_code == 409
            assert len(fake["calls"]) == 1


def test_r1_follow_history_paused_reconcile_revoke_and_reused_receipt_never_execute(tmp_path, monkeypatch):
    with _env(tmp_path) as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        # Keep the seeded run paused/awaiting so the real R5 background coordinator
        # cannot race this ledger-level control test by stepping a half-seeded active run.
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            _pair(client, otok, rid, "lifecycle-r1")
            paused = client.post(f"/api/v1/r5/pilots/{rid}/control", headers=_hdr(otok, str(uuid.uuid4())), json={"action": "pause"})
            assert paused.status_code == 200 and paused.json()["paused"] is True
            f1 = _intent(client, ckey, "follow", "lifecycle-r1")
            assert f1["state"] == "observing" and f1["paused"] is True
            assert f1["started"] is False and f1["trigger_receipt_id"] is None
            assert client.post(f"/api/v1/live/client/trigger/{f1['request_id']}", headers={"X-Argo-Live-Client": ckey}).status_code == 403
            resumed = client.post(f"/api/v1/r5/pilots/{rid}/control", headers=_hdr(otok, str(uuid.uuid4())), json={"action": "resume"})
            assert resumed.status_code == 200 and resumed.json()["paused"] is False
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, owner_id))
                rec = s.latest(r5c.PILOT_RUN_KIND, rid)
                s.append(r5c.PILOT_RUN_KIND, dict(rec["body"], phase="needs_reconcile", paused=True), stream=rid, previous=rec["id"])
            rec_res = client.post(f"/api/v1/r5/pilots/{rid}/control", headers=_hdr(otok, str(uuid.uuid4())), json={"action": "reconcile"})
            assert rec_res.status_code == 200 and rec_res.json()["phase"] == "active"
            revoked = client.post(f"/api/v1/r5/pilots/{rid}/control", headers=_hdr(otok, str(uuid.uuid4())), json={"action": "revoke"})
            assert revoked.status_code == 200 and revoked.json()["phase"] == "revoked"
            snap = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid}", headers=_hdr(otok)).json()
            assert snap["run"]["results_readable"] is False and snap["result"] is None
            assert fake["calls"] == []

        # A completed run with an existing receipt is history: follow/run-approved never trigger a worker.
        rid2 = _seed_awaiting_run(ledger, owner_id, proj_id, phase="complete")
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            rec = s.latest(r5c.PILOT_RUN_KIND, rid2)
            rb = dict(rec["body"], delegate_trigger={"at": "2026-12-21T08:01:00+00:00", "receipt_id": "original-receipt-r1", "delegate_id": "d", "idempotency_key": "k"})
            s.append(r5c.PILOT_RUN_KIND, rb, stream=rid2, previous=rec["id"])
        _pair(client, otok, rid2, "done-r1")
        with _fake_chain(monkeypatch, ledger=ledger) as fake:
            hist = _intent(client, ckey, "follow", "done-r1")
            assert hist["state"] == "history" and hist["started"] is False and hist["trigger_receipt_id"] is None
            assert hist["run_receipt_id"] == "original-receipt-r1"
            reused = _intent(client, ckey, "run-approved", "done-r1")
            assert reused["state"] == "reused_receipt" and reused["deduplicated"] is True
            assert reused["started"] is False and reused["trigger_receipt_id"] == "original-receipt-r1"
            again = client.post(f"/api/v1/live/client/trigger/{reused['request_id']}", headers={"X-Argo-Live-Client": ckey})
            assert again.status_code == 200 and again.json()["deduplicated"] is True
            assert again.json()["trigger_receipt_id"] == "original-receipt-r1"
            assert fake["calls"] == []


def test_r1_launcher_whitelist_identity_window_and_stop_negative(tmp_path, monkeypatch):
    cfg = json.loads(live_cli.CONFIG_FILE.read_text(encoding="utf-8"))
    (tmp_path / "live_config.json").write_text(json.dumps(cfg), encoding="utf-8")
    selected = live_cli.select_profile("practice", root=tmp_path)
    assert selected["name"] == "practice" and selected["kind"] == "synthetic_practice" and selected["port"] == 18861
    with pytest.raises(live_cli.LauncherError) as e:
        live_cli.select_profile("unknown", root=tmp_path)
    assert e.value.code == "PROFILE_NOT_ALLOWED"
    cfg2 = copy.deepcopy(cfg)
    cfg2["profiles"]["future-real"] = dict(cfg2["profiles"]["practice"], enabled=True, kind="real_public_a0", instance_dir="instances/future", state_dir="live_state/future", port=18862)
    (tmp_path / "live_config.json").write_text(json.dumps(cfg2), encoding="utf-8")
    with pytest.raises(live_cli.LauncherError) as e:
        live_cli.select_profile("future-real", root=tmp_path)
    assert e.value.code == "REAL_PROFILE_DISABLED"
    cfg3 = copy.deepcopy(cfg)
    cfg3["profiles"]["practice"]["instance_dir"] = "../outside"
    (tmp_path / "live_config.json").write_text(json.dumps(cfg3), encoding="utf-8")
    with pytest.raises(live_cli.LauncherError) as e:
        live_cli.select_profile("practice", root=tmp_path)
    assert e.value.code == "CONFIG_INVALID"

    iid, ver, build, launch = "a" * 16, lc.LIVE_VERSION, "b" * 16, "c" * 32
    base = {"app": lc.APP_NAME, "instance_id": iid, "version": ver, "mode": "personal", "ui_ready": True,
            "frontend_build_sha256": build, "launch_id": launch}
    monkeypatch.setattr(live_cli, "_http_json", lambda *a, **k: (200, dict(base)))
    state, info = live_cli._check_existing_server(18861, iid, expected_frontend_build=build, expected_version=ver, expected_launch_id=launch)
    assert state == "match" and info["launch_id"] == launch
    for field, val, reason in (("version", "old", "version_mismatch"), ("mode", "team", "mode_mismatch"),
                               ("frontend_build_sha256", "d" * 16, "frontend_mismatch"),
                               ("launch_id", "e" * 32, "launch_owner_mismatch")):
        bad = dict(base, **{field: val})
        monkeypatch.setattr(live_cli, "_http_json", lambda *a, _b=bad, **k: (200, _b))
        st, detail = live_cli._check_existing_server(18861, iid, expected_frontend_build=build, expected_version=ver, expected_launch_id=launch)
        assert st == "stranger" and detail["reason"] == reason

    good_target = {"type": "page", "url": f"http://127.0.0.1:18861/ui/?live=1&instance={iid}&window=win-exact-0001"}
    assert live_cli._is_our_target(good_target, port=18861, expected_instance_id=iid, window_session_id="win-exact-0001") is True
    for bad_target in (
        dict(good_target, url=good_target["url"].replace("win-exact-0001", "another-window")),
        dict(good_target, url=good_target["url"].replace(":18861", ":18862")),
        dict(good_target, url=good_target["url"].replace(iid, "f" * 16)),
        dict(good_target, type="service_worker"),
        {"type": "page", "title": "Argoism 研究数据", "url": "http://127.0.0.1:18861/other"},
    ):
        assert live_cli._is_our_target(bad_target, port=18861, expected_instance_id=iid, window_session_id="win-exact-0001") is False
    # A stale DevToolsActivePort from a previous host/Chrome session must be harmless.
    def _stale_timeout(*a, **k):
        raise TimeoutError("stale devtools endpoint")
    monkeypatch.setattr(live_cli, "_http_json", _stale_timeout)
    assert live_cli._devtools_targets(59999) == []

    # Stop must never kill a process that cannot be proven to be our exact tree/listener.
    import psutil
    fake_root = tmp_path / "fake_root"
    inst = fake_root / "inst"
    state_dir = fake_root / "state"
    inst.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    fake_cfg = {"name": "fake", "kind": "synthetic_practice", "root": fake_root, "instance_dir": inst,
                "state_dir": state_dir, "port": 18999}
    ident = lc.instance_id_for(inst)
    meta = {"schema": "argo_live_server.v1", "pid": os.getpid(), "pid_create_time": psutil.Process(os.getpid()).create_time(),
            "launch_id": launch, "port": 18999, "instance_id": ident, "instance_dir": str(inst.resolve()),
            "frontend_build_sha256": build, "version": ver, "server_python": sys.executable}
    (state_dir / "server.json").write_text(json.dumps(meta), encoding="utf-8")
    (state_dir / "server.pid").write_text(str(os.getpid()), encoding="utf-8")
    info = {"app": lc.APP_NAME, "instance_id": ident, "version": ver, "mode": "personal", "ui_ready": True,
            "frontend_build_sha256": build, "launch_id": launch}
    monkeypatch.setattr(live_cli, "_check_existing_server", lambda *a, **k: ("match", info))
    refused = live_cli._stop_owned_server(fake_cfg)
    assert refused["ok"] is False and refused["status"] == "refused"
    assert refused["reason"] in ("executable_mismatch", "cmdline_mismatch", "pid_reused", "listener_not_owned_by_pid")
    assert psutil.pid_exists(os.getpid()) and (state_dir / "server.json").exists()
    # Wrong creation time (PID reuse) is refused without touching the process.
    meta_bad = dict(meta, pid_create_time=1.0)
    (state_dir / "server.json").write_text(json.dumps(meta_bad), encoding="utf-8")
    refused2 = live_cli._stop_owned_server(fake_cfg)
    assert refused2["ok"] is False and refused2["reason"] == "pid_reused"
    assert psutil.pid_exists(os.getpid())


def test_r1a_launcher_stop_allows_only_frontend_drift_on_verified_owned_process(tmp_path, monkeypatch):
    """Simulated owned process: stop tolerates only the frontend digest drift, everything else stays strict."""
    inst = (tmp_path / "instance").resolve()
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    port = 18997
    iid = lc.instance_id_for(inst)
    old_build, new_build = "a" * 16, "b" * 16
    launch = "c" * 32
    meta = {"pid": 424242, "pid_create_time": 1000.0, "launch_id": launch, "port": port,
            "instance_id": iid, "instance_dir": str(inst), "frontend_build_sha256": old_build,
            "version": lc.LIVE_VERSION, "server_python": sys.executable}
    cfg = {"name": "fake", "kind": "synthetic_practice", "root": tmp_path, "instance_dir": inst,
           "state_dir": state_dir, "port": port}
    info = {"app": lc.APP_NAME, "instance_id": iid, "version": lc.LIVE_VERSION, "mode": "personal",
            "ui_ready": True, "frontend_build_sha256": new_build, "launch_id": launch}
    tail = [sys.executable, "-B", "-m", "argoism", "serve", "--instance", str(inst), "--port", str(port)]

    class FakeProc:
        pid = 424242
        terminated = False

        def create_time(self): return 1000.0
        def exe(self): return sys.executable
        def cmdline(self): return list(tail)
        def children(self, recursive=True): return []
        def terminate(self): FakeProc.terminated = True
        def wait(self, timeout=None): return 0
        def kill(self): raise AssertionError("kill must not be reached")

    class FakePsutil:
        class TimeoutExpired(Exception):
            pass

        @staticmethod
        def Process(pid):
            assert pid == 424242
            return FakeProc()

    monkeypatch.setattr(live_cli, "psutil", FakePsutil)
    monkeypatch.setattr(live_cli, "_listening_pids", lambda p: {424242} if p == port else set())
    # Reuse identity check stays strict: a rebuilt frontend is a mismatch unless explicitly the stop exception.
    assert live_cli._verify_owned_process(meta, cfg, info) == "identity_build_mismatch"
    assert live_cli._verify_owned_process(meta, cfg, info, allow_frontend_drift=True) is None
    # Any ownership evidence other than the frontend digest is still refused, even for stop.
    assert live_cli._verify_owned_process(meta, cfg, dict(info, launch_id="d" * 32), allow_frontend_drift=True) == "launch_owner_mismatch"
    assert live_cli._verify_owned_process(meta, cfg, dict(info, version="old"), allow_frontend_drift=True) == "identity_build_mismatch"
    bad_cmd = FakeProc()
    bad_cmd.cmdline = lambda: list(tail[:-2]) + ["19999"]
    monkeypatch.setattr(live_cli, "psutil", type("P2", (FakePsutil,), {"Process": staticmethod(lambda pid: bad_cmd)}))
    assert live_cli._verify_owned_process(meta, cfg, info, allow_frontend_drift=True) == "cmdline_mismatch"
    monkeypatch.setattr(live_cli, "psutil", FakePsutil)
    monkeypatch.setattr(live_cli, "_listening_pids", lambda p: {999999})
    assert live_cli._verify_owned_process(meta, cfg, info, allow_frontend_drift=True) == "listener_not_owned_by_pid"
    monkeypatch.setattr(live_cli, "_listening_pids", lambda p: {424242})
    # End-to-end stop with drifted build: simulated own process only; no real process is touched.
    (state_dir / "server.json").write_text(json.dumps(meta), encoding="utf-8")
    (state_dir / "server.pid").write_text("424242", encoding="utf-8")
    monkeypatch.setattr(live_cli, "_read_meta", lambda state_dir: dict(meta))
    monkeypatch.setattr(live_cli, "_check_existing_server", lambda *a, **k: ("match", info))
    stopped = live_cli._stop_owned_server(cfg)
    assert stopped["ok"] is True and stopped["status"] == "stopped" and FakeProc.terminated is True
    # With a wrong launch nonce the same call is refused and the simulated process is not terminated.
    FakeProc.terminated = False
    monkeypatch.setattr(live_cli, "_check_existing_server", lambda *a, **k: ("match", dict(info, launch_id="d" * 32)))
    refused = live_cli._stop_owned_server(cfg)
    assert refused["ok"] is False and refused["status"] == "refused" and refused["reason"] == "launch_owner_mismatch"
    assert FakeProc.terminated is False
