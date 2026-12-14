import asyncio
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

from argoism.auth import identity
from argoism.contracts import Manifest
from argoism.core import Ledger, now, stable_id
from argoism.datasets import dictionary_hash, for_actor, insert_snapshot, load_snapshot
from a2_cases import completed, put_script, run_payload, stdio
from a2_support import delegation, grant, prepare_body, selector, session
from conftest import start
from support import CSV, dataset, import_request, ok

TOOLS = {"catalog_search", "dataset_describe", "dataset_prepare_input", "workspace_checkpoint",
         "workspace_status", "datapr_create", "datapr_preview", "run_submit", "run_status", "run_results"}


def exercise_tools(service, updated):
    active = session(service, updated)
    token = delegation(service, active["session_id"], ["catalog", "data", "workspace", "change", "run"])
    narrow = delegation(service, active["session_id"], ["data"])
    put_script(service, active)
    full = selector(columns=["city_id", "year", "gdp", "population"])
    details = selector("C01")
    full_id = grant(service, active, updated, token["principal_id"], full)
    small_id = grant(service, active, updated, narrow["principal_id"], details)
    broad = prepare_body(active, updated, full_id, full)
    limited = prepare_body(active, updated, small_id, details)
    patch = {"kind":"patch", "dataset_id": updated["dataset_id"], "base_snapshot_id":updated["snapshot_id"],
             "reason":"permission matrix", "patch_or_file_token":[{"key":{"city_id":"C02","year":2021},"column":"gdp","value":231}]}
    sources = [("catalog_search", {"query": "F1 release"}, True),
               ("dataset_describe", {"snapshot_id": updated["snapshot_id"]}, True),
               ("dataset_prepare_input", {**broad, "idempotency_key":"matrix-view"}, True),
               ("workspace_checkpoint", {"workspace_id":active["workspace_id"], "idempotency_key":"matrix-cp"}, True),
               ("workspace_status", {"workspace_id":active["workspace_id"]}, True),
               ("datapr_create", {"change":patch, "idempotency_key":"matrix-pr"}, True)]
    names, allowed = asyncio.run(stdio(service, token["delegate_token"], sources))
    assert names == TOOLS
    cp, changed = allowed[3], allowed[5]
    run = run_payload(service, active, cp, broad, token=token["delegate_token"], key="matrix-run")
    later = [("datapr_preview", {"change_revision_id":changed["candidate_id"], "idempotency_key":"matrix-preview"}, True),
             ("run_submit", {**run, "idempotency_key":"matrix-run"}, True)]
    _, [diff, submitted] = asyncio.run(stdio(service, token["delegate_token"], later))
    assert diff["diff"]["cells"][0]["new"] == 231
    completed(service, submitted, token=token["delegate_token"])
    access = [("run_status", {"run_id":submitted["run_id"]}, True), ("run_results", {"run_id":submitted["run_id"]}, True)]
    _, results = asyncio.run(stdio(service, token["delegate_token"], access))
    assert results[1]["result"] == {"count": 4, "sum": 630}
    negative = [(name, args, False) for name,args,_ in sources + later + access]
    negative[2] = ("dataset_prepare_input", {**limited, "selector":selector("C02"), "idempotency_key":"matrix-deny"}, False)
    denied_names, _ = asyncio.run(stdio(service, narrow["delegate_token"], negative))
    assert denied_names == TOOLS
    print(json.dumps({"event":"tool_permission_matrix", "allowed":sorted(TOOLS), "denied":sorted(TOOLS)}))


def catalog_scale(service):
    service.init()
    header = "city_id,year,gdp," + ",".join(f"measure_{i}" for i in range(1, 8))
    row = "C01,2020," + ",".join(str(i) for i in range(8))
    seed = dataset(service, (header + "\n" + row + "\n").encode(), name="benchmark-0000")
    ledger = Ledger(service.root)
    with ledger.connection(write=True) as sql:
        actor = identity(sql, "Bearer " + service.token)
        ds, _, manifest = load_snapshot(sql, actor, seed["snapshot_id"])
        backend = for_actor(ledger, sql, actor)
        for i in range(1, 1000):
            did, sid = stable_id("bench", i), stable_id("bench-snapshot", i)
            columns = [col.model_copy(update={"variable_id":stable_id(did,col.physical_name)}) for col in manifest.columns]
            archived = Manifest.model_validate({**manifest.model_dump(), "dataset_id":did, "snapshot_id":sid,
                                                 "columns": columns, "dictionary_hash":dictionary_hash(columns)})
            data = dict(ds)
            data.update(id=did, name=f"benchmark-{i:04}")
            sql.execute("INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", tuple(data.values()))
            insert_snapshot(sql, backend, archived)
            sql.execute("INSERT INTO dataset_heads VALUES (?,?,?,?)", (did, sid, now(), now()))
        assert sql.execute("SELECT count(*) FROM datasets").fetchone()[0] == 1000
        assert sql.execute("SELECT count(*) FROM catalog_search_index").fetchone()[0] == 10000
    times = []
    for query in ["benchmark-0499", "measure_7", "not-found", "benchmark"] * 5:
        tick = time.perf_counter()
        result = ok(service.request("GET", "/datasets", params={"query": query}))
        times.append(round((time.perf_counter() - tick) * 1000, 3))
        if query != "not-found":
            assert result["matches"]
    p95 = sorted(times)[math.ceil(len(times) * .95) - 1]
    print(json.dumps({"event":"catalog_benchmark", "assets":1000, "fields":10000, "method":"nearest rank",
                      "p95_ms":p95, "latencies_ms":times}))
    assert p95 <= 2000


def cli(service, *args, token=None, exit_code=0, expect_json=True):
    env = {**os.environ, "PYTHONUTF8": "1"}
    cmd = [sys.executable, "-m", "argoism", "--instance", str(service.root),
           "--port", service.base.split(":")[-1].split("/")[0]]
    env.pop("ARGOISM_DELEGATE_TOKEN", None)
    if token:
        env["ARGOISM_DELEGATE_TOKEN"] = token
        cmd.append("--as-delegate")
    proc = subprocess.run(cmd + list(args), env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    print(json.dumps({"event":"cli_execution", "argv":cmd + list(args), "exit_code":proc.returncode}))
    assert proc.returncode == exit_code, proc.stderr
    if exit_code:
        return proc.stderr
    return json.loads(proc.stdout) if expect_json else proc.stdout


def exercise_cli(service, tmp):
    # This is a separate empty instance from the browser workflow.
    owner = cli(service, "init", "--personal")["owner_id"]
    file = tmp / "sample.csv"
    file.write_bytes(CSV)
    staged = cli(service, "file", "stage", str(file), "--synthetic")
    body_path = tmp / "cli-request.json"

    def body(value):
        body_path.write_text(json.dumps(value), encoding="utf-8")
        return ("--body", str(body_path))

    old = cli(service, "dataset", "import", *body(import_request(staged["file_token"])))
    change = cli(service, "datapr", "create", *body({"kind": "patch", "dataset_id": old["dataset_id"],
                 "base_snapshot_id": old["snapshot_id"], "reason": "CLI release exercise",
                 "patch_or_file_token": [{"key": {"city_id": "C02", "year": 2021}, "column": "gdp", "value": 220}]}))
    preview = cli(service, "datapr", "preview", change["candidate_id"])
    head = cli(service, "datapr", "confirm", change["candidate_id"], *body(
        {"expected_base": old["snapshot_id"], "expected_hash": preview["bound_hash"], "reason": "CLI approved"}))
    assert head["snapshot_id"] != old["snapshot_id"]
    active = cli(service, "session", "create", *body({"purpose": "Evidence demo", "bindings": [
        {"dataset_id": old["dataset_id"], "snapshot_id": head["snapshot_id"]}]}))
    issued = cli(service, "delegate", "create", active["session_id"], *body(
        {"requested_scope":["catalog","data","workspace","run"], "expires_at":now(1200)}))
    token = issued["delegate_token"]
    details = selector("C01")
    revoked = cli(service, "grant", "create", *body({"principal_id": issued["principal_id"],
        "session_id": active["session_id"], "snapshot_id": head["snapshot_id"], "capability": "download",
        "selector": details, "purpose":"Evidence demo", "destination":"local", "expires_at":now(600)}))
    view = cli(service, "input", "prepare", *body(prepare_body(active, head, revoked["grant_id"], details)), token=token)
    assert cli(service, "grant", "revoke", revoked["grant_id"])["revoked_at"]
    assert "HTTP 403" in cli(service, "input", "fetch", view["view_ref"], token=token, exit_code=1)
    assert cli(service, "delegate", "revoke", issued["delegation_id"])["revoked_at"]
    assert "HTTP 401" in cli(service, "catalog", "search", "虚构", token=token, exit_code=1)
    put_script(service, active)
    cp = cli(service, "workspace", "checkpoint", *body({"workspace_id": active["workspace_id"]}))
    grant_id = grant(service, active, head, owner, details)
    run = cli(service, "run", "submit", *body(run_payload(service, active, cp,
              prepare_body(active, head, grant_id, details), "formal")))
    assert cli(service, "run", "status", run["run_id"])["state"] == "awaiting_owner_confirmation"
    assert cli(service, "run", "cancel", run["run_id"])["state"] == "cancelled"
    backup = cli(service, "backup", "create")
    restored = cli(service, "backup", "restore", str(service.root / backup["backup_path"]), str(tmp / "cli-restored"))
    assert restored["verified_files"] > 0
    print(json.dumps({"event": "cli_workflow", "owner_initialized": True,
                      "published_snapshot": head["snapshot_id"], "grant_revoke_denial": 403,
                      "delegate_revoke_denial": 401, "cancelled_run": run["run_id"], **restored}))


def test_personal_e2e_harness_gui(service, tmp_path):
    artifact = tmp_path / "a10-evidence"
    proc = subprocess.run(["node", "frontend/e2e.mjs"], env={**os.environ, "ARGOISM_URL":service.base,
        "ARGOISM_OWNER_TOKEN":service.token, "ARGOISM_ROOT":str(service.root), "ARGOISM_PYTHON":sys.executable,
        "ARGOISM_UI_EVIDENCE":str(artifact)}, capture_output=True, text=True, encoding="utf-8", timeout=420)
    assert proc.returncode == 0, proc.stderr
    print(proc.stdout)
    ui = json.loads((artifact / "ui-result.json").read_text("utf-8"))
    current = ok(service.request("GET", "/snapshots/" + ui["snapshot_v2"]))
    exercise_tools(service, {"dataset_id":current["dataset_id"], "snapshot_id":ui["snapshot_v2"]})
    with start(tmp_path / "benchmark", tmp_path / "benchmark.log") as benchmark:
        catalog_scale(benchmark)
    with start(tmp_path / "cli", tmp_path / "cli.log") as cli_service:
        exercise_cli(cli_service, tmp_path)
