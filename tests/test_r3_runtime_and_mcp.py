"""R3-04..R3-11 / R3-R1 Group B & C: Real TWFE+LOO+Qwen+aux exec, real Sen (21/197/2.375), barrier, drift, crash, MCP."""
import csv
import io
import itertools
import json
import math
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import threading
import time
from unittest.mock import patch
import urllib.request
import zipfile

import uvicorn

from argoism import (
    harness_local,
    harness_plan,
    r3_contracts as rc,
    r3_coordinator as coord,
    r3_local_model,
    research_assets as r_assets,
    research_panel as panel,
)
from argoism.api import create_app
from argoism.core import now
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from sdk.r3_client import R3Client
from tests.test_r2_a0_asset_flow import _create_compute_session, _upload_csv_dataset
from tests.test_r2_a0_blockers import _init_space, _post
from tests.test_r2_stage2_twfe import STANDARD_UNITS, _install_upstream


def _wait_r3(client, headers, task_id, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/r3/tasks/{task_id}?after=0", headers=headers)
        assert r.status_code == 200, r.text
        d = r.json()
        if d["task"]["phase"] != "active":
            return d
        time.sleep(0.35)
    raise AssertionError(f"R3 task {task_id} timed out")


def _sen_tied_csv_and_ref():
    """In-repo synthetic Sen fixture WITH tied X values (21 rows, 197 non-tied pairs, slope 2.375)."""
    # 7 firms x 3 years (2019..2021) with repeated invest values yielding exact tied X pairs
    xs = [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 9, 10, 11, 12, 13, 14]
    # Construct 197 non-tied pairs: C(21,2)=210; 13 pairs with equal X -> 13 tied pairs?
    # Better: 14 distinct X + 7 duplicate X = 7 duplicate pairs?
    # For exact 13 tied pairs: one value x=10 appears 5 times (C(5,2)=10) + x=20 appears 3 times (C(3,2)=3) -> 10+3=13 -> 210-13=197!
    xs = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 10, 10, 10, 11, 12, 13, 20, 20, 20, 21]
    pts = []
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["firm", "period", "invest", "output_idx"])
    for idx, x in enumerate(xs):
        y = 2.375 * x + (((idx % 3) - 1) * 0.0)
        pts.append((float(x), float(y)))
        w.writerow([f"F{(idx % 7) + 1}", 2019 + (idx // 7), x, y])
    slopes = [(v - y) / (u - x) for (x, y), (u, v) in itertools.combinations(pts, 2) if x != u]
    return buf.getvalue().encode("utf-8"), len(pts), len(slopes), statistics.median(slopes)


def _sen_csv_and_ref():
    return _sen_tied_csv_and_ref()


def _stub_r2_complete_sen(ledger, owner_id, r2_run_id, valid_obs=21, pairs=197, slope=2.375):
    from argoism import research_flow
    # Wait cleanly until R3 finishes parallel preflight & releases the held R2 run!
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, owner_id))
            _p, st = research_flow.load(s, r2_run_id)
            if st["phase"] in ("active", "complete"):
                break
        time.sleep(0.05)
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        _p, st = research_flow.load(s, r2_run_id)
        if st["phase"] == "complete":
            return  # Real R2 Sen already finished cleanly after release!
        assert st["phase"] == "active", f"Expected R2 released to active before stub, got {st['phase']}"
        rec = s.latest(r_assets.STATE, r2_run_id)
        att_id = s.append(r_assets.ATTEMPT, dict(
            node="Python", run=r2_run_id, attempt=1,
            result=dict(success=True, payload=dict(valid_obs=valid_obs, pairs=pairs, slope=slope), receipt="ab" * 32),
        ))["id"]
        st2 = dict(st, phase="complete", held_for_r3=False, attempts=[att_id])
        st2["nodes"] = dict(st["nodes"])
        st2["nodes"]["Python"] = dict(st["nodes"]["Python"], state="done", start=now(), end=now(), attempt=1)
        st2["summary"] = dict(slope_blocked=False, declarative_checks=dict(
            binding_status="已绑定", covered=False, pass_status="仅人工核对 / 规则未覆盖（检查未执行或不支持）",
        ))
        s.append(r_assets.STATE, st2, stream=r2_run_id, previous=rec["id"])


def test_r3_real_twfe_loo_qwen_and_aux_exec_closed_loop(tmp_path):
    """Single REAL end-to-end TWFE: held->preflight->release->Stata18+Python 50-item->Qwen->host aux exec->LOO 36/36->ZIP."""
    q_lock = harness_local.lock()
    with _init_space(tmp_path, "r3-real-twfe") as (_inst, _app, client, headers, owner_id):
        _install_upstream(client, headers)
        ds = _upload_csv_dataset(client, headers, "A面板", "panel.csv", panel.synthetic().encode("utf-8"),
                                 ["code", "year"], columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()})
        _create_compute_session(client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"], list(panel.FIELDS), [])

        req_twfe = {
            "goal": "分析已授权面板中数字化转型对 TFP_LP 的关系，使用双向固定效应并做逐企业留一敏感性检查。",
            "aux_mode": "qwen_local",
            "allow_rule_fallback": False,
        }
        pv = client.post("/api/v1/r3/preview", headers=headers, json=req_twfe).json()
        assert pv["status"] == "preview"
        assert pv["plan"]["local_model_lock"]["sha256"] == q_lock["sha256"]
        assert pv["plan"]["summary_card"]["loo_precheck"]["disclosure_allowed"] is True

        ap = _post(client, headers, "/api/v1/r3/approve", {"request": req_twfe, "expected": pv["expected"]})
        assert ap.status_code == 200 and ap.json()["r2_phase"] == "held"
        tid = ap.json()["task_id"]

        done = _wait_r3(client, headers, tid, timeout=180)
        assert done["task"]["phase"] == "complete", done["task"]
        summ = done["task"]["summary"]
        assert summ["reportable"] is True and summ["main_status"] == "verified" and summ["aux_status"] == "succeeded"
        assert summ["primary_engine"] == "Stata" and summ["sample"]["N"] == 253 and summ["sample"]["G"] == 36
        assert summ["max_abs_diff"] < 1e-6 and len(summ["items"]) == 50

        # Parallel read-only checks ran on distinct threads
        dn, mn = done["task"]["nodes"]["data_check"], done["task"]["nodes"]["method_check"]
        assert dn["thread_id"] != mn["thread_id"]

        # Qwen real model-assisted selection + real host execution closed loop!
        aux_dec, aux_ex = summ["aux_decision"], summ["aux_execution"]
        assert aux_dec["decision_kind"] == "model_assisted" and aux_dec["source"] == "local_qwen"
        assert aux_dec["selected_tool"] in rc.TWFE_AUX_MENU
        assert aux_ex["tool"] == aux_dec["selected_tool"] and aux_ex["status"] == "succeeded" and aux_ex["verdict"] == "ok"
        assert aux_ex["evidence_id"] == "ev_aux_exec"
        assert done["task"]["budget"]["model_calls_used"] == 1
        assert "TFP_LP" not in json.dumps(aux_dec["input_brief"])

        # Pre-registered LOO 36/36 with real start < end!
        loo = summ["loo"]
        assert loo["status"] == "complete" and loo["succeeded"] == 36 and loo["disclosure_allowed"] is True
        ln = done["task"]["nodes"]["sensitivity_loo"]
        assert ln["start"] != ln["end"] and loo["elapsed_ms"] > 0

        # Persistent attempts ledger recorded before calls
        att_tools = [a["tool"] for a in done["attempts"]]
        assert "select:qwen_local" in att_tools and f"exec:{aux_ex['tool']}" in att_tools and "loo.twfe.v1" in att_tools

        # Event ordering confirms r2_released happened AFTER parallel_checks_done and aux_tool_executed after aux_tool_selected
        verbs = [e["verb"] for e in done["events"]]
        assert verbs.index("parallel_checks_done") < verbs.index("r2_released") < verbs.index("verified")
        assert verbs.index("aux_tool_selected") < verbs.index("aux_tool_executed") < verbs.index("archived")

        # ZIP bundle includes attempts.jsonl and ev_aux_exec
        zb = client.get(f"/api/v1/r3/tasks/{tid}/bundle", headers=headers)
        assert zb.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zb.content)) as zf:
            assert {"manifest.json", "report.md", "research.json", "evidence-index.json", "events.jsonl", "attempts.jsonl"} <= set(zf.namelist())
            ev_idx = json.loads(zf.read("evidence-index.json").decode("utf-8"))
            assert "ev_aux_exec" in {e["id"] for e in ev_idx["entries"]}


def test_r3_real_sen_tied_x_21_197_and_aux_exec(tmp_path):
    """Real Sen path with tied X values (21 obs, 197 non-tied pairs, slope 2.375) + real pair-coverage aux exec."""
    raw_csv, ref_n, ref_pairs, ref_slope = _sen_tied_csv_and_ref()
    assert (ref_n, ref_pairs, ref_slope) == (21, 197, 2.375)
    with _init_space(tmp_path, "r3-real-sen") as (_inst, _app, client, headers, owner_id):
        _install_upstream(client, headers)
        ds = _upload_csv_dataset(client, headers, "小面板", "sen.csv", raw_csv, ["firm", "period"])
        _create_compute_session(client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"],
                                ["firm", "period", "invest", "output_idx"], [])
        req = {"goal": "仅描述 invest 与 output_idx 的关系，使用 Sen 斜率。", "aux_mode": "builtin"}
        pv = client.post("/api/v1/r3/preview", headers=headers, json=req).json()
        assert pv["plan"]["summary_card"]["sample_estimate"]["valid_obs"] == 21
        assert pv["plan"]["summary_card"]["sample_estimate"]["pairs"] == 197
        assert pv["plan"]["summary_card"]["sample_estimate"]["tied_x_pairs_excluded"] == 13

        ap = _post(client, headers, "/api/v1/r3/approve", {"request": req, "expected": pv["expected"]})
        done = _wait_r3(client, headers, ap.json()["task_id"], timeout=60)
        assert done["task"]["phase"] in ("complete", "complete_with_warnings")
        summ = done["task"]["summary"]
        assert summ["reportable"] is True and summ["main_status"] == "verified" and summ["aux_status"] == "succeeded"
        assert summ["sample"]["valid_obs"] == 21 and summ["sample"]["pairs"] == 197
        assert math.isclose(summ["sen_slope"], 2.375, abs_tol=1e-9)
        assert summ["aux_execution"]["tool"] == "audit_sen_pair_coverage"
        assert summ["aux_execution"]["result"]["tied_x_pairs_excluded"] == 13


def test_r3_r1_group_b_barrier_pause_and_drift_stop(tmp_path):
    """Assertion-based barrier test: held R2 MUST have 0 attempts during preflight/pause, and drift MUST stop without report!"""
    raw_csv, *_ = _sen_tied_csv_and_ref()
    entered, release = threading.Event(), threading.Event()
    real_preflight = coord._run_parallel_preflight_checks

    def hold_preflight(*args):
        entered.set()
        release.wait(10)
        return real_preflight(*args)

    with _init_space(tmp_path, "r3-barrier") as (_inst, _app, client, headers, owner_id):
        _install_upstream(client, headers)
        ds = _upload_csv_dataset(client, headers, "小面板", "sen.csv", raw_csv, ["firm", "period"])
        _create_compute_session(client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"],
                                ["firm", "period", "invest", "output_idx"], [])
        req = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。"}
        pv = client.post("/api/v1/r3/preview", headers=headers, json=req).json()

        with patch.object(coord, "_run_parallel_preflight_checks", side_effect=hold_preflight):
            ap = _post(client, headers, "/api/v1/r3/approve", {"request": req, "expected": pv["expected"]}).json()
            tid, r2_id = ap["task_id"], ap["r2_run_id"]
            assert entered.wait(5), "preflight barrier did not trigger"
            # While R3 preflight is blocked on barrier, R2 MUST remain 'held' with 0 attempts!
            st_held = client.get(f"/api/v1/research-v3/{r2_id}", headers=headers).json()["state"]
            assert st_held["phase"] == "held" and len(st_held["attempts"]) == 0
            # Pause while held -> release barrier -> R2 MUST STILL stay held with 0 attempts!
            _post(client, headers, f"/api/v1/r3/tasks/{tid}/control", {"action": "pause"})
            release.set()
            time.sleep(0.8)
            st_paused = client.get(f"/api/v1/research-v3/{r2_id}", headers=headers).json()["state"]
            assert st_paused["phase"] == "held" and len(st_paused["attempts"]) == 0

            # Now inject code digest drift -> resume MUST be rejected (409) & task stops with NO research report!
            with patch.object(rc, "code_digest", return_value="0" * 64):
                r_res = _post(client, headers, f"/api/v1/r3/tasks/{tid}/control", {"action": "resume"})
                assert r_res.status_code == 409
                end = _wait_r3(client, headers, tid, timeout=15)
                assert end["task"]["phase"] == "stopped_drift"
                assert end["report"] is None
                assert end["r3_code_drift"] is True
                st_end = client.get(f"/api/v1/research-v3/{r2_id}", headers=headers).json()["state"]
                assert st_end["phase"] == "cancelled" and len(st_end["attempts"]) == 0


def test_r3_r1_group_b_pause_expire_and_crash_unknown_attempt(tmp_path):
    """Pause MUST still expire when expires_at passes; stuck reserved attempt MUST become unknown/needs_reconcile on restart."""
    raw_csv, *_ = _sen_tied_csv_and_ref()
    with _init_space(tmp_path, "r3-crash") as (inst, app, client, headers, owner_id):
        _install_upstream(client, headers)
        ds = _upload_csv_dataset(client, headers, "小面板", "sen.csv", raw_csv, ["firm", "period"])
        _create_compute_session(client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"],
                                ["firm", "period", "invest", "output_idx"], [])
        req = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。", "aux_mode": "external_mcp"}
        pv = client.post("/api/v1/r3/preview", headers=headers, json=req).json()

        # 1) Paused task whose expires_at is in the past -> MUST transition to 'expired'!
        ap1 = _post(client, headers, "/api/v1/r3/approve", {"request": req, "expected": pv["expected"]}).json()
        t1 = ap1["task_id"]
        _post(client, headers, f"/api/v1/r3/tasks/{t1}/control", {"action": "pause"})
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            rec = s.latest(rc.TASK_KIND, t1)
            tb = dict(rec["body"], budget=dict(rec["body"]["budget"], expires_at="2000-01-01T00:00:00+00:00"))
            s.append(rc.TASK_KIND, tb, stream=t1, previous=rec["id"])
        end1 = _wait_r3(client, headers, t1, timeout=10)
        assert end1["task"]["phase"] == "expired"
        assert end1["task"]["summary"]["reportable"] is False

        # 2) Simulated crash leaving a 'reserved' attempt -> restart marks attempt 'unknown' & task 'needs_reconcile'
        ap2 = _post(client, headers, "/api/v1/r3/approve", {"request": req, "expected": pv["expected"]}).json()
        t2 = ap2["task_id"]
        _post(client, headers, f"/api/v1/r3/tasks/{t2}/control", {"action": "pause"})
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            rc.reserve_attempt(s, t2, "aux_route", "select:qwen_local", attempt_no=1, budget_field="model_calls_used")

    # Restart app over SAME ledger -> must reconcile stuck attempt instead of blind rerun!
    with _init_space_reopen(inst) as (client2, h2):
        end2 = _wait_r3(client2, h2, t2, timeout=10)
        assert end2["task"]["phase"] == "needs_reconcile"
        assert any(a["state"] == "unknown" for a in end2["attempts"])
    assert len(harness_plan.code()) == 64


from contextlib import contextmanager
from fastapi.testclient import TestClient


@contextmanager
def _init_space_reopen(inst):
    with TestClient(create_app(inst)) as c:
        tok = (inst / "owner.token").read_text("utf-8").strip()
        yield c, {"Authorization": f"Bearer {tok}"}


def test_r3_managed_subprocess_and_qwen_fallback(tmp_path, monkeypatch):
    raw_csv, *_ = _sen_tied_csv_and_ref()
    with _init_space(tmp_path, "r3-managed") as (_inst, app, client, headers, owner_id):
        _install_upstream(client, headers)
        ds = _upload_csv_dataset(client, headers, "小面板", "sen.csv", raw_csv, ["firm", "period"])
        _create_compute_session(client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"],
                                ["firm", "period", "invest", "output_idx"], [])
        req_m = {"goal": "仅描述 invest 与 output_idx 的关系，使用 Sen 斜率。", "aux_mode": "managed"}
        pv_m = client.post("/api/v1/r3/preview", headers=headers, json=req_m).json()
        ap_m = _post(client, headers, "/api/v1/r3/approve", {"request": req_m, "expected": pv_m["expected"]}).json()
        _stub_r2_complete_sen(app.state.ledger, owner_id, ap_m["r2_run_id"])
        done_m = _wait_r3(client, headers, ap_m["task_id"], timeout=30)
        assert done_m["task"]["phase"] in ("complete", "complete_with_warnings")
        assert done_m["task"]["summary"]["aux_decision"]["decision_kind"] == "managed_client"
        assert done_m["task"]["summary"]["aux_execution"]["status"] == "succeeded"

        # Qwen unavailable on 2-option menu MUST honestly emit rule_fallback
        monkeypatch.setattr(harness_local, "lock", lambda: (_ for _ in ()).throw(RuntimeError("model_missing_sim")))
        fb = r3_local_model.select_aux_tool(
            {"method_kind": "twfe", "missing_dropped": 3, "singleton_dropped": 1, "final_n": 253, "final_g": 36},
            rc.aux_menu_for("twfe"), allow_rule_fallback=True,
        )
        assert fb["decision_kind"] == "rule_fallback" and "model_missing_sim" in fb["fallback_reason"]


def test_r3_live_mcp_stdio_closed_loop_and_delegate_negatives(tmp_path):
    """Real loopback uvicorn + real MCP stdio + host exec closed loop + unapproved tool rejection + replay checks."""
    raw_csv, *_ = _sen_tied_csv_and_ref()
    app = create_app(tmp_path)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thr = threading.Thread(target=server.run, daemon=True)
    thr.start()
    try:
        base_url = f"http://127.0.0.1:{port}/api/v1"
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started

        def http(method, path, body=None, token=None, key=None):
            hdr = {}
            if token:
                hdr["Authorization"] = f"Bearer {token}"
            if key:
                hdr["Idempotency-Key"] = key
            data = json.dumps(body).encode("utf-8") if body is not None else None
            if data is not None:
                hdr["Content-Type"] = "application/json"
            req = urllib.request.Request(f"{base_url}{path}", data=data, headers=hdr, method=method)
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        st, init = http("POST", "/spaces/init", {"space_name": "r3-mcp"}, key="init-mcp")
        owner_id = init["owner_id"]
        owner_tok = (tmp_path / "owner.token").read_text("utf-8").strip()
        http("POST", "/research-v3", {"action": "install"}, token=owner_tok, key="inst-mcp")

        boundary = "----ArgoR3McpBoundary"
        mp_body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"sen.csv\"\r\nContent-Type: text/csv\r\n\r\n"
        ).encode("utf-8") + raw_csv + f"\r\n--{boundary}--\r\n".encode("utf-8")
        up_req = urllib.request.Request(
            f"{base_url}/uploads/stage?access_tier=A0&synthetic=true", data=mp_body,
            headers={"Authorization": f"Bearer {owner_tok}", "Idempotency-Key": "up-mcp",
                     "Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST",
        )
        with urllib.request.urlopen(up_req, timeout=15) as resp:
            file_tok = json.loads(resp.read().decode("utf-8"))["file_token"]
        _, ds = http("POST", "/datasets/import", {
            "file_token": file_tok, "name": "小面板", "data_layer": "D1", "access_tier": "A0",
            "synthetic": True, "grain": "panel", "key_spec": {"key_fields": ["firm", "period"]},
            "source_note": "R3 MCP synthetic", "columns_meta": {},
        }, token=owner_tok, key="imp-mcp")
        _, sess = http("POST", "/sessions", {"purpose": "R3 MCP", "bindings": [{"dataset_id": ds["dataset_id"], "snapshot_id": ds["snapshot_id"]}]}, token=owner_tok, key="sess-mcp")
        http("POST", "/grants", {
            "principal_id": owner_id, "session_id": sess["session_id"], "snapshot_id": ds["snapshot_id"],
            "capability": "compute",
            "selector": {"columns": ["firm", "period", "invest", "output_idx"], "key_filters": [], "purpose": "R3 MCP", "destination": "local"},
            "purpose": "R3 MCP", "destination": "local", "expires_at": now(1200),
        }, token=owner_tok, key="gr-mcp")

        req_mcp = {"goal": "仅描述 invest 与 output_idx 的关系，使用 Sen 斜率。", "aux_mode": "external_mcp"}
        _, pv = http("POST", "/r3/preview", req_mcp, token=owner_tok, key="pv-mcp")
        _, ap = http("POST", "/r3/approve", {"request": req_mcp, "expected": pv["expected"]}, token=owner_tok, key="ap-mcp")
        tid = ap["task_id"]
        _stub_r2_complete_sen(app.state.ledger, owner_id, ap["r2_run_id"])

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            _, det = http("GET", f"/r3/tasks/{tid}?after=0", token=owner_tok)
            if det["task"]["nodes"]["aux_route"]["state"] == "waiting_external":
                break
            time.sleep(0.2)
        assert det["task"]["nodes"]["aux_route"]["state"] == "waiting_external"

        _, dlg_a = http("POST", f"/r3/tasks/{tid}/delegations", {
            "label": "MCP-A", "allowed_nodes": ["aux_route"],
            "allowed_actions": ["read", "claim", "submit", "report"], "expires_in_seconds": 600,
        }, token=owner_tok, key="dlg-a")
        _, dlg_b = http("POST", f"/r3/tasks/{tid}/delegations", {
            "label": "MCP-B", "allowed_nodes": ["aux_route"],
            "allowed_actions": ["read", "claim", "submit", "report"], "expires_in_seconds": 600,
        }, token=owner_tok, key="dlg-b")
        tok_a, tok_b = dlg_a["delegate_token"], dlg_b["delegate_token"]

        assert http("GET", f"/r3/delegate/tasks/{tid}", token="bad-token-01234567890123456789")[0] == 401
        assert http("GET", "/r3/delegate/tasks/wrong-task-id", token=tok_a)[0] == 403
        assert http("GET", "/r3", token=tok_a)[0] == 401
        assert http("GET", "/identity", token=tok_a)[0] == 401

        # REAL MCP stdio subprocess submits 'summarize_sen_distribution' -> host MUST execute it!
        product_root = str(Path(__file__).resolve().parents[1])
        mcp_env = {
            **{k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH")},
            "PYTHONPATH": product_root, "ARGOISM_DELEGATE_TOKEN": tok_a, "ARGOISM_R3_MCP": "1",
        }
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(Path(product_root) / "sdk" / "r3_mcp_example.py"),
             "--url", base_url, "--task-id", tid, "--claim", "--tool", "summarize_sen_distribution"],
            env=mcp_env, capture_output=True, text=True, encoding="utf-8", timeout=45,
        )
        assert proc.returncode == 0, proc.stderr + proc.stdout
        mcp_out = json.loads(proc.stdout)
        assert mcp_out["claim"]["status"] == "claimed"
        assert mcp_out["submit"]["status"] == "selected_pending_host_exec"

        # Duplicate claim rejected 409; unapproved tool rejected; late submit rejected 409
        assert http("POST", f"/r3/delegate/tasks/{tid}/claim", {"node": "aux_route"}, token=tok_b, key="dup-b")[0] == 409
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            _, det = http("GET", f"/r3/tasks/{tid}?after=0", token=owner_tok)
            if det["task"]["phase"] != "active":
                break
            time.sleep(0.25)
        assert det["task"]["phase"] in ("complete", "complete_with_warnings")
        assert det["task"]["summary"]["aux_decision"]["decision_kind"] == "external_mcp"
        assert det["task"]["summary"]["aux_execution"]["tool"] == "summarize_sen_distribution"
        assert det["task"]["summary"]["aux_execution"]["status"] == "succeeded"
        assert http("POST", f"/r3/delegate/tasks/{tid}/submit", {"node": "aux_route", "tool": "run_loo_sensitivity"}, token=tok_a, key="late-a")[0] == 409

        rep_sdk = R3Client(base_url, tok_a, tid).report()
        assert rep_sdk["report_type"] == "research_report" and rep_sdk["research_json"]["aux_execution"]["status"] == "succeeded"
        assert http("POST", f"/r3/tasks/{tid}/delegations/{dlg_a['delegate_id']}/revoke", {}, token=owner_tok)[0] == 200
        assert http("GET", f"/r3/delegate/tasks/{tid}", token=tok_a)[0] == 403
    finally:
        server.should_exit = True
        thr.join(5)


def test_r3_r2_group_b_interrupt_reconcile_budget_and_cancel(tmp_path):
    """R3-R2 Group B: interrupt->unknown preserves verified main; reconcile never re-invokes model; budget hard guard; collect-only."""
    from concurrent.futures import ThreadPoolExecutor
    import pytest
    from argoism import r3_aux_tools
    from argoism.core import Problem, digest as _dig

    raw_csv, *_ = _sen_tied_csv_and_ref()
    req_qwen = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。", "aux_mode": "qwen_local", "allow_rule_fallback": True}

    def _setup_sen(c, h, own):
        _install_upstream(c, h)
        ds = _upload_csv_dataset(c, h, "小面板", "sen.csv", raw_csv, ["firm", "period"])
        _create_compute_session(c, h, own, ds["dataset_id"], ds["snapshot_id"], ["firm", "period", "invest", "output_idx"], [])

    # 1) Exact faults.py interrupt -> reopen -> unresolved reconcile (0 second call!) -> cancel from needs_reconcile
    calls = []
    hit = threading.Event()

    def _kill(*_a, **_kw):
        calls.append("attempt1_interrupted")
        hit.set()
        raise SystemExit()

    def _observe(*_a, **_kw):
        calls.append("attempt2_called")
        raise RuntimeError("must_never_reenter_model")

    with _init_space(tmp_path, "r3-r2-b1") as (inst, app, c, h, own):
        _setup_sen(c, h, own)
        pv = c.post("/api/v1/r3/preview", headers=h, json=req_qwen).json()
        assert pv["status"] == "preview"
        with patch.object(r3_local_model, "select_aux_tool", side_effect=_kill):
            ap = _post(c, h, "/api/v1/r3/approve", {"request": req_qwen, "expected": pv["expected"]}).json()
            tid, r2_id = ap["task_id"], ap["r2_run_id"]
            assert hit.wait(25), "model double was not entered"
            r2_att_before = len(c.get(f"/api/v1/research-v3/{r2_id}", headers=h).json()["state"]["attempts"])

    with patch.object(r3_local_model, "select_aux_tool", side_effect=_observe), _init_space_reopen(inst) as (c2, h2):
        stopped = _wait_r3(c2, h2, tid, timeout=15)
        t_st = stopped["task"]
        assert t_st["phase"] == "needs_reconcile"
        assert [(a["tool"], a["attempt_no"], a["state"]) for a in stopped["attempts"]] == [("select:qwen_local", 1, "unknown")]
        assert t_st["budget"]["model_calls_used"] == 1 and t_st["budget"]["model_calls_limit"] == 1
        # Verified Sen main result MUST be preserved separately from unknown aux & incomplete overall!
        sm = t_st["summary"]
        assert sm["main_status"] == "verified" and sm["reportable"] is True
        assert math.isclose(sm["sen_slope"], 2.375, abs_tol=1e-9)
        assert sm["aux_status"] == "unknown" and sm["overall_complete"] is False and sm["needs_reconcile"] is True

        # Repeated + concurrent reconcile without receipt MUST remain unresolved & NEVER re-enter model!
        def _rec(k):
            return c2.post(f"/api/v1/r3/tasks/{tid}/control", json={"action": "reconcile"},
                           headers={**h2, "Idempotency-Key": k}).json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            rr1, rr2 = list(pool.map(_rec, ["rec-1", "rec-2"]))
        for rr in (rr1, rr2):
            assert rr["phase"] == "needs_reconcile" and rr["status"] == "unresolved" and rr["reconciled"] is False
        time.sleep(0.8)
        after = c2.get(f"/api/v1/r3/tasks/{tid}", headers=h2).json()
        assert after["task"]["phase"] == "needs_reconcile"
        assert calls == ["attempt1_interrupted"]
        assert [(a["tool"], a["attempt_no"], a["state"]) for a in after["attempts"]] == [("select:qwen_local", 1, "unknown")]
        assert after["task"]["budget"]["model_calls_used"] == 1
        assert len(c2.get(f"/api/v1/research-v3/{r2_id}", headers=h2).json()["state"]["attempts"]) == r2_att_before

        # Cancel MUST work from needs_reconcile and retain verified main_status!
        rc_res = _post(c2, h2, f"/api/v1/r3/tasks/{tid}/control", {"action": "cancel"}).json()
        assert rc_res["phase"] == "cancelled"
        cancelled = c2.get(f"/api/v1/r3/tasks/{tid}", headers=h2).json()
        assert cancelled["task"]["summary"]["main_status"] == "verified"
        assert cancelled["task"]["summary"]["reportable"] is False

    # 2) Budget 1/1 exhausted with KNOWN failed prior model attempt -> NEVER enters select_aux_tool; pure rule_fallback runs separately!
    calls_fb = []
    with _init_space(tmp_path, "r3-r2-b2") as (_inst, app, c, h, own):
        _setup_sen(c, h, own)
        pv = c.post("/api/v1/r3/preview", headers=h, json=req_qwen).json()

        def _fail_once(*_a, **_kw):
            calls_fb.append("call1")
            raise RuntimeError("sim_once_fail")

        with patch.object(r3_local_model, "select_aux_tool", side_effect=_fail_once):
            ap = _post(c, h, "/api/v1/r3/approve", {"request": req_qwen, "expected": pv["expected"]}).json()
            tid_fb = ap["task_id"]
            end_fb = _wait_r3(c, h, tid_fb, timeout=25)
            assert end_fb["task"]["phase"] == "complete_with_warnings"
            assert calls_fb == ["call1"]
            assert end_fb["task"]["summary"]["main_status"] == "verified"
            assert end_fb["task"]["summary"]["reportable"] is True
            # Now force node back to 'waiting' while budget is 1/1 -> step_task MUST NOT call select_aux_tool again!
            with app.state.ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, own))
                rec = s.latest(rc.TASK_KIND, tid_fb)
                tb = dict(rec["body"], phase="active")
                tb["nodes"] = dict(tb["nodes"])
                tb["nodes"]["aux_route"] = dict(tb["nodes"]["aux_route"], state="waiting")
                s.append(rc.TASK_KIND, tb, stream=tid_fb, previous=rec["id"])
                # Also assert reserve_attempt rejects duplicate action_key!
                with pytest.raises(Problem) as dup_err:
                    rc.reserve_attempt(s, tid_fb, "aux_route", "select:qwen_local", attempt_no=1,
                                       input_digest=end_fb["attempts"][0]["input_digest"])
                assert dup_err.value.status == 409

            with patch.object(r3_local_model, "select_aux_tool", side_effect=_observe):
                coord.step_task(app.state.ledger, own, tid_fb, threading.Event())
            post_fb = c.get(f"/api/v1/r3/tasks/{tid_fb}", headers=h).json()
            assert calls_fb == ["call1"]  # model NEVER re-entered!
            assert post_fb["task"]["summary"]["aux_decision"]["decision_kind"] == "rule_fallback"
            assert any(a["tool"] == "select:rule_fallback" and a["state"] == "succeeded" for a in post_fb["attempts"])

    # 3) Collect-only reconcile path when a matching verified receipt IS persisted!
    calls_col = []
    with _init_space(tmp_path, "r3-r2-b3") as (inst, app, c, h, own):
        _setup_sen(c, h, own)
        pv = c.post("/api/v1/r3/preview", headers=h, json=req_qwen).json()
        with patch.object(r3_local_model, "select_aux_tool", side_effect=_kill):
            ap = _post(c, h, "/api/v1/r3/approve", {"request": req_qwen, "expected": pv["expected"]}).json()
            tid_col = ap["task_id"]
            # Wait until Sen finished & model attempt reserved
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                d = c.get(f"/api/v1/r3/tasks/{tid_col}", headers=h).json()
                if any(a["tool"] == "select:qwen_local" for a in d["attempts"]):
                    break
                time.sleep(0.05)
            att = next(a for a in d["attempts"] if a["tool"] == "select:qwen_local")
            brief = coord._build_observation_brief(d["plan"], d["task"])
            sel_payload = dict(
                decision_kind="model_assisted", source="local_qwen", selected_tool="audit_sen_pair_coverage",
                available=rc.aux_menu_for("sen"), input_brief=brief, fallback_reason=None,
                model_lock=None, start=now(), end=now(),
                receipt_hash=_dig({"selected": "audit_sen_pair_coverage", "brief": brief, "source": "local_qwen"}),
            )
            with app.state.ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, own))
                rc.record_receipt(
                    s, tid_col, "aux_route", "select:qwen_local",
                    attempt_id=att["id"], input_digest=att["input_digest"],
                    output_digest=_dig("audit_sen_pair_coverage"), receipt_hash=sel_payload["receipt_hash"],
                    payload=sel_payload, receipt_type="aux_selection",
                )

    with patch.object(r3_local_model, "select_aux_tool", side_effect=lambda *_a, **_kw: calls_col.append("bad")), _init_space_reopen(inst) as (c3, h3):
        st_rec = _wait_r3(c3, h3, tid_col, timeout=15)
        assert st_rec["task"]["phase"] == "needs_reconcile"
        r_col = _post(c3, h3, f"/api/v1/r3/tasks/{tid_col}/control", {"action": "reconcile"}).json()
        assert r_col["status"] == "collected" and r_col["reconciled"] is True and r_col["collected_count"] == 1
        end_col = _wait_r3(c3, h3, tid_col, timeout=20)
        assert end_col["task"]["phase"] in ("complete", "complete_with_warnings")
        assert calls_col == []  # ZERO model re-entry!
        assert end_col["task"]["summary"]["aux_execution"]["status"] == "succeeded"
        assert end_col["task"]["summary"]["aux_execution"]["tool"] == "audit_sen_pair_coverage"

    # 4) Expiry priority over reconcile
    with _init_space(tmp_path, "r3-r2-b4") as (inst, app, c, h, own):
        _setup_sen(c, h, own)
        pv = c.post("/api/v1/r3/preview", headers=h, json=req_qwen).json()
        ap = _post(c, h, "/api/v1/r3/approve", {"request": req_qwen, "expected": pv["expected"]}).json()
        tid_ex = ap["task_id"]
        _post(c, h, f"/api/v1/r3/tasks/{tid_ex}/control", {"action": "pause"})
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, own))
            rc.reserve_attempt(s, tid_ex, "sensitivity_loo", "loo.twfe.v1", attempt_no=1, input_digest="ab" * 32)
            rec = s.latest(rc.TASK_KIND, tid_ex)
            tb = dict(rec["body"], budget=dict(rec["body"]["budget"], expires_at="2000-01-01T00:00:00+00:00"))
            s.append(rc.TASK_KIND, tb, stream=tid_ex, previous=rec["id"])
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, own))
            rec = s.latest(rc.TASK_KIND, tid_ex)
            tb = dict(rec["body"], phase="needs_reconcile")
            s.append(rc.TASK_KIND, tb, stream=tid_ex, previous=rec["id"])
        assert _post(c, h, f"/api/v1/r3/tasks/{tid_ex}/control", {"action": "reconcile"}).status_code == 403


def test_r3_r2_group_c_corrupt_aux_receipt_real_sen(tmp_path):
    """Real Python Sen + corrupt aux receipt_hash='0'*64 MUST fail aux, exclude ev_aux_exec, and keep main result!"""
    from argoism import r3_aux_tools

    raw_csv, *_ = _sen_tied_csv_and_ref()
    real_exec = r3_aux_tools.execute_aux_tool
    seen_orig = {}

    def _corrupt(*args, **kwargs):
        r = real_exec(*args, **kwargs)
        seen_orig["hash"] = r["receipt_hash"]
        return dict(r, receipt_hash="0" * 64)

    with _init_space(tmp_path, "r3-r2-c1") as (_inst, _app, c, h, own):
        _install_upstream(c, h)
        ds = _upload_csv_dataset(c, h, "小面板", "sen.csv", raw_csv, ["firm", "period"])
        _create_compute_session(c, h, own, ds["dataset_id"], ds["snapshot_id"], ["firm", "period", "invest", "output_idx"], [])
        req = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。", "aux_mode": "builtin"}
        pv = c.post("/api/v1/r3/preview", headers=h, json=req).json()

        with patch.object(r3_aux_tools, "execute_aux_tool", side_effect=_corrupt):
            tid = _post(c, h, "/api/v1/r3/approve", {"request": req, "expected": pv["expected"]}).json()["task_id"]
            end = _wait_r3(c, h, tid, timeout=40)

        t = end["task"]
        sm = t["summary"]
        assert t["phase"] == "complete_with_warnings"
        assert sm["main_status"] == "verified" and sm["reportable"] is True
        assert math.isclose(sm["sen_slope"], 2.375, abs_tol=1e-9)
        assert sm["aux_status"] == "failed"
        assert t["aux_execution"] is None and sm["aux_execution"] is None
        assert sm["aux_verification_error"]
        assert t["nodes"]["aux_route"]["state"] == "failed"
        exec_att = next(a for a in end["attempts"] if a["tool"] == "exec:audit_sen_pair_coverage")
        assert exec_att["state"] == "failed" and exec_att["receipt_hash"] is None

        # Report, evidence_index, ZIP bundle, and delegate view MUST agree strictly!
        rep = end["report"]
        assert rep["report_type"] == "research_report"
        assert "ev_aux_exec" not in {e["id"] for e in rep["evidence_index"]["entries"]}
        assert "0" * 64 not in json.dumps(rep["evidence_index"])
        assert rep["research_json"]["aux_execution"] is None
        assert rep["research_json"]["aux_verification_error"] == sm["aux_verification_error"]

        zb = c.get(f"/api/v1/r3/tasks/{tid}/bundle", headers=h)
        assert zb.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zb.content)) as zf:
            ev_idx = json.loads(zf.read("evidence-index.json").decode("utf-8"))
            assert "ev_aux_exec" not in {e["id"] for e in ev_idx["entries"]}
            assert "0" * 64 not in zf.read("evidence-index.json").decode("utf-8")

        dlg = _post(c, h, f"/api/v1/r3/tasks/{tid}/delegations", {
            "label": "check", "allowed_nodes": ["aux_route"], "allowed_actions": ["read", "report"], "expires_in_seconds": 600,
        }).json()
        d_rep = c.get(f"/api/v1/r3/delegate/tasks/{tid}/report", headers={"Authorization": f"Bearer {dlg['delegate_token']}"}).json()
        assert d_rep["research_json"]["aux_execution"] is None
        assert d_rep["research_json"]["aux_verification_error"] == sm["aux_verification_error"]
        assert "ev_aux_exec" not in {e["id"] for e in d_rep["evidence_index"]["entries"]}
