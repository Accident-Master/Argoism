import asyncio
import csv
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

import mcp
import psutil
import pytest

from argoism.core import Ledger, now
from a2_support import PURPOSE, delegation, grant, prepare_body, selector, session, setup_delegate
from conftest import start
from support import CSV, call, dataset, fixture, import_request, ok, stage_file

CENSUS = "https://www.census.gov/newsroom/press-releases/2021/2020-census-apportionment-results.html"


async def stdio(service, token, operations):
    params = mcp.StdioServerParameters(command=sys.executable,
        args=["-m", "argoism.mcp_server", "--url", service.base], env={"ARGOISM_DELEGATE_TOKEN": token})
    async with mcp.Client(params, read_timeout_seconds=45) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        outcomes = []
        for name, args, allowed in operations:
            assert name in names
            reply = await client.call_tool(name, args)
            assert (not reply.is_error) == allowed, reply
            value = reply.structured_content
            if allowed and value is None:
                value = json.loads(reply.content[0].text)
            outcomes.append(value)
    return names, outcomes


def test_delegate_and_profile(service):
    service.init()
    original = dataset(service)
    active, delegate, compute = setup_delegate(service, original, "C01")
    token = delegate["delegate_token"]
    put_script(service, active)
    cp = freeze(service, active, token=token)
    compute_view = call(service, "/inputs/prepare", compute, token=token, key="compute-view")
    assert compute_view["capability"] == "compute" and compute_view["row_count"] == 2
    assert service.request("GET", f"/inputs/{compute_view['view_ref']}/download", token=token).status_code == 403
    legacy_file = service.root / "views" / (compute_view["view_ref"] + ".csv")
    assert not legacy_file.exists()
    legacy_file.parent.mkdir(exist_ok=True)
    legacy_file.write_bytes(b"city_id,year,gdp\nC01,2020,100\nC01,2021,110\n")
    assert service.request("GET", f"/inputs/{compute_view['view_ref']}/download", token=token).status_code == 403
    legacy_file.unlink()
    body = run_payload(service, active, cp, compute, token=token, key="compute-run")
    _, values = asyncio.run(stdio(service, token, [
        ("dataset_prepare_input", {**compute, "idempotency_key": "compute-view"}, True),
        ("run_submit", body, True),
    ]))
    assert values[0] == compute_view and "csv" not in values[0]
    assert completed(service, values[1], token=token)["result"] == {"count": 2, "sum": 210}
    assert call(service, "/runs", body, token=token)["run_id"] == values[1]["run_id"]
    path = service.root / active["workspace_root"] / "analysis.py"
    path.write_text('import sys\nimport json\nwith open(sys.argv[1]) as source:\n'
                    '    text = ""\n    for line in source:\n        text += line\n'
                    'with open(sys.argv[2], "w") as output:\n    json.dump({"csv": text}, output)\n', encoding="utf-8")
    raw_cp = freeze(service, active)
    raw_body = run_payload(service, active, raw_cp, compute, token=token)
    raw = call(service, "/runs", raw_body, token=token)
    assert await_run_state(service, raw, "failed", token)["terminal_reason"] == "raw_input_output"
    _, [raw_result] = asyncio.run(stdio(service, token, [("run_results", {"run_id": raw["run_id"]}, True)]))
    assert "result" not in raw_result and "csv" not in raw_result
    reader = delegation(service, active["session_id"])
    reader_token = reader["delegate_token"]
    read_only = {**compute, "grant_id": grant(service, active, original, reader["principal_id"], selector("C01"), "download")}
    read_view = call(service, "/inputs/prepare", read_only, token=reader_token, key="read-only-view")
    assert service.request("GET", f"/inputs/{read_view['view_ref']}/download", token=reader_token).ok
    read_run = run_payload(service, active, cp, read_only, token=reader_token)
    assert service.request("POST", "/runs", token=reader_token, json=read_run).status_code == 403
    asyncio.run(stdio(service, reader_token, [("run_submit", read_run, False)]))
    request = {**compute, "grant_id": grant(service, active, original, delegate["principal_id"], selector("C01"), "download")}
    prepared = call(service, "/inputs/prepare", request, token=token, key="first-view")
    response = service.request("GET", f"/inputs/{prepared['view_ref']}/download", token=token)
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert rows == [{"city_id": "C01", "year": "2020", "gdp": "100"}, {"city_id": "C01", "year": "2021", "gdp": "110"}]
    assert sha256(response.content).hexdigest() == prepared["view_hash"]
    other_row = {**request, "selector": selector("C02")}
    other_col = {**request, "selector": selector("C01", ["city_id", "year", "gdp", "population"])}
    for attempt in (other_row, other_col):
        assert service.request("POST", "/inputs/prepare", token=token, json=attempt).status_code == 403
    assert service.request("POST", "/inputs/prepare", token=token, json={**request, "role": "owner"}).status_code == 422
    _, results = asyncio.run(stdio(service, token, [
        ("dataset_prepare_input", {**request, "idempotency_key": "stdio-view"}, True),
        ("dataset_prepare_input", {**other_row, "idempotency_key": "stdio-deny"}, False),
    ]))
    assert results[0]["csv"] == response.text
    assert service.request("POST", "/backups", token=token, json={}).status_code == 403
    assert service.request("POST", f"/workspaces/{active['workspace_id']}/reconcile", token=token, json={}).status_code == 403
    for tier in ("A1", "A2", "A3"):
        assert stage_file(service, tier=tier).status_code == 403
        denied_run = service.request("POST", "/runs", token=token, json={**body, "access_tier": tier})
        assert denied_run.status_code == 403
    call(service, f"/grants/{request['grant_id']}/revoke", {})
    assert service.request("POST", "/inputs/prepare", token=token, json=request, key="first-view").status_code == 403
    assert service.request("GET", f"/inputs/{prepared['view_ref']}/download", token=token).status_code == 403
    assert call(service, "/runs", body, token=token)["run_id"] == values[1]["run_id"]
    expiry = now(120)
    with Ledger(service.root).connection(write=True) as sql:
        for identifier in (compute["grant_id"], read_only["grant_id"]):
            sql.execute("UPDATE data_grants SET valid_from=?,expires_at=? WHERE id=?",
                        (now(-120), now(-60), identifier))
    assert service.request("POST", "/runs", token=token, json=body).status_code == 403
    assert service.request("POST", "/inputs/prepare", token=token, json=compute, key="compute-view").status_code == 403
    assert service.request("GET", f"/inputs/{read_view['view_ref']}/download", token=reader_token).status_code == 403
    assert service.request("POST", "/inputs/prepare", token=reader_token, json=read_only, key="read-only-view").status_code == 403
    asyncio.run(stdio(service, token, [("run_submit", body, False),
                                      ("dataset_prepare_input", {**compute, "idempotency_key": "compute-view"}, False)]))
    with Ledger(service.root).connection(write=True) as sql:
        sql.execute("UPDATE data_grants SET expires_at=? WHERE id=?", (expiry, compute["grant_id"]))
    call(service, f"/grants/{compute['grant_id']}/revoke", {})
    assert service.request("POST", "/runs", token=token, json=body).status_code == 403
    live = {**read_only, "grant_id": grant(service, active, original, reader["principal_id"], selector("C01"), "download")}
    before_rebind = call(service, "/inputs/prepare", live, token=reader_token, key="before-rebind")
    updated = advance(service, original)
    call(service, f"/sessions/{active['session_id']}/bindings", {"expected_revision":1, "bindings":[
        {"dataset_id":updated["dataset_id"], "snapshot_id":updated["snapshot_id"]}]})
    assert service.request("GET", f"/inputs/{before_rebind['view_ref']}/download", token=reader_token).status_code == 403
    assert service.request("POST", "/inputs/prepare", token=reader_token, json=live, key="before-rebind").status_code == 403
    with Ledger(service.root).connection(write=True) as sql:
        sql.execute("UPDATE delegations SET valid_from=?,expires_at=? WHERE id=?",
                    (now(-120), now(-60), delegate["delegation_id"]))
    assert service.request("GET", "/datasets", token=token).status_code == 401
    with Ledger(service.root).connection(write=True) as sql:
        sql.execute("UPDATE delegations SET expires_at=? WHERE id=?", (now(120), delegate["delegation_id"]))
    call(service, f"/delegations/{delegate['delegation_id']}/revoke", {})
    assert service.request("GET", "/datasets", token=token).status_code == 401
    assert "J2" in ok(service.request("GET", "/health", token=False))["disabled_features"]
    print(json.dumps({"event": "capability_matrix", "compute_only": {"download_status": 403, "mcp_csv": False,
                      "result": {"count": 2, "sum": 210}, "raw_csv_result_rejected": True},
                      "download_only": {"read": 200, "submit": 403},
                      "dual_grants": {"rows": len(rows), "columns": list(rows[0])},
                      "expired_and_revoked_replay_denied": True, "old_download_refs_denied": True,
                      "legacy_compute_file_denied": True, "binding_change_invalidates_view": True}))


def put_script(service, active):
    path = service.root / active["workspace_root"] / "analysis.py"
    path.write_bytes(fixture("analyze.py"))
    return path


def freeze(service, active, **options):
    return call(service, "/workspaces/checkpoints", {"workspace_id": active["workspace_id"]}, **options)


def run_payload(service, active, checkpoint, request, mode="exploration", *, token=True, key=None):
    locked = call(service, "/inputs/prepare", {**request, "mode": mode}, token=token)
    return {"schema_version": 1, "session_id": active["session_id"], "checkpoint_id": checkpoint["checkpoint_id"],
            "code_bundle_hash": checkpoint["code_bundle_hash"], "environment_lock": checkpoint["environment_lock"],
            "entrypoint_script": "analysis.py", "inputs": [{"name": "table", "selector": request["selector"],
                **{field: locked[field] for field in ("snapshot_id", "grant_id", "view_hash", "dictionary_hash")}}],
            "requested_purpose": PURPOSE, "mode": mode, "seed": None, "output_paths": ["result.json"],
            "idempotency_key": key or str(uuid4())}


def completed(service, run, **options):
    deadline = time.monotonic() + 50
    while time.monotonic() < deadline:
        result = ok(service.request("GET", f"/runs/{run['run_id']}/results", **options))
        if result["state"] == "succeeded":
            assert result["started_at"] and result["ended_at"]
            return result
        if result["state"] in ("failed", "blocked", "cancelled"):
            pytest.fail(f"Unexpected terminal state: {result}")
        time.sleep(.17)
    pytest.fail("Worker did not complete")


def test_run_checkpoint(service):
    service.init()
    original = dataset(service)
    active, delegate, view = setup_delegate(service, original)
    token = delegate["delegate_token"]
    path = put_script(service, active)
    cp = freeze(service, active, token=token)
    body = run_payload(service, active, cp, view, token=token, key="mcp-run")
    _, [first] = asyncio.run(stdio(service, token, [("run_submit", body, True)]))
    assert first["state"] == "ready"
    result = completed(service, first, token=token)
    assert result["result"] == {"count": 3, "sum": 410}
    assert call(service, "/runs", body, token=token, key="mcp-run")["run_id"] == first["run_id"]
    path.write_text(path.read_text("utf-8") + "\n# manual edit\n", encoding="utf-8")
    subprocess.run(["git", "add", "analysis.py"], cwd=path.parent, check=True, capture_output=True)
    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-m", "Manual analysis"],
                   cwd=path.parent, check=True, capture_output=True)
    observed = ok(service.request("GET", f"/workspaces/{active['workspace_id']}/status", token=token))
    assert observed["observed_head"] != cp["commit_id"] and observed["pinned_checkpoint"] == cp["checkpoint_id"]
    reconciled = call(service, f"/workspaces/{active['workspace_id']}/reconcile", {})
    assert reconciled["observed_head"] == observed["observed_head"]
    assert completed(service, first, token=token)["checkpoint_id"] == cp["checkpoint_id"]
    bad = path.parent / "unauthorized.csv"
    bad.write_text("example\n", encoding="utf-8")
    subprocess.run(["git", "add", bad.name], cwd=path.parent, check=True, capture_output=True)
    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-m", "Unapproved workbook material"],
                   cwd=path.parent, check=True, capture_output=True)
    bad.unlink()
    refused = service.request("POST", f"/workspaces/{active['workspace_id']}/reconcile", json={})
    assert refused.status_code == 422 and refused.json()["error_code"] == "SCRIPT_NOT_ALLOWED"
    with Ledger(service.root).connection() as sql:
        assert sql.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert sql.execute("SELECT commit_id FROM workspace_checkpoints WHERE id=?", (cp["checkpoint_id"],)).fetchone()[0] == cp["commit_id"]
        ws = sql.execute("SELECT * FROM workspaces WHERE id=?", (active["workspace_id"],)).fetchone()
        assert ws["observed_head"] == reconciled["observed_head"] and ws["registered_checkpoint_id"] == cp["checkpoint_id"]
    print(json.dumps({"event": "manual_git_reconciliation", "run_id": first["run_id"],
                      "state_after_stdio_exit": result["state"], "count": 3, "sum": 410,
                      "frozen_commit": cp["commit_id"], "observed_manual_head": observed["observed_head"],
                      "unsafe_commit_status": refused.status_code, "previous_checkpoint_preserved": True}))
    exercise_cancellation(service, active, path, view, token)


def await_run_state(service, run, state, token=True):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        result = ok(service.request("GET", f"/runs/{run['run_id']}", token=token))
        if result["state"] == state:
            return result
        time.sleep(.05)
    pytest.fail(f"Expected {state}, got {result}")


def live_child(service, run_id):
    deadline = time.monotonic() + 8
    job = service.root / "jobs" / run_id
    while time.monotonic() < deadline:
        if (job / "result.json").is_file():
            for proc in psutil.Process(service.process.pid).children(recursive=True):
                try:
                    if str(job / "frozen.py") in proc.cmdline():
                        return proc
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        time.sleep(.05)
    pytest.fail("Python worker never produced the test partial output")


LONG_ANALYSIS = ('import sys\nwith open(sys.argv[2], "w") as target:\n'
                 '    print("partial output", file=target)\nwhile True:\n    pass\n')


def exercise_cancellation(service, active, path, view, token):
    root = path.parent
    subprocess.run(["git", "reset", "--hard", "HEAD^"], cwd=root, check=True, capture_output=True)
    path.write_text(LONG_ANALYSIS, encoding="utf-8")
    cp = freeze(service, active, token=token)
    body = run_payload(service, active, cp, view, token=token)
    running = call(service, "/runs", body, token=token)
    child = live_child(service, running["run_id"])
    queued = call(service, "/runs", {**body, "idempotency_key": "second-run"}, token=token)
    assert queued["state"] == "ready"
    other = delegation(service, active["session_id"])
    endpoint = f"/runs/{running['run_id']}/cancel"
    assert service.request("POST", endpoint, token=other["delegate_token"], json={}).status_code == 404
    stopped_queue = call(service, f"/runs/{queued['run_id']}/cancel", {})
    assert stopped_queue["state"] == "cancelled" and stopped_queue["started_at"] is None
    stopped = call(service, endpoint, {}, token=token, key="cancel-active")
    assert stopped["state"] == "cancelled" and stopped["terminal_reason"] == "cancelled_by_request"
    assert not child.is_running()
    assert call(service, endpoint, {}, token=token, key="cancel-active")["ended_at"] == stopped["ended_at"]
    assert service.request("POST", endpoint, json={}).status_code == 409
    for run in (running, queued):
        rid = run["run_id"]
        result = ok(service.request("GET", f"/runs/{rid}/results", token=token))
        assert "result" not in result and "receipt_hash" not in result
        assert not (service.root / "jobs" / rid / "result.json").exists()
        with Ledger(service.root).connection() as sql:
            assert sql.execute("SELECT COUNT(*) FROM run_artifacts WHERE run_id=?", (rid,)).fetchone()[0] == 0
            assert sql.execute("SELECT COUNT(*) FROM audit_events WHERE target_ref=? AND event_type='run_cancelled'",
                               (rid,)).fetchone()[0] == 1
    path.write_text("x = 1 / 0\n", encoding="utf-8")
    fail_cp = freeze(service, active)
    failed = call(service, "/runs", run_payload(service, active, fail_cp, view, token=token), token=token)
    assert await_run_state(service, failed, "failed", token)["terminal_reason"] == "execution_failed"
    print(json.dumps({"event": "run_cancellation", "running_run_id": running["run_id"], "child_pid": child.pid,
                      "child_exited": True, "queued_run_id": queued["run_id"], "queued_never_started": True,
                      "terminal_events_per_cancelled_run": 1, "published_outputs": 0,
                      "active_cancel_reason": stopped["terminal_reason"], "failure_reason": "execution_failed"}))
    if os.name == "nt":
        path.write_text(LONG_ANALYSIS, encoding="utf-8")
        checkpoint = freeze(service, active)
        interrupted = call(service, "/runs", run_payload(service, active, checkpoint, view, token=token), token=token)
        child = live_child(service, interrupted["run_id"])
        parent = child.parent()
        parent.kill()
        parent.wait(timeout=8)
        child.wait(timeout=8)
        assert not child.is_running()
        with start(service.root, service.root.parent / "interrupted.log") as restarted:
            recovered = await_run_state(restarted, interrupted, "failed")
            rid = interrupted["run_id"]
            assert recovered["terminal_reason"] == "interrupted_on_restart"
            assert "result" not in ok(restarted.request("GET", f"/runs/{rid}/results"))
            assert not (restarted.root / "jobs" / rid / "result.json").exists()
            print(json.dumps({"event": "run_service_interruption", "run_id": rid, "worker_pid": child.pid,
                              "child_exited": True, "terminal_reason": recovered["terminal_reason"],
                              "partial_output_removed": True}))


def owner_inputs(service, owner_id, active, snapshot, details=None):
    details = details or selector()
    return prepare_body(active, snapshot, grant(service, active, snapshot, owner_id, details), details)


def advance(service, first):
    from test_release import confirm, confirm_payload, patch, preview
    revision = patch(service, first)
    body = confirm_payload(first, preview(service, revision))
    published = ok(confirm(service, revision, body))
    return {**published, "dataset_id": first["dataset_id"]}


def confirm_formal(service, submitted):
    assert submitted["state"] == "awaiting_owner_confirmation"
    body = {"expected_input_hash": submitted["input_manifest_hash"], "expected_code_hash": submitted["code_hash"],
            "expected_env_hash": submitted["env_hash"]}
    assert service.request("POST", f"/runs/{submitted['run_id']}/confirm",
                           json={**body, "expected_input_hash": "wrong"}).status_code == 409
    return call(service, f"/runs/{submitted['run_id']}/confirm", body)


def public_formal(service, owner_id):
    source = fixture("census_2020_us.csv")
    assert sha256(source).hexdigest() == "dfa854aacbabc150677979381626bd47f0fae2e877f76a026b5ea157c2536517"
    rights = f"U.S. Census Bureau 2020 official resident population, public domain factual aggregate. {CENSUS}"
    staged = ok(service.request("POST", "/uploads/stage", params={"access_tier": "A0", "synthetic": "false"},
                               files={"file": ("census_2020_us.csv", source)}))
    imported = call(service, "/datasets/import", {"file_token": staged["file_token"], "name": "2020 US Census",
        "data_layer": "D1", "access_tier": "A0", "synthetic": False, "grain": "panel",
        "key_spec": {"key_fields": ["area", "year"]}, "source_note": rights})
    active = session(service, imported)
    put_script(service, active)
    cp = freeze(service, active)
    view = owner_inputs(service, owner_id, active, imported, selector(columns=["area", "year", "population"]))
    result = completed(service, confirm_formal(service, call(service, "/runs", run_payload(service, active, cp, view, "formal"))))
    assert result["result"] == {"count": 1, "sum": 331449281} and not result["synthetic"]
    accepted = call(service, f"/runs/{result['run_id']}/accept", {"expected_receipt_hash": result["receipt_hash"],
                                                               "decision": "accepted", "reason": "Verify official aggregate"})
    assert accepted["human_decision"] == "accepted"
    print(json.dumps({"event": "public_formal_accepted", "source_url": CENSUS, "source_sha256": sha256(source).hexdigest(),
                      "result": result["result"], **accepted}))
    return result


def test_formal_rerun(service):
    owner_id = service.init()["owner_id"]
    original = dataset(service)
    active = session(service, original)
    put_script(service, active)
    cp = freeze(service, active)
    view = owner_inputs(service, owner_id, active, original)
    payload = run_payload(service, active, cp, view)
    first = completed(service, call(service, "/runs", payload))
    assert first["result"] == {"count": 3, "sum": 410}
    with Ledger(service.root).connection() as sql:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            sql.execute("UPDATE runs SET mode='formal' WHERE id=?", (first["run_id"],))
    wrong = {**payload, "mode": "formal", "inputs": [{**payload["inputs"][0], "snapshot_id": "unapproved-candidate"}]}
    assert service.request("POST", "/runs", json=wrong).status_code == 403
    updated = advance(service, original)
    call(service, f"/sessions/{active['session_id']}/bindings", {"expected_revision": 1, "bindings": [
        {"dataset_id": updated["dataset_id"], "snapshot_id": updated["snapshot_id"]}]})
    cp2 = freeze(service, active)
    delegate = delegation(service, active["session_id"])
    token = delegate["delegate_token"]
    details = selector()
    view2 = prepare_body(active, updated, grant(service, active, updated, delegate["principal_id"], details), details)
    formal = run_payload(service, active, cp2, view2, "formal", token=token)
    for tampered in (
        {**formal, "code_bundle_hash": "0" * 64},
        {**formal, "environment_lock": {**formal["environment_lock"], "dependency_lock_hash": "0" * 64}},
        *({**formal, "inputs": [{**formal["inputs"][0], field: "0" * 64}]} for field in ("view_hash", "dictionary_hash")),
    ):
        bad = service.request("POST", "/runs", json=tampered, token=token)
        assert bad.status_code == 409 and bad.json()["error_code"] == "RUN_LOCK_MISMATCH"
    assert service.request("POST", "/runs", json=formal, token=token, key="different-key").status_code == 422
    _, [fresh] = asyncio.run(stdio(service, token, [("run_submit", formal, True)]))
    assert fresh["state"] == "awaiting_owner_confirmation" and fresh["started_at"] is None
    assert call(service, "/runs", formal, token=token)["run_id"] == fresh["run_id"]
    confirm_body = {"expected_input_hash": fresh["input_manifest_hash"], "expected_code_hash": fresh["code_hash"],
                    "expected_env_hash": fresh["env_hash"]}
    assert service.request("POST", f"/runs/{fresh['run_id']}/confirm", token=token, json=confirm_body).status_code == 403
    frozen_file = service.root / "jobs" / fresh["run_id"] / "input-table.csv"
    frozen_bytes = frozen_file.read_bytes()
    frozen_file.write_bytes(frozen_bytes + b"\n")
    not_confirmed = service.request("POST", f"/runs/{fresh['run_id']}/confirm", json=confirm_body)
    assert not_confirmed.status_code == 409 and not_confirmed.json()["error_code"] == "STORAGE_INTEGRITY"
    frozen_file.write_bytes(frozen_bytes)
    assert fresh["run_id"] != first["run_id"]
    result = completed(service, confirm_formal(service, fresh))
    assert result["result"] == {"count": 4, "sum": 630}
    stale = completed(service, first)
    assert stale["result"] == {"count": 3, "sum": 410} and stale["upstream_changed"]
    assert service.request("POST", f"/runs/{result['run_id']}/accept", token=token, json={
        "expected_receipt_hash": result["receipt_hash"], "decision": "accepted", "reason": "Not authorized"}).status_code == 403
    decision = service.request("POST", f"/runs/{result['run_id']}/accept", json={
        "expected_receipt_hash": result["receipt_hash"], "decision": "accepted", "reason": "Synthetic rejection check"})
    assert decision.status_code == 403 and decision.json()["error_code"] == "SYNTHETIC_EVIDENCE"
    assert completed(service, fresh)["human_decision"] == "pending"
    print(json.dumps({"event": "synthetic_formal_rejected", "run_id": result["run_id"],
                      "old_result": first["result"], "formal_result": result["result"], "status": 403,
                      "delegate_submit": fresh["state"], "delegate_confirm_status": 403,
                      "delegate_accept_status": 403, "tampered_lock_status": 409,
                      "tampered_frozen_file_confirm_status": 409}))
    public_formal(service, owner_id)


def test_backup_restore_audit(tmp_path):
    source = tmp_path / "source"
    with start(source, tmp_path / "server.log") as service:
        owner_id = service.init()["owner_id"]
        original = dataset(service)
        updated = advance(service, original)
        active, delegate, view = setup_delegate(service, updated)
        put_script(service, active)
        cp = freeze(service, active)
        token = delegate["delegate_token"]
        first = completed(service, call(service, "/runs", run_payload(service, active, cp, view, token=token), token=token),
                          token=token)
        assert first["result"] == {"count": 4, "sum": 630}
        assert service.request("POST", "/backups", token=delegate["delegate_token"], json={}).status_code == 403
        assert service.request("POST", "/admin/gc", token=delegate["delegate_token"], json={}).status_code == 404
        for method in ("DELETE", "PATCH"):
            assert service.request(method, "/audit/events/fake", json={}).status_code in (404, 405)
        with Ledger(source).connection() as sql:
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                sql.execute("DELETE FROM audit_events")
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                sql.execute("UPDATE audit_events SET outcome='changed'")
        archive = call(service, "/backups", {})
    target = tmp_path / "restored"
    target.mkdir()
    cmd = [sys.executable, "-m", "argoism", "restore", "--backup",
           str(source / archive["backup_path"]), "--destination", str(target)]
    process = subprocess.run(cmd, check=True, text=True, encoding="utf-8", capture_output=True, timeout=30)
    restored = json.loads(process.stdout)
    with start(target, tmp_path / "restarted.log") as service:
        assert completed(service, first)["result"] == {"count": 4, "sum": 630}
        for snapshot in (original, updated):
            assert service.request("GET", "/snapshots/" + snapshot["snapshot_id"]).ok
        grant_body = owner_inputs(service, owner_id, active, updated)
        rerun = completed(service, call(service, "/runs", run_payload(service, active, cp, grant_body)))
        assert rerun["result"] == first["result"] and rerun["run_id"] != first["run_id"]
        with Ledger(target).connection() as sql:
            assert not sql.execute("PRAGMA foreign_key_check").fetchall()
            assert sql.execute("SELECT count(*) FROM dataset_snapshots").fetchone()[0] == 2
            assert sql.execute("SELECT count(*) FROM acceptance_receipts").fetchone()[0] == 2
    print(json.dumps({"event": "empty_directory_restore", **restored, "backup_size": archive["size_bytes"],
                      "backup_seconds": archive["elapsed_seconds"], "restore_exit_code": process.returncode,
                      "old_run_read": first["run_id"], "new_restored_run": rerun["run_id"]}))
