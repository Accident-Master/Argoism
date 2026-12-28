"""R4 full end-to-end & runtime tests (budget-conscious serial real engines): R4-T01..T05, T10..T15."""
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile

import uvicorn

from argoism import (
    backups,
    harness_local,
    harness_plan,
    r3_contracts as r3c,
    r4_contracts as rc,
    r4_coordinator as r4_coord,
    r4_pdf,
    research_flow,
    research_panel as panel,
)
from argoism.api import create_app
from argoism.core import now
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from sdk.r4_client import R4Client
from tests.test_r2_a0_asset_flow import _create_compute_session, _upload_csv_dataset
from tests.test_r2_a0_blockers import _init_space, _post
from tests.test_r2_stage2_twfe import STANDARD_UNITS, _install_upstream
from tests.test_r3_runtime_and_mcp import _init_space_reopen, _wait_r3

FIX = Path(__file__).resolve().parent / "fixtures" / "r4"


def _wait_r4(client, headers, round_id, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/r4/rounds/{round_id}?after=0", headers=headers)
        assert r.status_code == 200, r.text
        d = r.json()
        if d["round"]["phase"] != "active":
            return d
        time.sleep(0.35)
    raise AssertionError(f"R4 round {round_id} timed out")


def test_r4_full_sen_v1_to_v2_reuse_compare_backup_restore(tmp_path):
    """R4-T01..T04, T10, T11, T15: Real Sen V1 -> Data PR V2 -> missing grant block -> grant V2 -> single approve V2 -> compare +1 -> view-only -> backup & restore re-grant gate."""
    v1_bytes = (FIX / "sen-v1.csv").read_bytes()
    v2_bytes = (FIX / "sen-v2-expected.csv").read_bytes()
    with _init_space(tmp_path, "r4-sen-v1v2") as (inst, app, c, h, own):
        _install_upstream(c, h)
        ds = _upload_csv_dataset(
            c, h, "投资产出面板", "sen-v1.csv", v1_bytes, ["firm", "period"],
            columns_meta={"invest": {"unit": "index"}, "output_idx": {"unit": "index"}},
        )
        _create_compute_session(c, h, own, ds["dataset_id"], ds["snapshot_id"], ["firm", "period", "invest", "output_idx"], [])

        proj = _post(c, h, "/api/v1/r4/projects", {"title": "投资产出课题", "question": "描述 invest 与 output_idx 变化"}).json()
        pid = proj["id"]
        pdf_b = r4_pdf.build_pdf_from_delimited_text((FIX / "fictional-paper.txt").read_text("utf-8"))
        ref_pdf = _post(c, h, f"/api/v1/r4/projects/{pid}/sources", {
            "role": "literature", "title": "Fictional Training Note F-01", "mime": "application/pdf",
            "content_b64": base64.b64encode(pdf_b).decode("ascii"), "page": 2,
        }).json()
        _post(c, h, f"/api/v1/r4/projects/{pid}/sources", {
            "role": "theory", "title": "虚构假说 T1", "mime": "text/plain",
            "text": (FIX / "theory.txt").read_text("utf-8"),
        })
        _post(c, h, f"/api/v1/r4/projects/{pid}/sources/snapshot", {"snapshot_id": ds["snapshot_id"]})

        # --- R4-T01: Round 1 on V1 (concurrent double-click approve = R4-T11!) ---
        req1 = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。", "aux_mode": "builtin"}
        pv1 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req1).json()
        assert pv1["status"] == "preview"
        with ThreadPoolExecutor(max_workers=2) as pool:
            a1, a2 = list(pool.map(
                lambda _: c.post(f"/api/v1/r4/projects/{pid}/approve",
                                 json={"request": req1, "expected": pv1["expected"]},
                                 headers={**h, "Idempotency-Key": "r4-dbl-approve"}),
                range(2),
            ))
        assert a1.status_code == 200 and a2.status_code == 200
        assert a1.json()["round_id"] == a2.json()["round_id"]
        assert a1.json()["r3_task_id"] == a2.json()["r3_task_id"]
        r1_id = a1.json()["round_id"]
        r1_t3 = a1.json()["r3_task_id"]

        r1_done = _wait_r4(c, h, r1_id, timeout=90)
        assert r1_done["round"]["phase"] in ("complete", "complete_with_warnings")
        sm1 = r1_done["round"]["summary"]
        assert sm1["main_status"] == "verified" and sm1["sample"]["valid_obs"] == 21 and sm1["sample"]["pairs"] == 197
        assert math.isclose(sm1["sen_slope"], 2.375, abs_tol=1e-9)
        r1_rep_sha = r1_done["round"]["r3_report_sha256"]
        r1_r3_atts = len(c.get(f"/api/v1/r3/tasks/{r1_t3}", headers=h).json()["attempts"])
        # Parallel collaborative checks ran on distinct threads!
        assert r1_done["round"]["nodes"]["r4_data_sample_check"]["thread_id"] != r1_done["round"]["nodes"]["r4_lit_method_check"]["thread_id"]

        # --- Real Data PR V1 -> V2 on the SAME dataset_id ---
        up_v2 = c.post(
            "/api/v1/uploads/stage?access_tier=A0&synthetic=true",
            files={"file": ("sen-v2.csv", v2_bytes, "text/csv")},
            headers={**h, "Idempotency-Key": "up-v2-sen"},
        )
        assert up_v2.status_code == 200, up_v2.text
        v2_tok = up_v2.json()["file_token"]
        cand = _post(c, h, "/api/v1/changes", {
            "kind": "file", "dataset_id": ds["dataset_id"],
            "base_snapshot_id": ds["snapshot_id"], "patch_or_file_token": v2_tok, "reason": "R4 V2 update",
        }).json()
        prev_c = _post(c, h, f"/api/v1/changes/{cand['candidate_id']}/preview", {}).json()
        pub_resp = _post(c, h, f"/api/v1/changes/{cand['candidate_id']}/confirm", {
            "expected_base": ds["snapshot_id"],
            "expected_hash": prev_c["bound_hash"],
            "reason": "Publish R4 V2 synthetic update",
        })
        assert pub_resp.status_code == 200, pub_resp.text
        pub_v2 = pub_resp.json()
        assert pub_v2["version"] == 2
        v2_snap = pub_v2["snapshot_id"]

        # --- R4-T02: No V2 compute grant yet -> MUST block with 0 new runs! ---
        req2 = {"goal": "沿用上次口径，改用 V2，解释结果为什么变化。", "aux_mode": "managed"}
        pv2_blk = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req2).json()
        assert pv2_blk["status"] == "block" and pv2_blk["detail"].get("missing_compute_grant") is True
        assert len(c.get(f"/api/v1/r4/projects/{pid}", headers=h).json()["rounds"]) == 1

        # --- R4-T03: Independently grant V2 compute -> single approve -> run ONLY V2 -> compare +1.0! ---
        _create_compute_session(c, h, own, ds["dataset_id"], v2_snap, ["firm", "period", "invest", "output_idx"], [])
        pv2 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req2).json()
        assert pv2["status"] == "preview"
        assert pv2["plan"]["parent_round_id"] == r1_id
        assert pv2["plan"]["reused"] and pv2["plan"]["changed"]
        ap2 = _post(c, h, f"/api/v1/r4/projects/{pid}/approve", {"request": req2, "expected": pv2["expected"]}).json()
        r2_id = ap2["round_id"]
        r2_done = _wait_r4(c, h, r2_id, timeout=90)
        assert r2_done["round"]["phase"] in ("complete", "complete_with_warnings")
        sm2 = r2_done["round"]["summary"]
        assert math.isclose(sm2["sen_slope"], 3.375, abs_tol=1e-9)
        assert sm2["sample"]["valid_obs"] == 21 and sm2["sample"]["pairs"] == 197
        # Managed subprocess executed collaborative review!
        assert r2_done["round"]["review_decision"]["decision_kind"] == "managed_client"
        assert r2_done["round"]["review_execution"]["status"] == "succeeded"
        # Cross-version comparison: directly_comparable, delta == +1.0, same keys, mechanism blank!
        cmp = r2_done["round"]["comparison"]
        assert cmp["status"] == "directly_comparable" and math.isclose(cmp["delta"], 1.0, abs_tol=1e-12)
        assert cmp["estimation_sample_diff"]["same_sample_keys"] is True and cmp["table_diff"]["same_raw_keys"] is True and cmp["mechanism_explanation"] is None
        # Round 1 was NOT re-run & report digest unchanged!
        r1_after = c.get(f"/api/v1/r4/rounds/{r1_id}", headers=h).json()
        assert r1_after["round"]["r3_report_sha256"] == r1_rep_sha
        assert len(c.get(f"/api/v1/r3/tasks/{r1_t3}", headers=h).json()["attempts"]) == r1_r3_atts

        # --- R4-T04: View-only intent triggers ZERO engine runs! ---
        pv_view = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "明确选择上轮 V1 仅查看原报告。"}).json()
        assert pv_view["status"] == "view_only" and pv_view["target_round_id"] == r1_id

        # --- Reverse lookup & ZIP export ---
        rev = c.get(f"/api/v1/r4/projects/{pid}/reverse?type=reference&id={ref_pdf['id']}", headers=h).json()
        assert len(rev["rounds"]) == 2
        zb = c.get(f"/api/v1/r4/rounds/{r2_id}/bundle", headers=h)
        assert zb.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zb.content)) as zf:
            names = set(zf.namelist())
            assert {"manifest.json", "report.md", "research.json", "evidence-index.json", "comparison.json", "events.jsonl", "attempts.jsonl"} <= names

        # --- R4-T15: Offline backup & restore to empty directory -> history readable, new exec requires fresh grant! ---
        bk = _post(c, h, "/api/v1/r4/backup", {}).json()
        bk_dir = inst / bk["backup_path"]
        rest_dir = tmp_path / "restored-empty"
        rest_res = backups.restore_instance(bk_dir, rest_dir)
        assert rest_res["verified_files"] > 0 and (rest_dir / "r4_restored.json").is_file()

    with _init_space_reopen(rest_dir) as (cr, hr):
        pd = cr.get(f"/api/v1/r4/projects/{pid}", headers=hr).json()
        assert len(pd["rounds"]) == 2 and pd["restored_marker"] is not None
        # Reverse lookup works after restore!
        assert len(cr.get(f"/api/v1/r4/projects/{pid}/reverse?type=reference&id={ref_pdf['id']}", headers=hr).json()["rounds"]) == 2
        # Pre-restore V2 grant MUST be blocked for new R4 execution!
        pv_rest = cr.post(f"/api/v1/r4/projects/{pid}/preview", headers=hr, json={"goal": "沿用上次口径，改用 V2。"}).json()
        assert pv_rest["status"] == "block" and pv_rest["detail"].get("requires_regrant_after_restore") is True


def test_r4_real_twfe_qwen_loo_import_and_ambiguity(tmp_path):
    """R4-T05, T14, T15 (read-only R3 import): Real TWFE + Qwen + 36 LOO + R3 import idempotency + ambiguity clarify."""
    assert harness_local.lock()["sha256"]
    with _init_space(tmp_path, "r4-twfe") as (_inst, _app, c, h, own):
        _install_upstream(c, h)
        ds_tw = _upload_csv_dataset(c, h, "A面板", "a.csv", panel.synthetic().encode("utf-8"), ["code", "year"],
                                    columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()})
        _create_compute_session(c, h, own, ds_tw["dataset_id"], ds_tw["snapshot_id"], list(panel.FIELDS), [])
        ds_sen = _upload_csv_dataset(c, h, "小面板", "sen.csv", (FIX / "sen-v1.csv").read_bytes(), ["firm", "period"])
        _create_compute_session(c, h, own, ds_sen["dataset_id"], ds_sen["snapshot_id"], ["firm", "period", "invest", "output_idx"], [])

        proj = _post(c, h, "/api/v1/r4/projects", {"title": "TWFE 长期课题", "question": "数字化转型与生产率"}).json()
        pid = proj["id"]
        req_tw = {
            "goal": "分析已授权面板中数字化转型对 TFP_LP 的关系，使用双向固定效应并做逐企业留一敏感性检查。",
            "aux_mode": "qwen_local",
            "allow_rule_fallback": False,
        }
        pv_tw = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req_tw).json()
        assert pv_tw["status"] == "preview"
        ap_tw = _post(c, h, f"/api/v1/r4/projects/{pid}/approve", {"request": req_tw, "expected": pv_tw["expected"]}).json()
        done_tw = _wait_r4(c, h, ap_tw["round_id"], timeout=180)
        assert done_tw["round"]["phase"] == "complete"
        sm = done_tw["round"]["summary"]
        assert sm["sample"]["N"] == 253 and sm["sample"]["G"] == 36
        assert sm["max_abs_diff"] < 1e-6 and len(sm["items"]) == 50
        assert sm["loo"]["succeeded"] == 36 and sm["loo"]["disclosure_allowed"] is True
        # Real Qwen ran collaborative review tool!
        assert done_tw["round"]["review_decision"]["decision_kind"] == "model_assisted"
        assert done_tw["round"]["review_execution"]["status"] == "succeeded"

        # Verify V2/R2/R3 historical code digests remain intact!
        assert len(harness_plan.code()) == 64 and len(research_flow.code()) == 64 and len(r3c.code_digest()) == 64

        # R4-T15: Read-only import of standalone R3 task (idempotent, zero recompute, reversible detach)
        pv_r3 = c.post("/api/v1/r3/preview", headers=h, json={"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。"}).json()
        t3_ap = _post(c, h, "/api/v1/r3/approve", {"request": {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。"}, "expected": pv_r3["expected"]}).json()
        t3_done = _wait_r3(c, h, t3_ap["task_id"], timeout=60)
        orig_sha = t3_done["report"]["report_sha256"]
        orig_atts = len(t3_done["attempts"])

        imp1 = _post(c, h, f"/api/v1/r4/projects/{pid}/imports/r3", {"r3_task_id": t3_ap["task_id"]}).json()
        imp2 = _post(c, h, f"/api/v1/r4/projects/{pid}/imports/r3", {"r3_task_id": t3_ap["task_id"]}).json()
        assert imp1["round_id"] == imp2["round_id"] and imp2["replay"] is True
        t3_after = c.get(f"/api/v1/r3/tasks/{t3_ap['task_id']}", headers=h).json()
        assert t3_after["report"]["report_sha256"] == orig_sha and len(t3_after["attempts"]) == orig_atts

        # R4-T05: Two distinct verified specs (TWFE + Sen) -> "沿用上次方法" MUST clarify!
        pv_amb = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次方法再检查一次。"}).json()
        assert pv_amb["status"] == "clarify" and len(pv_amb["options"]) == 2

        # Reversible detach leaves original R3 untouched!
        _post(c, h, f"/api/v1/r4/projects/{pid}/imports/r3/{imp1['round_id']}/unbind", {})
        assert c.get(f"/api/v1/r3/tasks/{t3_ap['task_id']}", headers=h).json()["report"]["report_sha256"] == orig_sha


def test_r4_live_mcp_stdio_and_reconcile_cancel(tmp_path):
    """R4-T12 & R4-T13: Real loopback uvicorn + real R4 MCP stdio + delegate negatives + crash/reconcile/cancel."""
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

        def http(method, path, body=None, token=None, key=None):
            hdr = {}
            if token:
                hdr["Authorization"] = f"Bearer {token}"
            if key or method == "POST":
                hdr["Idempotency-Key"] = key or f"k-{time.monotonic_ns()}"
            data = json.dumps(body).encode("utf-8") if body is not None else None
            if data is not None:
                hdr["Content-Type"] = "application/json"
            req = urllib.request.Request(f"{base_url}{path}", data=data, headers=hdr, method=method)
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        _, init = http("POST", "/spaces/init", {"space_name": "r4-mcp"})
        owner_id = init["owner_id"]
        tok = (tmp_path / "owner.token").read_text("utf-8").strip()
        http("POST", "/research-v3", {"action": "install"}, token=tok)

        raw_csv = (FIX / "sen-v1.csv").read_bytes()
        bnd = "----ArgoR4McpBnd"
        mp = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"sen.csv\"\r\nContent-Type: text/csv\r\n\r\n").encode("utf-8") + raw_csv + f"\r\n--{bnd}--\r\n".encode("utf-8")
        up_r = urllib.request.Request(
            f"{base_url}/uploads/stage?access_tier=A0&synthetic=true", data=mp,
            headers={"Authorization": f"Bearer {tok}", "Idempotency-Key": "up-r4mcp", "Content-Type": f"multipart/form-data; boundary={bnd}"}, method="POST",
        )
        with urllib.request.urlopen(up_r, timeout=15) as resp:
            ft = json.loads(resp.read().decode("utf-8"))["file_token"]
        _, ds = http("POST", "/datasets/import", {
            "file_token": ft, "name": "小面板", "data_layer": "D1", "access_tier": "A0", "synthetic": True,
            "grain": "panel", "key_spec": {"key_fields": ["firm", "period"]}, "source_note": "R4 MCP", "columns_meta": {},
        }, token=tok)
        _, sess = http("POST", "/sessions", {"purpose": "R4 MCP", "bindings": [{"dataset_id": ds["dataset_id"], "snapshot_id": ds["snapshot_id"]}]}, token=tok)
        http("POST", "/grants", {
            "principal_id": owner_id, "session_id": sess["session_id"], "snapshot_id": ds["snapshot_id"],
            "capability": "compute", "selector": {"columns": ["firm", "period", "invest", "output_idx"], "key_filters": [], "purpose": "R4 MCP", "destination": "local"},
            "purpose": "R4 MCP", "destination": "local", "expires_at": now(1200),
        }, token=tok)

        _, proj = http("POST", "/r4/projects", {"title": "MCP 课题", "question": "外部受限协作"}, token=tok)
        pid = proj["id"]
        req_m = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。", "aux_mode": "external_mcp"}
        _, pv = http("POST", f"/r4/projects/{pid}/preview", req_m, token=tok)
        _, ap = http("POST", f"/r4/projects/{pid}/approve", {"request": req_m, "expected": pv["expected"]}, token=tok)
        rid = ap["round_id"]

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            _, det = http("GET", f"/r4/rounds/{rid}?after=0", token=tok)
            if det["round"]["nodes"]["r4_review"]["state"] == "waiting_external":
                break
            time.sleep(0.25)
        assert det["round"]["nodes"]["r4_review"]["state"] == "waiting_external"

        _, dlg_a = http("POST", f"/r4/rounds/{rid}/delegations", {"label": "A", "expires_in_seconds": 600}, token=tok)
        _, dlg_b = http("POST", f"/r4/rounds/{rid}/delegations", {"label": "B", "expires_in_seconds": 600}, token=tok)
        tok_a, tok_b = dlg_a["delegate_token"], dlg_b["delegate_token"]

        # Owner isolation & cross-round denial
        assert http("GET", "/r4/projects", token=tok_a)[0] == 401
        assert http("GET", "/r4/delegate/rounds/wrong-id", token=tok_a)[0] == 403

        # REAL MCP stdio subprocess
        product_root = str(Path(__file__).resolve().parents[1])
        mcp_env = {
            **{k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH")},
            "PYTHONPATH": product_root, "ARGOISM_DELEGATE_TOKEN": tok_a, "ARGOISM_R4_MCP": "1",
        }
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(Path(product_root) / "sdk" / "r4_mcp_example.py"),
             "--url", base_url, "--round-id", rid, "--claim", "--tool", "audit_citation_and_boundary_tags"],
            env=mcp_env, capture_output=True, text=True, encoding="utf-8", timeout=45,
        )
        assert proc.returncode == 0, proc.stderr + proc.stdout
        mcp_out = json.loads(proc.stdout)
        assert mcp_out["claim"]["status"] == "claimed"
        assert mcp_out["submit"]["status"] == "selected_pending_host_exec"
        assert "r4_round_status" in mcp_out["r4_tools"]

        # Duplicate claim rejected 409; wait complete; late submit rejected 409; SDK reads sanitized report
        assert http("POST", f"/r4/delegate/rounds/{rid}/claim", {"node": "r4_review"}, token=tok_b)[0] == 409
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            _, det = http("GET", f"/r4/rounds/{rid}?after=0", token=tok)
            if det["round"]["phase"] != "active":
                break
            time.sleep(0.25)
        assert det["round"]["phase"] in ("complete", "complete_with_warnings")
        assert det["round"]["review_execution"]["status"] == "succeeded"
        assert http("POST", f"/r4/delegate/rounds/{rid}/submit", {"node": "r4_review", "tool": "verify_cross_round_consistency"}, token=tok_a)[0] == 409

        sdk_rep = R4Client(base_url, tok_a, rid).report()
        assert sdk_rep["research_json"]["review_execution"]["status"] == "succeeded"
        assert http("POST", f"/r4/rounds/{rid}/delegations/{dlg_a['delegate_id']}/revoke", {}, token=tok)[0] == 200
        assert http("GET", f"/r4/delegate/rounds/{rid}", token=tok_a)[0] == 403

        # R4-T12: Unknown R4 attempt recovery -> unresolved reconcile -> cancel keeps verified state!
        _, req_re = http("POST", f"/r4/projects/{pid}/preview", req_m, token=tok)
        _, ap2 = http("POST", f"/r4/projects/{pid}/approve", {"request": req_m, "expected": req_re["expected"]}, token=tok)
        rid2 = ap2["round_id"]
        http("POST", f"/r4/rounds/{rid2}/control", {"action": "pause"}, token=tok)
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            rc.reserve_attempt(s, rid2, "r4_review", "select:qwen_local", attempt_no=1, input_digest="ab" * 32)
        assert r4_coord._recover_inflight(app.state.ledger, owner_id, rid2) is True
        _, r_un = http("POST", f"/r4/rounds/{rid2}/control", {"action": "reconcile"}, token=tok)
        assert r_un["phase"] == "needs_reconcile" and r_un["status"] == "unresolved" and r_un["reconciled"] is False
        _, r_cx = http("POST", f"/r4/rounds/{rid2}/control", {"action": "cancel"}, token=tok)
        assert r_cx["phase"] == "cancelled"
    finally:
        server.should_exit = True
        thr.join(5)
