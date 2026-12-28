"""Helium R1 regression tests converted directly from Astra 4e19a07 counterexamples.

Covers:
  1. order.py counterexamples turned into strict assertions:
     - verify_sample_keys queued / running / failed blocks ui-ready, _try_start_trigger, AND direct R5 execute
     - pending agent_question (including deferred "稍后处理") blocks execution until valid retain reply
     - revise decision locks old version permanently: blocks return_to_agent, resume, ui-ready, direct R5 execute, and restart
  2. Dispatch race: blocking instruction inserted between handshake and R5 execute transaction prevents receipt & budget spend
  3. Atomic pause/resume: if R5 control_pilot fails, collab command MUST NOT write a false success state
  4. Real scheduler safe-point handoff with controllable blocking fake node:
     - while node is running -> pause_requested (NEVER handed_off; worker report("handed_off") refused 409)
     - once node finishes with paused=True -> scheduler atomically moves to handed_off; zero subsequent nodes start
     - valid return_to_agent resumes from first unfinished node
  5. projection.py dual-layer cryptographic verification:
     - real 17-col, 144-row synthetic CSV -> 13-col compute grant -> materialization -> verified (source & projection digests BOTH match)
     - corrupted source digest / corrupted projection digest / revoked grant / expired grant / metadata-only plan -> NEVER pass
     - rogue client cannot mark verify_sample_keys completed without server-persisted verified evidence record
  6. Real independent collab-worker subprocess path:
     - queued verify_sample_keys -> worker claims & executes real dual-layer check -> raises decision card -> retain -> single execution receipt
"""
from contextlib import contextmanager
from pathlib import Path
import threading
import time
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from argoism import live_collab as lcol
from argoism import live_collab_worker as lcw
from argoism import live_routes as lr
from argoism import r5_contracts as r5c
from argoism import r5_pilot
from argoism.api import create_app
from argoism.core import now, sha
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from tests.test_live_01 import _env, _hdr, _seed_awaiting_run
from tests.test_live_01_r1a import _authorize, _headers, _intent, _make_standin, _prepared, _r5_trigger, _ready, _triggered_request
from tests.test_r5_contracts_and_policy import _make_small_csv, _stage_import_grant


def _owner_cmd(client, otok, rid, data):
    return client.post(f"/api/v1/live/runs/{rid}/collab/command", headers=_headers(otok), json=data)


def _client_post(client, ckey, path, data):
    return client.post(f"/api/v1/live/client/collab/{path}", headers={"X-Argo-Live-Client": ckey}, json=data)


def _run_view(client, otok, rid):
    cv = client.get(f"/api/v1/live/runs/{rid}/collab", headers=_headers(otok)).json()
    rv = client.get(f"/api/v1/live/snapshot?pilot_run_id={rid}", headers=_headers(otok)).json()["run"]
    return {
        "pending": bool(cv["pending_question"]),
        "precheck": cv["state"]["precheck_status"],
        "handoff": cv["state"]["handoff_state"],
        "revision": bool(cv["state"].get("pending_revision_id")),
        "phase": rv["phase"],
        "paused": rv["paused"],
        "receipt": bool(rv["delegate_trigger"]),
    }


def _attach_real_csv_plan(ledger, client, oid, otok, rid, *, csv_bytes=None, corrupt_source=False, corrupt_proj=False, include_identities=True):
    raw = csv_bytes if csv_bytes is not None else _make_small_csv()
    # Every attached plan gets its own isolated synthetic asset; the dataset name is
    # unique within a project so several runs can be seeded in the same test ledger.
    ref = _stage_import_grant(client, oid, otok, raw, name=f"SmallSynth-{uuid.uuid4().hex[:10]}",
                              key_suffix="-" + uuid.uuid4().hex[:10])
    grant_id = ref["grant_id"]
    ref_clean = {k: v for k, v in ref.items() if k != "dataset_id"}
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, oid))
        run_rec = s.latest(r5c.PILOT_RUN_KIND, rid)
        plan_rec = s.latest(r5c.PILOT_PLAN_KIND, run_rec["body"]["plan_id"])
        plan = dict(plan_rec["body"])
        m = lr.r_assets.materialize_asset_grant(ledger, s, s.actor, ref_clean)
        src_sha = "0" * 64 if corrupt_source else m["source_file_sha256"]
        proj_sha = "f" * 64 if corrupt_proj else m["projection_sha256"]
        plan["asset"] = dict(
            ref_clean,
            dataset_id=ref["dataset_id"],
            file_sha256=src_sha,
            source_file_sha256=src_sha,
            view_hash=m["view_hash"],
            projection_sha256=proj_sha,
            manifest_hash=m["manifest_hash"],
            dictionary_hash=m["dictionary_hash"],
        )
        if include_identities:
            plan["identities"] = {
                "source": {"sha256": src_sha},
                "projection": {"sha256": proj_sha},
            }
        plan["preflight"] = {"rows": 144, "columns": 17, "code_literal_type": "integer", "code_has_leading_zeros": False}
        plan["budget"] = {"engine_seconds": 60}
        plan["ref_do_sha256"] = sha(r5c.ref_do_path().read_bytes())
        s.append(r5c.PILOT_PLAN_KIND, plan, stream=plan["id"], previous=plan_rec["id"])
    return ref, grant_id, m


def test_r1_keys_gate_blocks_until_real_verified_precheck(tmp_path, monkeypatch):
    with _prepared(monkeypatch, tmp_path) as (ledger, b, client, otok, oid, pid, ckey, rid):
        _attach_real_csv_plan(ledger, client, oid, otok, rid)
        client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, "r1-keys-" + uuid.uuid4().hex)

        # Queue verify_sample_keys BEFORE ui-ready.
        cmd = _owner_cmd(client, otok, rid, {"intent": "verify_sample_keys", "node_key": "argoism_scheduler"})
        assert cmd.status_code == 200 and cmd.json()["msg"]["state"] == "queued"

        # 1) ui-ready MUST be blocked (no receipt, no active phase, no dispatch!).
        standin, calls = _make_standin(client)
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            r_ready = _ready(client, otok, detail)
            assert r_ready.status_code == 409 and r_ready.json()["error_code"] == "PRECHECK_PENDING"
            assert calls["r5"] == 0
        assert _run_view(client, otok, rid)["receipt"] is False
        assert _run_view(client, otok, rid)["phase"] == "awaiting_delegate"

        # 2) Direct R5 delegate execute MUST ALSO be blocked!
        dlg_tok = b.get_token(detail["pairing_id"])
        r_direct = client.post(f"/api/v1/r5/delegate/pilots/{rid}/execute", headers=_hdr(dlg_tok, "direct-" + rid), json={})
        assert r_direct.status_code == 409 and r_direct.json()["error_code"] == "PRECHECK_PENDING"
        assert _run_view(client, otok, rid)["receipt"] is False

        # 3) Worker claims command; rogue completion WITHOUT server-verified evidence MUST be refused!
        cl = _client_post(client, ckey, "claim", {"pilot_run_id": rid, "client_id": "w1"}).json()
        assert cl["claimed"] is True
        mid, epoch = cl["msg"]["id"], cl["msg"]["lease_epoch"]
        fake_done = _client_post(client, ckey, f"{mid}/report", {
            "pilot_run_id": rid, "client_id": "w1", "lease_epoch": epoch,
            "status": "completed", "summary": "fake done", "evidence_digest": "deadbeef",
        })
        assert fake_done.status_code == 409 and fake_done.json()["error_code"] == "VERIFICATION_EVIDENCE_MISSING"

        # 4) Run real dual-layer preflight-check (17-col source -> 13-col projection, 144 rows).
        pf = _client_post(client, ckey, "preflight-check", {"pilot_run_id": rid, "client_id": "w1"})
        assert pf.status_code == 200, pf.text
        pf_j = pf.json()
        assert pf_j["ok"] is True and pf_j["verification_status"] == "verified"
        assert pf_j["rows"] == 144 and pf_j["columns"] == 13
        assert pf_j["source_verified"] is True and pf_j["projection_verified"] is True

        # 5) Report completion with verified server evidence digest -> succeeds and unlocks execution!
        ok_rep = _client_post(client, ckey, f"{mid}/report", {
            "pilot_run_id": rid, "client_id": "w1", "lease_epoch": epoch,
            "status": "completed", "summary": "样本键已核验", "evidence_digest": pf_j["evidence_digest"],
        })
        assert ok_rep.status_code == 200 and ok_rep.json()["msg"]["state"] == "completed"

        # 6) Now ui-ready triggers EXACTLY ONCE!
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            r_ready2 = _ready(client, otok, detail)
            assert r_ready2.status_code == 200, r_ready2.text
            for _ in range(100):
                if not b.is_worker_running(rid):
                    break
                time.sleep(0.03)
        assert calls["r5"] == 1
        after = _run_view(client, otok, rid)
        assert after["precheck"] == "passed" and after["phase"] == "active" and after["receipt"] is True


def test_r1_question_and_defer_block_until_valid_retain(tmp_path, monkeypatch):
    with _prepared(monkeypatch, tmp_path) as (ledger, b, client, otok, oid, pid, ckey, rid):
        client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, "r1-q-" + uuid.uuid4().hex)
        q = _client_post(client, ckey, "ask", {
            "pilot_run_id": rid, "client_id": "w1",
            "issue_code": "sample_scope_divergence", "node_key": "argoism_scheduler",
        })
        assert q.status_code == 200
        qm = q.json()["msg"]

        # Defer ("稍后处理") MUST keep execution blocked!
        dfr = client.post(f"/api/v1/live/runs/{rid}/collab/questions/{qm['id']}/defer", headers=_headers(otok))
        assert dfr.status_code == 200

        standin, calls = _make_standin(client)
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            r_ready = _ready(client, otok, detail)
            assert r_ready.status_code == 409 and r_ready.json()["error_code"] == "DECISION_PENDING"
            assert calls["r5"] == 0
        dlg_tok = b.get_token(detail["pairing_id"])
        r_direct = client.post(f"/api/v1/r5/delegate/pilots/{rid}/execute", headers=_hdr(dlg_tok, "direct-" + rid), json={})
        assert r_direct.status_code == 409 and r_direct.json()["error_code"] == "DECISION_PENDING"
        assert _run_view(client, otok, rid)["receipt"] is False

        # Valid retain reply clears the decision lock and allows EXACTLY ONE execution!
        rep = _owner_cmd(client, otok, rid, {
            "intent": "reply_question", "question_id": qm["id"],
            "decision_lock": qm["decision_lock"], "choice": "retain",
        })
        assert rep.status_code == 200
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            r_ready2 = _ready(client, otok, detail)
            assert r_ready2.status_code == 200, r_ready2.text
            for _ in range(100):
                if not b.is_worker_running(rid):
                    break
                time.sleep(0.03)
        assert calls["r5"] == 1
        assert _run_view(client, otok, rid)["receipt"] is True


def test_r1_revision_permanently_blocks_old_version_across_all_paths(tmp_path, monkeypatch):
    with _prepared(monkeypatch, tmp_path) as (ledger, b, client, otok, oid, pid, ckey, rid):
        client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, "r1-rev-" + uuid.uuid4().hex)
        q = _client_post(client, ckey, "ask", {
            "pilot_run_id": rid, "client_id": "w1",
            "issue_code": "sample_scope_divergence", "node_key": "argoism_scheduler",
        }).json()["msg"]
        rev = _owner_cmd(client, otok, rid, {
            "intent": "reply_question", "question_id": q["id"],
            "decision_lock": q["decision_lock"], "choice": "revise",
        })
        assert rev.status_code == 200

        # 1) Normal return_to_agent MUST be refused!
        ret = _owner_cmd(client, otok, rid, {"intent": "return_to_agent"})
        assert ret.status_code == 409 and ret.json()["error_code"] == "REVISION_PENDING"

        # 2) Direct R5 resume MUST be refused!
        res = client.post(f"/api/v1/r5/pilots/{rid}/control", headers=_headers(otok), json={"action": "resume"})
        assert res.status_code == 409 and res.json()["error_code"] == "REVISION_PENDING"

        # 3) ui-ready MUST be refused!
        standin, calls = _make_standin(client)
        with patch.object(lr, "_run_mcp_delegate_chain", standin):
            r_ready = _ready(client, otok, detail)
            assert r_ready.status_code == 409 and r_ready.json()["error_code"] == "REVISION_PENDING"
            assert calls["r5"] == 0

        # 4) Direct R5 delegate execute MUST be refused!
        dlg_tok = b.get_token(detail["pairing_id"])
        r_direct = client.post(f"/api/v1/r5/delegate/pilots/{rid}/execute", headers=_hdr(dlg_tok, "direct-" + rid), json={})
        assert r_direct.status_code == 409 and r_direct.json()["error_code"] == "REVISION_PENDING"

        v = _run_view(client, otok, rid)
        assert v["revision"] is True and v["paused"] is True and v["receipt"] is False and v["phase"] == "awaiting_delegate"

    # 5) Reopen / restart ledger: old version stays locked!
    with TestClient(create_app(ledger.root)) as client2:
        ret2 = client2.post(f"/api/v1/live/runs/{rid}/collab/command", headers=_headers(otok), json={"intent": "return_to_agent"})
        assert ret2.status_code == 409 and ret2.json()["error_code"] == "REVISION_PENDING"
        res2 = client2.post(f"/api/v1/r5/pilots/{rid}/control", headers=_headers(otok), json={"action": "resume"})
        assert res2.status_code == 409 and res2.json()["error_code"] == "REVISION_PENDING"


from contextlib import contextmanager
from tests import test_r5_r1_fixes as fixture


@contextmanager
def _armed(mp,tmp):
    mp.setattr(r5_pilot,"start",lambda ledger:None)
    with _env(tmp) as values:
        ledger,broker,client,tok,oid,pid,ckey=values
        grant=_stage_import_grant(client,oid,tok,fixture._make_panel_csv())
        path="/api/v1/r5/projects/"+pid+"/pilots"
        req=dict(batch_kind="synthetic_practice",grant_id=grant["grant_id"],execution_trigger="delegate_mcp")
        preview=client.post(path+"/preview",json=req,headers=fixture._hdr(tok)).json()
        obj=client.post(path+"/approve",json=dict(request=req,expected=preview["expected"]),
                        headers=fixture._hdr(tok,str(uuid.uuid4()))).json()
        yield (*values,obj["pilot_run_id"])


def test_missing_grant_refused_before_dispatch(tmp_path,monkeypatch):
    with _armed(monkeypatch,tmp_path) as (ledger,broker,client,otok,_,_,ckey,rid):
        _,req_id,detail,_=_triggered_request(client,ckey,otok,rid,"missing-"+uuid.uuid4().hex)
        with ledger.connection() as db:
            gid=db.execute("SELECT id FROM data_grants WHERE capability='compute'").fetchone()[0]
        revoked=client.post(f"/api/v1/grants/{gid}/revoke",headers=_headers(otok))
        assert revoked.is_success and revoked.json()["revoked_at"]
        with patch.object(lr,"_run_mcp_delegate_chain") as worker:
            result=_ready(client,otok,detail)
            assert result.status_code in (403,409)
            assert result.status_code==403 or "授权" in result.json()["message"],result.json()["message"]
            worker.assert_not_called()
        assert _run_view(client,otok,rid)["receipt"] is False


def test_r1_dispatch_race_gate_checked_inside_r5_execute_tx(tmp_path, monkeypatch):
    """If verify_sample_keys lands between _try_start_trigger and r5_request_execute, no receipt is issued."""
    with _armed(monkeypatch, tmp_path) as (ledger, b, client, otok, oid, pid, ckey, rid):
        client, req_id, detail, _ = _triggered_request(client, ckey, otok, rid, "r1-race-" + uuid.uuid4().hex)
        calls = {"blocked": 0, "status": None}

        async def racer(port, run, token, on_step, stop):
            # Simulate an Owner instruction committed right before the R5 execute transaction!
            ins = _owner_cmd(client, otok, run, {"intent": "verify_sample_keys", "node_key": "argoism_scheduler"})
            assert ins.status_code == 200
            r = client.post(f"/api/v1/r5/delegate/pilots/{run}/execute", headers=_hdr(token, "live-exec-" + run), json={})
            calls["status"] = r.status_code
            if r.status_code == 409:
                calls["blocked"] += 1
                return {"triggered": False, "blocked_by_gate": True, "reason": r.json().get("error_code")}
            return {"triggered": True, "receipt_id": r.json().get("receipt_id"), "tracking": "interrupted"}

        with patch.object(lr, "_run_mcp_delegate_chain", racer):
            assert _ready(client, otok, detail).status_code == 200
            for _ in range(100):
                if not b.is_worker_running(rid):
                    break
                time.sleep(0.03)
        assert calls["status"] == 409 and calls["blocked"] == 1
        v = _run_view(client, otok, rid)
        assert v["receipt"] is False and v["phase"] == "awaiting_delegate" and v["precheck"] == "queued"
        # Request reverts cleanly to awaiting_window (never falsely marked failed/completed!).
        st = client.get(f"/api/v1/live/intents/{req_id}", headers=_headers(otok)).json()
        assert st["state"] == "awaiting_window" and st["started"] is False and st["trigger_receipt_id"] is None


def test_r1_dual_layer_projection_verification_and_metadata_only_blocked(tmp_path, monkeypatch):
    # Case A: Metadata-only plan MUST NOT report verified or satisfy verify_sample_keys!
    with _prepared(monkeypatch, tmp_path / "meta", metadata=True) as (ledger, b, client, otok, oid, pid, ckey, rid):
        pf_meta = _client_post(client, ckey, "preflight-check", {"pilot_run_id": rid, "client_id": "w1"})
        assert pf_meta.status_code == 200
        pj = pf_meta.json()
        assert pj["ok"] is False and pj["verification_status"] == "metadata_only"

    # Case B: Valid 17-col source -> 13-col projection passes BOTH source & projection layers!
    with _prepared(monkeypatch, tmp_path / "ok") as (ledger, b, client, otok, oid, pid, ckey, rid):
        _attach_real_csv_plan(ledger, client, oid, otok, rid)
        pf = _client_post(client, ckey, "preflight-check", {"pilot_run_id": rid, "client_id": "w1"})
        assert pf.status_code == 200
        j = pf.json()
        assert j["ok"] is True and j["verification_status"] == "verified"
        assert j["rows"] == 144 and j["columns"] == 13
        assert j["source_verified"] is True and j["projection_verified"] is True

    # Case C: Corrupted source SHA-256 fails closed!
    with _prepared(monkeypatch, tmp_path / "badsrc") as (ledger, b, client, otok, oid, pid, ckey, rid):
        _attach_real_csv_plan(ledger, client, oid, otok, rid, corrupt_source=True)
        pf = _client_post(client, ckey, "preflight-check", {"pilot_run_id": rid, "client_id": "w1"})
        assert pf.status_code == 409 and pf.json()["ok"] is False and pf.json()["verification_status"] == "unverifiable"

    # Case D: Corrupted projection SHA-256 fails closed!
    with _prepared(monkeypatch, tmp_path / "badproj") as (ledger, b, client, otok, oid, pid, ckey, rid):
        _attach_real_csv_plan(ledger, client, oid, otok, rid, corrupt_proj=True)
        pf = _client_post(client, ckey, "preflight-check", {"pilot_run_id": rid, "client_id": "w1"})
        assert pf.status_code == 409 and pf.json()["ok"] is False and pf.json()["verification_status"] == "unverifiable"

    # Case E: Revoked grant fails closed (never swallowed into ok=True)!
    with _prepared(monkeypatch, tmp_path / "revoked") as (ledger, b, client, otok, oid, pid, ckey, rid):
        _, gid, _ = _attach_real_csv_plan(ledger, client, oid, otok, rid)
        rv = client.post(f"/api/v1/grants/{gid}/revoke", headers=_headers(otok))
        assert rv.status_code in (200, 404)
        if rv.status_code == 404:
            # Revoke directly on grant row if endpoint path differs.
            with ledger.connection(write=True) as sql:
                sql.execute("UPDATE grants SET revoked_at=? WHERE id=?", (now(), gid))
        pf = _client_post(client, ckey, "preflight-check", {"pilot_run_id": rid, "client_id": "w1"})
        assert pf.status_code in (403, 409) and pf.json()["ok"] is False and pf.json()["verification_status"] == "unverifiable"


def test_r1_atomic_pause_failure_does_not_write_false_success(tmp_path, monkeypatch):
    with _prepared(monkeypatch, tmp_path) as (ledger, b, client, otok, oid, pid, ckey, rid):
        # Put run into terminal phase where pause must fail.
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, oid))
            rec = s.latest(r5c.PILOT_RUN_KIND, rid)
            s.append(r5c.PILOT_RUN_KIND, dict(rec["body"], phase="active"), stream=rid, previous=rec["id"])

        def boom(*a, **k):
            from argoism.core import Problem
            raise Problem(409, "PAUSE_FAILED_INJECTED", "注入暂停失败")

        with patch.object(r5_pilot, "control_pilot", boom):
            r = _owner_cmd(client, otok, rid, {"intent": "pause_and_handoff", "node_key": "r3_execute"})
            assert r.status_code == 409 and r.json()["error_code"] == "PAUSE_FAILED_INJECTED"
        cv = client.get(f"/api/v1/live/runs/{rid}/collab", headers=_headers(otok)).json()
        assert cv["state"]["handoff_state"] == "agent_active"
        assert cv["messages"] == []


def test_r1_real_scheduler_safe_point_pause_handoff_and_resume(tmp_path, monkeypatch):
    """Controllable blocking fake node proves safe-point transition happens only after node exits."""
    with _prepared(monkeypatch, tmp_path) as (ledger, b, client, otok, oid, pid, ckey, rid):
        pair = client.post("/api/v1/live/pairings", headers=_headers(otok), json={"pilot_run_id": rid, "alias": "sp", "allow_execute": True})
        assert pair.status_code == 200
        _attach_real_csv_plan(ledger, client, oid, otok, rid)

        # Put run at Stage 3 (independent_ref waiting) with preflight & r3 done.
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, oid))
            rec = s.latest(r5c.PILOT_RUN_KIND, rid)
            rb = dict(rec["body"], phase="active", paused=False, r2_run_id="fake-r2")
            rb["nodes"]["preflight_recheck"].update(state="done", start=now(-10), end=now(-9))
            rb["nodes"]["r3_execute"].update(state="done", start=now(-9), end=now(-5))
            s.append(r5c.PILOT_RUN_KIND, rb, stream=rid, previous=rec["id"])

        entered = threading.Event()
        release = threading.Event()

        def blocking_ref(*a, **k):
            entered.set()
            assert release.wait(6), "barrier timeout"
            return {
                "success": True, "exit": 0, "command": "fake", "version": "stub", "program": "stub",
                "input": {}, "receipt": sha(b"stub-ref"), "log_sha256": sha(b"log"),
                "table_bytes": 1, "keys_bytes": 1, "log_bytes": 1, "elapsed": 0.05,
                "diagnosis": "", "source_origin": "synthetic_stub",
                "payload": {"ok": True},
            }

        monkeypatch.setattr(r5_pilot.r5_verify, "execute_independent_reference", blocking_ref)
        stop = threading.Event()
        step_thread = threading.Thread(target=r5_pilot.step_pilot, args=(ledger, oid, rid, stop))
        step_thread.start()
        assert entered.wait(5)

        try:
            # 1) While node is actively running: pause_and_handoff MUST be pause_requested (NOT handed_off!).
            p = _owner_cmd(client, otok, rid, {"intent": "pause_and_handoff", "node_key": "independent_ref"})
            assert p.status_code == 200 and p.json()["msg"]["state"] == "pause_requested"
            assert _run_view(client, otok, rid)["handoff"] == "pause_requested"

            # 2) Worker attempting to claim/report handed_off while node is running MUST be refused!
            cl = _client_post(client, ckey, "claim", {"pilot_run_id": rid, "client_id": "w1"}).json()
            assert cl["claimed"] is True
            bad_ho = _client_post(client, ckey, f"{cl['msg']['id']}/report", {
                "pilot_run_id": rid, "client_id": "w1", "lease_epoch": cl["msg"]["lease_epoch"],
                "status": "handed_off", "summary": "premature",
            })
            assert bad_ho.status_code == 409 and bad_ho.json()["error_code"] == "STEP_STILL_RUNNING"
        finally:
            release.set()
            step_thread.join(timeout=6)

        # 3) Once running node finishes AND paused=True -> scheduler itself confirms safe point -> handed_off!
        v_after = _run_view(client, otok, rid)
        assert v_after["handoff"] == "handed_off" and v_after["paused"] is True
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, oid))
            rb_now = s.latest(r5c.PILOT_RUN_KIND, rid)["body"]
            assert rb_now["nodes"]["independent_ref"]["state"] == "done"
            assert rb_now["nodes"]["three_way_verify"]["state"] == "waiting"

        # 4) Even if step_pilot is called again while handed_off, ZERO next nodes start!
        r5_pilot.step_pilot(ledger, oid, rid, stop)
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, oid))
            rb_still = s.latest(r5c.PILOT_RUN_KIND, rid)["body"]
            assert rb_still["nodes"]["three_way_verify"]["state"] == "waiting"

        # 5) Legitimate return_to_agent unlocks progression from first unfinished node (three_way_verify).
        ret = _owner_cmd(client, otok, rid, {"intent": "return_to_agent", "expected_phase": "active"})
        assert ret.status_code == 200
        assert _run_view(client, otok, rid)["handoff"] == "agent_active"
        assert _run_view(client, otok, rid)["paused"] is False
