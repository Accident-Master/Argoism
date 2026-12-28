"""Targeted Live-01 tests covering LIVE-02, LIVE-04 (dedup/cursor), and LIVE-05 security/lifecycle rules."""
from contextlib import contextmanager
import json
from pathlib import Path
import socket
import uuid

from fastapi.testclient import TestClient
import pytest

from argoism import live_cli, live_contracts as lc, r5_contracts as r5c, r5_pilot
from argoism.api import create_app
from argoism.mixed_records import Records
from argoism.study_service import actor_for


def _hdr(tok: str, key: str | None = None):
    h = {"Authorization": f"Bearer {tok}"}
    if key:
        h["Idempotency-Key"] = key
    return h


@contextmanager
def _env(tmp_path: Path):
    inst = tmp_path / "inst"
    app = create_app(inst)
    with TestClient(app) as client:
        sp = client.post("/api/v1/spaces/init", headers={"Idempotency-Key": str(uuid.uuid4())}, json={"space_name": "Live-01 Unit"})
        assert sp.status_code == 200, sp.text
        owner_id = sp.json()["owner_id"]
        owner_tok = (inst / "owner.token").read_text("utf-8").strip()
        assert client.post("/api/v1/research-v3", headers=_hdr(owner_tok, str(uuid.uuid4())), json={"action": "install"}).status_code == 200
        pr = client.post("/api/v1/r4/projects", headers=_hdr(owner_tok, str(uuid.uuid4())), json={"title": "Live Unit", "question": "Q"})
        assert pr.status_code == 200
        ckey = (inst / "secrets" / "live_client.key").read_text("utf-8").strip()
        app.state.ledger.live_fixture = (client, owner_tok)
        yield app.state.ledger, app.state.live, client, owner_tok, owner_id, pr.json()["id"], ckey


def _seed_awaiting_run(ledger, owner_id: str, project_id: str, *, phase="awaiting_delegate", metadata=False):
    run_id, plan_id = str(uuid.uuid4()), str(uuid.uuid4())
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        plan_body = {
            "schema": "r5_pilot_plan.v2",
            "id": plan_id,
            "run_id": run_id,
            "project_id": project_id,
            "child_id": r5c.CHILD_ID,
            "batch_kind": "synthetic_practice",
            "evidence_origin": "synthetic",
            "execution_trigger": "delegate_mcp",
            "asset": {"dataset_name": "SynthLive", "snapshot_id": "snap-1", "snapshot_version": 1, "view_hash": "a" * 64, "file_sha256": "b" * 64},
            "identities": {"source": {"sha256": "b" * 64}, "projection": {"sha256": "a" * 64}},
            "allowed_columns": list(r5c.ALLOWED_13),
            "disclosure": {"owner_display": True, "delegate_summary": False},
            "frozen_spec_digest": "c" * 64,
            "ref_do_sha256": __import__("hashlib").sha256(r5c.ref_do_path().read_bytes()).hexdigest(),
        }
        s.append(r5c.PILOT_PLAN_KIND, plan_body, stream=plan_id)
        rb = {
            "schema": "r5_pilot_run.v1",
            "id": run_id, "pilot_id": "p1", "project_id": project_id, "plan_id": plan_id,
            "child_id": r5c.CHILD_ID, "batch_kind": "synthetic_practice", "evidence_origin": "synthetic",
            "phase": phase, "paused": False, "terminal_reason": None, "delegate_trigger": None,
            "nodes": r5_pilot._init_nodes(),
            "budget_used": {"stata_main": 0, "python_check": 0, "stata_ref": 0},
            "expires_at": "2099-01-01T00:00:00+00:00",
            "accepted": False, "created_at": "2026-12-21T08:00:00+00:00", "updated_at": "2026-12-21T08:00:00+00:00",
        }
        s.append(r5c.PILOT_RUN_KIND, rb, stream=run_id)
    if not metadata and phase == "awaiting_delegate":
        from tests.test_live_r1_gates import _attach_real_csv_plan
        client, tok = ledger.live_fixture
        _attach_real_csv_plan(ledger, client, owner_id, tok, run_id)
    return run_id


def test_live_whitelist_alias_and_stranger_port(tmp_path: Path):
    # Invalid actions & token/URL/path aliases rejected
    for bad in ("exec", "shell", "http://x", "delete", ""):
        with pytest.raises(Exception):
            lc.validate_action(bad)
    for bad_alias in ("r5d_abc123", "http://evil", "../secret", "a b", "cmd.exe", "Bearer xxx"):
        with pytest.raises(Exception):
            lc.validate_alias(bad_alias)
    assert lc.validate_alias("demo-pilot_01") == "demo-pilot_01"

    # Stranger listener on loopback port MUST be classified 'stranger' (refused!)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        st, info = live_cli._check_existing_server(port, "0" * 16)
        assert st == "stranger", info
    finally:
        srv.close()


def test_live_security_gates_pairing_ui_ready_and_zero_token_leak(tmp_path: Path):
    with _env(tmp_path) as (ledger, broker, client, otok, owner_id, proj_id, ckey):
        rid = _seed_awaiting_run(ledger, owner_id, proj_id)

        # 1) Missing client key -> 401; Browser Origin header -> 403 even with valid key!
        assert client.post("/api/v1/live/client/intent", json={"action": "watch"}).status_code == 401
        assert client.post(
            "/api/v1/live/client/intent",
            headers={"X-Argo-Live-Client": ckey, "Origin": "http://evil.example"},
            json={"action": "watch"},
        ).status_code == 403

        # 2) Public identity never exposes tokens
        ident = client.get("/api/v1/live/identity").json()
        assert ident["instance_id"] == broker.instance_id and ident["version"] == "live-01-r1"
        assert ckey not in json.dumps(ident) and otok not in json.dumps(ident)

        # 3) Owner pairs run with allow_execute=True -> raw r5d_ MUST stay strictly in server memory!
        pair_res = client.post("/api/v1/live/pairings", headers=_hdr(otok, str(uuid.uuid4())), json={
            "pilot_run_id": rid,
            "alias": "demo-pilot",
            "allow_execute": True,
            "ttl_seconds": 600,
        })
        assert pair_res.status_code == 200, pair_res.text
        pr = pair_res.json()["pairing"]
        assert pr["state"] == "active" and pr["allow_execute"] is True and pr["allow_summary_disclosure"] is False
        assert "r5d_" not in pair_res.text
        assert broker.has_token(pr["id"])

        # 4) watch intent NEVER triggers execution
        w_res = client.post(
            "/api/v1/live/client/intent",
            headers={"X-Argo-Live-Client": ckey},
            json={"action": "watch", "alias": "demo-pilot"},
        )
        assert w_res.status_code == 200
        w_req = w_res.json()["request_id"]
        assert "r5d_" not in w_res.text and otok not in w_res.text
        # Trying to trigger a watch request -> 403!
        assert client.post(f"/api/v1/live/client/trigger/{w_req}", headers={"X-Argo-Live-Client": ckey}).status_code == 403

        # 5) run-approved before its own request/window handshake -> 409 LIVE_UI_NOT_READY
        window_id = "win-live-original-0001"
        ra_res = client.post(
            "/api/v1/live/client/intent",
            headers={"X-Argo-Live-Client": ckey},
            json={"action": "run-approved", "alias": "demo-pilot", "window_session_id": window_id},
        )
        assert ra_res.status_code == 200 and ra_res.json()["state"] == "awaiting_window"
        ra_req = ra_res.json()["request_id"]
        pre_tr = client.post(f"/api/v1/live/client/trigger/{ra_req}", headers={"X-Argo-Live-Client": ckey})
        assert pre_tr.status_code == 409 and pre_tr.json()["error_code"] == "LIVE_UI_NOT_READY"
        detail = client.get(f"/api/v1/live/intents/{ra_req}", headers=_hdr(otok)).json()
        assert detail["handshake_nonce"] and detail["window_session_id"] == window_id
        # A readiness POST needs the request nonce, actual window id, task, plan, pairing and focus state.
        missing_nonce = client.post("/api/v1/live/ui-ready", headers=_hdr(otok), json={
            "request_id": ra_req, "pilot_run_id": rid, "alias": "demo-pilot", "window_session_id": window_id,
        })
        assert missing_nonce.status_code == 409

        # 6) Ambiguous run selection when 2 runs exist without alias -> never defaults to latest!
        rid2 = _seed_awaiting_run(ledger, owner_id, proj_id)
        amb = client.post("/api/v1/live/client/intent", headers={"X-Argo-Live-Client": ckey}, json={"action": "watch"})
        assert amb.status_code == 200 and amb.json()["status"] == "ambiguous" and amb.json()["needs_selection"] is True
        # Wrong alias -> not_found
        miss = client.post("/api/v1/live/client/intent", headers={"X-Argo-Live-Client": ckey}, json={"action": "watch", "alias": "wrong-one"})
        assert miss.status_code == 200 and miss.json()["status"] == "no_task"

        # 7) Revoking pairing wipes in-memory token, invalidates its untriggered request, and blocks trigger
        rv = client.post(f"/api/v1/live/pairings/{pr['id']}/revoke", headers=_hdr(otok))
        assert rv.status_code == 200 and rv.json()["pairing"]["state"] == "revoked"
        assert not broker.has_token(pr["id"])
        stale_ready = client.post("/api/v1/live/ui-ready", headers=_hdr(otok), json={
            "request_id": ra_req, "handshake_nonce": detail["handshake_nonce"], "window_session_id": window_id,
            "pilot_run_id": rid, "plan_id": detail["plan_id"], "pairing_id": detail["pairing_id"],
            "frozen_spec_digest": detail["frozen_spec_digest"], "view_state": "visible_focused",
        })
        assert stale_ready.status_code == 409
        blk = client.post(f"/api/v1/live/client/trigger/{ra_req}", headers={"X-Argo-Live-Client": ckey})
        assert blk.status_code == 409 and blk.json()["error_code"] == "LIVE_REQUEST_NOT_ARMED"
        assert client.get(f"/api/v1/live/client/status/{ra_req}", headers={"X-Argo-Live-Client": ckey}).json()["state"] == "invalidated"

        # 8) Incremental cursor deduplication & zero polling spam in live_snapshot
        s1 = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid}&after_live=0", headers=_hdr(otok)).json()
        assert len(s1["live_events"]) >= 2
        cur_seq = s1["live_events_last_seq"]
        s2 = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid}&after_live={cur_seq}", headers=_hdr(otok)).json()
        assert s2["live_events"] == []
        assert len(s2["tree"]) == 8
        assert "r5d_" not in json.dumps(s1) and otok not in json.dumps(s1)

        # 9) Completed run is history-only: a new execution request is never dispatched.
        rid_done = _seed_awaiting_run(ledger, owner_id, proj_id, phase="complete")
        _ = client.post("/api/v1/live/pairings", headers=_hdr(otok, str(uuid.uuid4())), json={
            "pilot_run_id": rid_done, "alias": "done-pilot", "allow_execute": True,
        })
        f_res = client.post("/api/v1/live/client/intent", headers={"X-Argo-Live-Client": ckey}, json={
            "action": "run-approved", "alias": "done-pilot", "window_session_id": window_id,
        })
        assert f_res.status_code == 200 and f_res.json()["state"] == "terminal_history"
        f_req = f_res.json()["request_id"]
        assert f_res.json()["started"] is False and f_res.json()["is_terminal"] is True
        dup = client.post(f"/api/v1/live/client/trigger/{f_req}", headers={"X-Argo-Live-Client": ckey})
        assert dup.status_code == 409 and dup.json()["error_code"] == "LIVE_REQUEST_NOT_EXECUTABLE"
        snap_done = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid_done}", headers=_hdr(otok)).json()
        assert snap_done["is_terminal"] is True
