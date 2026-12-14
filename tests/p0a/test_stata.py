import asyncio
import csv
from io import StringIO
import json
from math import sqrt
import os
import subprocess
import sys
import tarfile
import time

import mcp
import psutil
import pytest

from argoism.core import Ledger, Problem, digest, now, sha
from argoism.stata import batch, find_stata
from a10_cases import cli
from a2_cases import await_run_state, completed, freeze, put_script, run_payload
from a2_support import delegation, grant, prepare_body, selector, session
from conftest import start
from support import call, dataset, delegate, fixture, import_request, ok, stage_file


def evidence(tmp_path, name, value):
    root = tmp_path / "b2-evidence"
    root.mkdir(exist_ok=True)
    (root / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_stata_discovery(service, tmp_path, monkeypatch):
    owner_id = service.init()["owner_id"]
    ledger = Ledger(service.root)
    path, _ = find_stata(ledger)
    detected = ok(service.request("GET", "/stata/environment"))
    assert detected["completion_verified"] and detected["process_exit"] == detected["command_exit"] == 0
    assert detected["version"] and detected["edition"]
    settings = call(service, "/stata/configuration", {"executable": str(path)})
    assert settings["source"] == "owner_setting" and settings["binary_sha256"] == detected["binary_sha256"]
    invalid = service.request("POST", "/stata/configuration", json={"executable": str(tmp_path / "missing.exe")})
    assert invalid.json()["error_code"] == "STATA_EXECUTABLE_INVALID"
    assert call(service, "/stata/configuration", {"executable": None}) == detected

    monkeypatch.setenv("ARGOISM_STATA", str(path))
    assert find_stata(ledger) == (path, "environment")
    native = tmp_path / "Stata 中文"
    native.mkdir()
    assert batch(path, native, "display 2 + 2\n")["completion_verified"]
    with pytest.raises(Problem, match="earlier output") as stale:
        batch(path, native, "display 1\n")
    failures = {"command": ("error 111\n", None, 30), "timeout": ("sleep 8000\n", None, 1)}

    def unrelated_process(args, root, timeout):
        return subprocess.run([sys.executable, "-c", "pass"], cwd=root, timeout=timeout).returncode

    failures["false_success"] = ("display 1\n", unrelated_process, 30)
    diagnostics = {}
    for name, (script, invoke, timeout) in failures.items():
        root = tmp_path / name
        root.mkdir()
        with pytest.raises(Problem) as error:
            batch(path, root, script, invoke=invoke, timeout=timeout)
        diagnostics[name] = error.value.code
    assert diagnostics == {"command": "STATA_COMMAND_FAILED", "timeout": "STATA_TIMEOUT",
                           "false_success": "STATA_NO_COMPLETION"}
    assert stale.value.code == "STATA_BATCH_NOT_FRESH"
    older = dataset(service)
    active = session(service, older)
    scope = selector()
    grant_id = grant(service, active, older, owner_id, scope)
    put_script(service, active)
    checkpoint = freeze(service, active)
    request = prepare_body(active, older, grant_id, scope)
    python_run = completed(service, call(service, "/runs", run_payload(service, active, checkpoint, request)))
    assert python_run["environment_lock"]["runner_type"] == "python"
    evidence(tmp_path, "environment.json", {"environment": detected, "manual": settings,
                                          "diagnostics": diagnostics, "stale_output": stale.value.code,
                                          "python_receipt": python_run["receipt_hash"]})


def test_dta_profile(service, tmp_path):
    service.init()
    original = fixture("original.dta")
    source_hash = "50b7b3ac8626887c86a9b517d5c3e23075c72ee122b5282fda01ff7f522c3206"
    assert sha(original) == source_hash
    profiles = []
    for name in ("既有 D0 原件", "新登记 D0 原件"):
        staged = ok(stage_file(service, original, "original.dta"))
        body = import_request(staged["file_token"], name=name, dta=True)
        snap = call(service, "/datasets/import", body)["snapshot_id"]
        snapshot = ok(service.request("GET", f"/snapshots/{snap}"))
        url = f"/snapshots/{snap}/stata-dictionary"
        assert service.request("GET", url).json()["error_code"] == "STATA_DICTIONARY_PENDING"
        profile = call(service, url, {})
        assert profile == ok(service.request("GET", url)) == call(service, url, {})
        assert profile["row_count"] == 28 and profile["sort_keys"] == ["id"]
        vars = {item["name"]: item for item in profile["variables"]}
        reading = vars["reading"]
        assert reading["zero_count"] == 1 and reading["missing"] == dict.fromkeys(
            [".", *("." + chr(i) for i in range(ord("a"), ord("z") + 1))], 1)
        assert reading["label"] == "地区生产总值" and reading["value_labels"][".a"] == "未采集"
        assert vars["day"]["date_format"] == "td" and vars["clock_ms"]["date_format"] == "tc"
        assert vars["single"]["storage_type"] == "float" and vars["wide"]["storage_type"] == "double"
        assert vars["long_text"]["storage_type"] == "strL" and vars["long_text"]["maximum_characters"] == 3000
        assert profile["native_verification"]["reopened_metadata"] == profile["native_verification"]["cf"] == "matched"
        assert snapshot == ok(service.request("GET", f"/snapshots/{snap}"))
        assert profile["source_sha256"] == snapshot["files"][0]["sha256"] == source_hash
        query = ok(service.request("GET", url, params={"query": "未采集"}))
        assert query["variables"] == [reading]
        token = delegate(service, snap)
        assert service.request("GET", url, token=token).status_code == 403
        assert service.request("POST", url, token=token, json={}).status_code == 403
        another = ok(stage_file(service, original, "conversion.dta"))["file_token"]
        refused = service.request("POST", "/datasets/import", json={**body, "file_token": another, "data_layer": "D1"})
        assert refused.status_code == 422 and refused.json()["error_code"] == "FEATURE_DISABLED_IN_PHASE"
        profiles.append(profile)
    evidence(tmp_path, "dta-roundtrip.json", profiles)


PUBLIC_SOURCE = "https://www2.census.gov/programs-surveys/decennial/2020/data/apportionment/apportionment-2020-tableE.pdf"
PANEL = "census_table_e_panel.csv"
PANEL_KEYS = ["area_id", "year"]
PANEL_COLUMNS = [*PANEL_KEYS, "resident_population", "post2020"]


def load_panel(service, *, synthetic=False, payload=None):
    owner = service.init()["owner_id"]
    payload = fixture(PANEL) if payload is None else payload
    stage = service.request("POST", "/uploads/stage", params={"access_tier": "A0", "synthetic": str(synthetic).lower()},
                            files={"file": (PANEL, payload)})
    return owner, call(service, "/datasets/import", {"file_token": ok(stage)["file_token"], "name": "US Census Table E",
                      "data_layer": "D1", "access_tier": "A0", "synthetic": synthetic, "grain": "panel",
                      "key_spec": {"key_fields": PANEL_KEYS}, "source_note": "确定性虚构样本" if synthetic else PUBLIC_SOURCE,
                      "columns_meta": {"resident_population": {"unit": "人"}}})


def panel_request(service, owner, asset, *, mode="exploration", active=None, scope=None, capability="compute"):
    active = active or session(service, asset)
    scope = scope or selector(columns=PANEL_COLUMNS)
    gid = grant(service, active, asset, owner, scope, capability)
    request = {**prepare_body(active, asset, gid, scope), "mode": mode,
               "outcome": "resident_population", "predictor": "post2020", "cluster": "area_id"}
    return active, request


def confirm_run(service, run, **options):
    return service.request("POST", f"/runs/{run['run_id']}/confirm", json={
        "expected_input_hash": run["input_manifest_hash"], "expected_code_hash": run["code_hash"],
        "expected_env_hash": run["env_hash"]}, **options)


def test_stata_frozen_inputs(service, tmp_path):
    owner, asset = load_panel(service)
    active, body = panel_request(service, owner, asset)
    legacy = dataset(service)
    original_session = session(service, legacy)
    py_scope = selector()
    py_grant = grant(service, original_session, legacy, owner, py_scope)
    put_script(service, original_session)
    checkpoint = freeze(service, original_session)
    py_request = prepare_body(original_session, legacy, py_grant, py_scope)
    py = completed(service, call(service, "/runs", run_payload(service, original_session, checkpoint, py_request)))
    assert py["environment_lock"]["runner_type"] == "python" and py["receipt_hash"]
    member = delegation(service, active["session_id"])
    token = member["delegate_token"]
    narrow = {**selector(columns=PANEL_COLUMNS), "key_filters": [{"field": "area_id", "operator": "in",
                                                                  "value": ["001", "002", "003"]}]}
    _, scoped = panel_request(service, member["principal_id"], asset, active=active, scope=narrow)
    # Omitting an inner filter still applies every outer grant filter.
    scope_preview = call(service, "/stata/preview", {**scoped, "selector": body["selector"]}, token=token)
    assert scope_preview["data"]["input_rows"] == 6
    outside = {**narrow, "key_filters": [{"field": "area_id", "operator": "eq", "value": "004"}]}
    assert service.request("POST", "/stata/preview", token=token, json={**scoped, "selector": outside}).status_code == 403
    assert service.request("POST", "/stata/runs", token=token, json={**scoped, "script": "display 1"}).status_code == 422
    preview = call(service, "/stata/preview", scoped, token=token)
    assert preview["data"]["eligible_sample_keys_sha256"] == digest([[f"{i:03}", str(year)]
             for i in (1, 2, 3) for year in (2010, 2020)])
    launched = {**scoped, "expected_preview_hash": preview["preview_hash"]}
    run = call(service, "/stata/runs", launched, key="scoped-stata", token=token)
    assert call(service, "/stata/runs", launched, key="scoped-stata", token=token)["run_id"] == run["run_id"]
    result = completed(service, run, token=token)
    assert result["result"]["observations"] == 6 and result["result"]["clusters"] == 3
    view = call(service, "/inputs/prepare", {k: scoped[k] for k in ("session_id", "grant_id", "snapshot_id", "selector")}, token=token)
    assert service.request("GET", f"/inputs/{view['view_ref']}/download", token=token).status_code == 403
    _, download = panel_request(service, member["principal_id"], asset, active=active, capability="download")
    assert service.request("POST", "/stata/runs", token=token, json=download).status_code == 403
    assert service.request("POST", "/stata/runs", token=token, json={**launched, "cluster": "year"}, key="scoped-stata").status_code == 409
    formal = call(service, "/stata/runs", {**body, "mode": "formal"})
    frozen = service.root / "jobs" / formal["run_id"] / "stata-input.csv"
    unchanged = frozen.read_bytes()
    frozen.write_bytes(unchanged + b"\n")
    assert confirm_run(service, formal).json()["error_code"] == "RUN_LOCK_MISMATCH"
    frozen.write_bytes(unchanged)
    workspace = service.root / active["workspace_root"]
    git_ref, checkpoint_id = (formal["stata_lock"][field] for field in ("git_ref", "commit_id"))
    subprocess.run(["git", "update-ref", "-d", git_ref], cwd=workspace, check=True)
    assert confirm_run(service, formal).json()["error_code"] == "RUN_LOCK_MISMATCH"
    subprocess.run(["git", "update-ref", git_ref, checkpoint_id], cwd=workspace, check=True)
    local_config = service.root / "stata-local.json"
    local_config.write_text(json.dumps({"executable": str(tmp_path / "unavailable.exe")}), encoding="utf-8")
    assert confirm_run(service, formal).json()["error_code"] == "RUN_LOCK_MISMATCH"
    local_config.unlink()
    call(service, f"/grants/{scoped['grant_id']}/revoke", {})
    assert service.request("POST", "/stata/runs", token=token, json=launched, key="scoped-stata").status_code == 403
    assert service.request("GET", f"/runs/{run['run_id']}/results", token=token).status_code == 403
    evidence(tmp_path, "frozen-stata.json", {"preview": preview, "run": result, "python_receipt": py["receipt_hash"],
                                            "denials": ["outside grant", "download-only", "tampered frozen CSV",
                                                        "missing frozen Git ref", "environment drift", "revoked replay"]})


def native_reference(service, root, payload):
    root.mkdir()
    executable, _ = find_stata(Ledger(service.root))
    (root / "panel.csv").write_bytes(payload)
    script = fixture("census_table_e_reference.do")
    (root / "reference.do").write_bytes(script)
    args = [str(executable), "/e", "do", "reference.do"] if sys.platform == "win32" else [str(executable), "-b", "do", "reference.do"]
    process = subprocess.run(args, cwd=root, timeout=30, capture_output=True)
    assert process.returncode == 0 and (root / "reference.txt").is_file() and (root / "keys.csv").is_file()
    n, g, intercept, intercept_se, slope, slope_se = map(float, (root / "reference.txt").read_text().split())
    keys = sorted((row["area_id"], row["year"]) for row in csv.DictReader((root / "keys.csv").read_text().splitlines()))
    return {"observations": int(n), "clusters": int(g), "coefficients": [intercept, slope],
            "std_errors": [intercept_se, slope_se], "sample_keys_sha256": digest(keys),
            "command": [executable.name, *args[1:]], "exit_code": process.returncode, "script_sha256": sha(script)}


def test_stata_public_reference(service, tmp_path):
    raw = fixture("census_table_e_source.tsv")
    source_rows = list(csv.DictReader(StringIO(raw.decode()), delimiter="\t"))
    payload = fixture(PANEL)
    assert len(source_rows) == 51
    generated = [",".join(PANEL_COLUMNS)]
    for i, row in enumerate(source_rows, 1):
        for year in (2010, 2020):
            generated.append(f"{i:03},{year},{row[f'resident_population_{year}'].replace(',', '')},{int(year == 2020)}")
    assert payload == ("\n".join(generated) + "\n").encode()
    panel = list(csv.DictReader(StringIO(payload.decode())))
    totals = {year: sum(int(row["resident_population"]) for row in panel if row["year"] == year) for year in ("2010", "2020")}
    assert totals == {"2010": 308745538, "2020": 331449281}
    owner, asset = load_panel(service, payload=payload)
    _, body = panel_request(service, owner, asset)
    run = completed(service, call(service, "/stata/runs", body))
    native = native_reference(service, tmp_path / "Independent Stata", payload)
    alternate = native_reference(service, tmp_path / "Wrong sample", ("\n".join([generated[0], *generated[3:]]) + "\n").encode())
    result = run["result"]
    assert result["observations"] == native["observations"] == 102
    assert result["clusters"] == native["clusters"] == 51
    assert result["sample_keys_sha256"] == native["sample_keys_sha256"] != alternate["sample_keys_sha256"]
    assert alternate["observations"] == 100 and alternate["clusters"] == 50
    assert result["variance"] == "clustered" and result["intercept"] and result["excluded"] == 0
    arithmetic = [totals["2010"] / 51, (totals["2020"] - totals["2010"]) / 51]
    groups = len(source_rows)
    correction = (groups / (groups - 1)) * ((2 * groups - 1) / (2 * groups - 2))
    residuals = [(int(row["resident_population_2010"].replace(",", "")) - arithmetic[0],
                  int(row["resident_population_2020"].replace(",", "")) - arithmetic[0] - arithmetic[1])
                 for row in source_rows]
    independent_se = [sqrt(correction * sum(x*x for x, _ in residuals)) / groups,
                      sqrt(correction * sum((y-x)**2 for x, y in residuals)) / groups]
    comparison = []
    for i, term in enumerate(result["terms"]):
        for label, observed, expected in (("coefficient", term["coefficient"], native["coefficients"][i]),
                                          ("std_error", term["std_error"], native["std_errors"][i])):
            delta = abs(observed - expected)
            limit = 1e-6 + 1e-9 * abs(expected)
            assert delta <= limit
            comparison.append({"term":term["name"], "metric": label, "native": expected, "product": observed,
                               "absolute_error": delta, "tolerance": limit})
        assert abs(term["coefficient"] - arithmetic[i]) <= 1e-6
        assert abs(term["std_error"] - independent_se[i]) <= 1e-6
    assert run["stata_lock"]["source_sha256"] == sha(payload)
    evidence(tmp_path, "public-reference.json", {"source": PUBLIC_SOURCE, "source_transcription_sha256": sha(raw),
             "normalized_sha256": sha(payload), "totals": totals, "native": native, "alternate": alternate,
             "comparison": comparison, "arithmetic_coefficients":arithmetic, "arithmetic_clustered_se":independent_se,
             "run": run})


def check_stata_sample_link(service, tmp_path):
    rows = [",".join(PANEL_COLUMNS)]
    for area in range(1, 9):
        offset = (area - 1) % 4
        for post in (0, 1):
            value = [12511, 66319, 11082, 42217][offset] + post * [726, 914, 2336, -234][offset]
            rows.append(f"{area:03},{2010 + post * 10},{value},{post}")
    owner, asset = load_panel(service, synthetic=True, payload=("\n".join(rows) + "\n").encode())
    active, base = panel_request(service, owner, asset)
    scopes = [{**base["selector"], "key_filters": [{"field": "area_id", "operator": "in",
               "value": [f"{area:03}" for area in range(first, first + 4)]}]} for first in (1, 5)]
    explored = completed(service, call(service, "/stata/runs", {**base, "selector": scopes[0]}))
    alternate = {**base, "mode": "formal", "selector": scopes[1]}
    other_sample = call(service, "/stata/preview", alternate)["data"]
    prepared = explored["stata_lock"]["prepared_sha256"]
    actual_keys = explored["result"]["sample_keys_sha256"]
    assert prepared == other_sample["prepared_sha256"]
    assert explored["result"]["observations"] == other_sample["input_rows"] == 8
    assert actual_keys == digest([[f"{area:03}", str(year)] for area in range(1, 5) for year in (2010, 2020)])
    assert other_sample["eligible_sample_keys_sha256"] == digest(
        [[f"{area:03}", str(year)] for area in range(5, 9) for year in (2010, 2020)]) != actual_keys

    ledger = Ledger(service.root)
    workspace = service.root / active["workspace_root"]

    def frozen_state():
        with ledger.connection() as sql:
            state = {table: sql.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                     for table in ("runs", "workspace_checkpoints", "storage_objects", "operation_journal")}
        state["git_refs"] = subprocess.check_output(
            ["git", "for-each-ref", "--format=%(refname) %(objectname)", "refs/argoism/stata"],
            cwd=workspace, text=True, timeout=15).splitlines()
        state["job_directories"] = sorted(path.name for path in (service.root / "jobs").iterdir())
        return state

    def refused(request):
        before = frozen_state()
        responses = {}
        for endpoint in ("/stata/preview", "/stata/runs"):
            response = service.request("POST", endpoint, json=request)
            assert response.status_code == 409 and response.json()["error_code"] == "STATA_EXPLORATION_MISMATCH"
            responses[endpoint] = {"http_status": response.status_code, "body": response.json()}
        assert (after := frozen_state()) == before
        return {"responses": responses, "before": before, "after": after, "grant_id": request["grant_id"]}

    link = {"exploration_run_id": explored["run_id"]}
    same_grant = refused({**alternate, **link})
    _, second_grant = panel_request(service, owner, asset, mode="formal", active=active, scope=scopes[1])
    assert second_grant["grant_id"] != base["grant_id"]
    separate_grants = refused({**second_grant, **link})

    def formal_result(request):
        preview = service.request("POST", "/stata/preview", json=request)
        forecast = ok(preview)
        submitted = service.request("POST", "/stata/runs", json={**request, "expected_preview_hash": forecast["preview_hash"]})
        run = ok(submitted)
        assert run["state"] == "awaiting_owner_confirmation"
        confirmed = confirm_run(service, run)
        ok(confirmed)
        result = completed(service, run)
        return {"preview_status": preview.status_code, "submit_status": submitted.status_code,
                "confirm_status": confirmed.status_code, "result": result}

    _, first_grant = panel_request(service, owner, asset, mode="formal", active=active, scope=scopes[0])
    assert first_grant["grant_id"] != base["grant_id"]
    linked = formal_result({**first_grant, **link})
    assert linked["result"]["stata_lock"]["exploration_run_id"] == explored["run_id"]
    assert linked["result"]["result"]["sample_keys_sha256"] == actual_keys
    independent = formal_result(second_grant)
    assert "exploration_run_id" not in independent["result"]["stata_lock"]
    assert independent["result"]["result"]["sample_keys_sha256"] == other_sample["eligible_sample_keys_sha256"]

    with ledger.connection(write=True) as sql:
        assert sql.execute("DELETE FROM run_artifacts WHERE run_id=?", (explored["run_id"],)).rowcount == 1
    missing_evidence = refused({**first_grant, **link})
    evidence(tmp_path, "sample-link-correction.json", {"exploration": explored, "other_sample": other_sample,
             "same_grant": same_grant, "separate_grants": separate_grants, "same_sample_different_grant": linked,
             "without_exploration": independent, "missing_evidence": missing_evidence})


def test_stata_formal_receipt(service, tmp_path):
    check_stata_sample_link(service, tmp_path)
    owner, asset = load_panel(service)
    active, body = panel_request(service, owner, asset)
    exploration = completed(service, call(service, "/stata/runs", body))
    formal_body = {**body, "mode": "formal", "exploration_run_id": exploration["run_id"]}
    formal_preview = call(service, "/stata/preview", formal_body)
    formal = call(service, "/stata/runs", {**formal_body, "expected_preview_hash": formal_preview["preview_hash"]},
                  key="stata-formal")
    assert formal["state"] == "awaiting_owner_confirmation" and formal["started_at"] is None
    assert formal["stata_lock"]["exploration_run_id"] == exploration["run_id"]
    assert formal["run_id"] != exploration["run_id"] and formal["checkpoint_id"] != exploration["checkpoint_id"]
    assert formal["stata_lock"]["prepared_sha256"] == exploration["stata_lock"]["prepared_sha256"]
    assert service.request("POST", f"/runs/{formal['run_id']}/confirm", json={
        "expected_input_hash": formal["input_manifest_hash"], "expected_code_hash": "incorrect",
        "expected_env_hash": formal["env_hash"]}).status_code == 409
    approved = ok(confirm_run(service, formal))
    assert approved["state"] == "ready"
    formal_done = completed(service, formal)
    assert formal_done["receipt_hash"] != exploration["receipt_hash"]
    assert formal_done["result"] == exploration["result"]
    assert formal_done["human_decision"] == "pending"
    receipt = call(service, f"/runs/{formal['run_id']}/accept", {"decision": "accepted", "reason": "Owner verified Table E",
                                                               "expected_receipt_hash": formal_done["receipt_hash"]})
    assert receipt["human_decision"] == "accepted"
    logs = ok(service.request("GET", f"/runs/{formal['run_id']}/logs"))
    assert json.loads(logs["log"])["stata"]["completion_verified"]

    member = delegation(service, active["session_id"], ["catalog", "data", "run"])
    _, delegated = panel_request(service, member["principal_id"], asset, mode="formal", active=active)
    token = member["delegate_token"]
    delegated_formal = call(service, "/stata/runs", delegated, token=token)
    assert confirm_run(service, delegated_formal, token=token).status_code == 403
    call(service, f"/grants/{delegated['grant_id']}/revoke", {})
    assert confirm_run(service, delegated_formal).status_code == 403

    wrong = call(service, "/stata/runs", {**body, "selector": {**body["selector"], "limit": 2}})
    failed = await_run_state(service, wrong, "failed")
    assert failed["terminal_reason"] == "stata_not_estimable"
    assert "receipt_hash" not in ok(service.request("GET", f"/runs/{wrong['run_id']}/results"))

    negative_source = fixture(PANEL).splitlines()
    negative_payload = b"\n".join([negative_source[0], *[
        b",".join([a, year, str(1000 + int(a) * 12 - int(post) * (10 + int(a) % 7)).encode(), post])
        for a, year, _, post in (line.split(b",") for line in negative_source[1:])]]) + b"\n"
    _, synthetic = load_panel(service, synthetic=True, payload=negative_payload)
    _, synthetic_body = panel_request(service, owner, synthetic, mode="formal")
    synthetic_run = call(service, "/stata/runs", synthetic_body)
    ok(confirm_run(service, synthetic_run))
    synthetic_result = completed(service, synthetic_run)
    assert synthetic_result["result"]["terms"][1]["coefficient"] < 0
    denied = service.request("POST", f"/runs/{synthetic_run['run_id']}/accept", json={"decision":"accepted",
        "reason":"Invalid attempt", "expected_receipt_hash":synthetic_result["receipt_hash"]})
    assert denied.status_code == 403 and denied.json()["error_code"] == "SYNTHETIC_EVIDENCE"

    stale = call(service, "/stata/runs", formal_body)
    from test_release import confirm, confirm_payload, draft, preview
    revision = draft(service, asset, "patch", patch_or_file_token=[{"key":{"area_id":"001", "year":2010},
                                                                 "column":"resident_population", "value":4779737}])
    ok(confirm(service, revision, confirm_payload(asset, preview(service, revision))))
    assert confirm_run(service, stale).json()["error_code"] == "CANONICAL_REQUIRED"
    evidence(tmp_path, "formal-receipt.json", {"exploration": exploration, "preview": formal_preview, "pending": formal,
             "approved": approved, "formal": formal_done, "acceptance": receipt, "logs": logs,
             "non_estimable": failed, "synthetic_negative_result": synthetic_result, "synthetic_denial": denied.json(),
             "delegate_cannot_confirm": True, "revoked_grant_cannot_confirm": True, "new_head_cannot_confirm_old_run": True})


async def exercise_stata_mcp(service, request, token):
    params = mcp.StdioServerParameters(command=sys.executable, args=["-m", "argoism.mcp_server", "--url", service.base, "--stata"],
                                       env={"ARGOISM_DELEGATE_TOKEN": token})
    async with mcp.Client(params, read_timeout_seconds=45) as client:
        names = sorted(tool.name for tool in (await client.list_tools()).tools)
        assert "stata_ols" in names and "stata_configure" not in names and "run_confirm" not in names
        action = {"action": "preview", "request": request, "idempotency_key": "b2-mcp-preview"}
        forecast = await client.call_tool("stata_ols", action)
        assert not forecast.is_error, forecast
        previewed = forecast.structured_content or json.loads(forecast.content[0].text)
        assert "csv" not in previewed and "do_file" in previewed
        refused = await client.call_tool("stata_ols", {**action, "request": {**request, "executable": "not-allowed"}})
        assert refused.is_error
        submitted = await client.call_tool("stata_ols", {"action":"submit", "idempotency_key":"b2-mcp-submit",
            "request":{**request, "expected_preview_hash":previewed["preview_hash"]}})
        assert not submitted.is_error, submitted
        run = submitted.structured_content or json.loads(submitted.content[0].text)
        return {"tools": names, "preview": previewed, "run": run, "arbitrary_executable_denied": True}


def paused_native(service, run):
    deadline = time.monotonic() + 12
    root = service.root / "jobs" / run["run_id"]
    while time.monotonic() < deadline:
        for path in root.glob("stata-batch-*/native.pid"):
            try:
                child = psutil.Process(int(path.read_text(encoding="ascii")))
                assert "stata" in child.name().lower()
                child.suspend()
                return child
            except (FileNotFoundError, ValueError, psutil.NoSuchProcess):
                continue
        time.sleep(.008)
    pytest.fail("The real Stata process was never observed")


def assert_no_publication(service, run, event):
    rid = run["run_id"]
    result = ok(service.request("GET", f"/runs/{rid}/results"))
    assert "receipt_hash" not in result and "result" not in result
    job = service.root / "jobs" / rid
    assert not list(job.glob("stata-batch-*"))
    with Ledger(service.root).connection() as sql:
        assert sql.execute("SELECT COUNT(*) FROM run_artifacts WHERE run_id=?", (rid,)).fetchone()[0] == 0
        assert sql.execute("SELECT COUNT(*) FROM audit_events WHERE target_ref=? AND event_type=?", (rid,event)).fetchone()[0] == 1


def test_stata_workbench_recovery(tmp_path):
    from test_cda import prepare_f1, report

    baseline = "0cececcb2cd28d774194cdc393d9e18d3b96c2fc"
    old_checkout = tmp_path / "b1-source"
    old_checkout.mkdir()
    archive = tmp_path / "b1.tar"
    subprocess.run(["git", "archive", "--format=tar", "--output", str(archive), baseline], check=True, timeout=20)
    with tarfile.open(archive) as stream:
        stream.extractall(old_checkout, filter="data")
    root = tmp_path / "upgrade-instance"
    with start(root, tmp_path / "b1-server.log", cwd=old_checkout) as legacy:
        assert ok(legacy.request("GET", "/health", token=False))["enabled_features"] == ["P0b-B1-CDA"]
        owner, old_access, _, _, old_alignment = prepare_f1(legacy)
        old_report = ok(report(legacy, old_alignment["alignment_id"], old_access))
        legacy_data = dataset(legacy)
        active = session(legacy, legacy_data)
        scope = selector()
        put_script(legacy, active)
        old_cp = freeze(legacy, active)
        old_request = prepare_body(active, legacy_data, grant(legacy, active, legacy_data, owner, scope), scope)
        old_run = completed(legacy, call(legacy, "/runs", run_payload(legacy, active, old_cp, old_request)))
        original = fixture("original.dta")
        original_token = ok(stage_file(legacy, original, "original.dta"))["file_token"]
        old_dta = call(legacy, "/datasets/import", import_request(original_token, name="B1 D0 原件", dta=True))

    def read_legacy(service):
        assert ok(report(service, old_alignment["alignment_id"], old_access)) == old_report
        obtained = ok(service.request("GET", f"/runs/{old_run['run_id']}/results"))
        assert obtained == old_run

    path = tmp_path / "b2-evidence"
    config = {"ARGOISM_STATA_TIMEOUT_SECONDS": "8"}
    with start(root, tmp_path / "server.log", environment=config) as service:
        read_legacy(service)
        upgraded_dta = call(service, f"/snapshots/{old_dta['snapshot_id']}/stata-dictionary", {})
        assert upgraded_dta["source_sha256"] == sha(original)
        chrome = subprocess.run(["node", "frontend/stata-e2e.mjs"], capture_output=True, text=True, encoding="utf-8",
            timeout=150, env={**os.environ, "ARGOISM_URL": service.base, "ARGOISM_OWNER_TOKEN": service.token,
                              "ARGOISM_STATA_EVIDENCE": str(path)})
        assert chrome.returncode == 0, chrome.stderr.replace(service.token, "[REDACTED]")
        workbench = json.loads((path / "workbench.json").read_text(encoding="utf-8"))
        formal_run = ok(service.request("GET", f"/runs/{workbench['formal']}/results"))
        assert formal_run["human_decision"] == "accepted"
        body = {**workbench["input"], "outcome":"resident_population", "predictor":"post2020", "cluster":"area_id"}
        entry = tmp_path / "stata-request.json"
        entry.write_text(json.dumps(body), encoding="utf-8")
        environment = cli(service, "stata", "detect")
        assert environment["completion_verified"]
        previewed = cli(service, "stata", "preview", "--body", str(entry))
        cli_run = cli(service, "stata", "run", "--body", str(entry), "--key", "b2-cli-run")
        assert completed(service, cli_run)["result"]["observations"] == 102
        assert cli(service, "run", "results", cli_run["run_id"])["stata_lock"]["preview_hash"] == previewed["preview_hash"]

        member = delegation(service, body["session_id"], ["catalog", "data", "run"])
        narrow_grant = call(service, "/grants", {"session_id":body["session_id"], "snapshot_id":body["snapshot_id"],
            "principal_id":member["principal_id"], "selector":body["selector"], "capability":"compute",
            "purpose":body["selector"]["purpose"], "destination":"local", "expires_at":now(1800)})
        scoped = {**body, "mode":"formal", "grant_id":narrow_grant["grant_id"]}
        token = member["delegate_token"]
        mcp_result = asyncio.run(exercise_stata_mcp(service, scoped, token))
        assert mcp_result["run"]["state"] == "awaiting_owner_confirmation"
        call(service, f"/delegations/{member['delegation_id']}/revoke", {})
        assert service.request("POST", "/stata/runs", token=token, json=scoped).status_code == 401
        evidence(tmp_path, "mcp-and-cli.json", {"mcp":mcp_result, "delegate_revoked_status":401, "cli_run":cli_run,
                                                "cli_preview":previewed, "environment":environment})

        running = call(service, "/stata/runs", body, key="native-active-cancel")
        halted = paused_native(service, running)
        later = call(service, "/stata/runs", body, key="native-queue-cancel")
        assert later["state"] == "ready"
        ready_cancelled = call(service, f"/runs/{later['run_id']}/cancel", {})
        stopped = call(service, f"/runs/{running['run_id']}/cancel", {}, key="cancel-running")
        halted.wait(timeout=5)
        assert not halted.is_running() and stopped["terminal_reason"] == "cancelled_by_request" and not ready_cancelled["started_at"]
        assert call(service, f"/runs/{running['run_id']}/cancel", {}, key="cancel-running")["ended_at"] == stopped["ended_at"]
        assert_no_publication(service, running, "run_cancelled")
        assert_no_publication(service, later, "run_cancelled")

        slow = call(service, "/stata/runs", body, key="native-timeout")
        timed_process = paused_native(service, slow)
        timed = await_run_state(service, slow, "failed")
        timed_process.wait(timeout=5)
        assert timed["terminal_reason"] == "stata_timeout" and not timed_process.is_running()
        assert_no_publication(service, slow, "run_failed")

        interrupted = call(service, "/stata/runs", body, key="native-interruption")
        orphan = paused_native(service, interrupted)
        parent = orphan.parent()
        parent.kill()
        parent.wait(timeout=8)
        orphan.wait(timeout=8)
        assert not orphan.is_running()

    with start(root, tmp_path / "restarted.log", environment=config) as restarted:
        recovered = await_run_state(restarted, interrupted, "failed")
        assert recovered["terminal_reason"] == "interrupted_on_restart"
        assert call(restarted, "/stata/runs", body, key="native-interruption") == recovered
        assert_no_publication(restarted, interrupted, "run_failed")
        assert completed(restarted, call(restarted, "/stata/runs", body))["result"]["clusters"] == 51
        read_legacy(restarted)
        backup = call(restarted, "/backups", {})
        destination = tmp_path / "empty-restored"
        restore = cli(restarted, "backup", "restore", str(root / backup["backup_path"]), str(destination))

    with start(destination, tmp_path / "restored.log") as restored:
        read_legacy(restored)
        assert ok(restored.request("GET", f"/runs/{workbench['formal']}/results")) == formal_run
        assert ok(restored.request("GET", f"/snapshots/{old_dta['snapshot_id']}/stata-dictionary")) == upgraded_dta
        redetected = cli(restored, "stata", "detect")
        assert redetected["version"] == environment["version"]
        new_run = completed(restored, call(restored, "/stata/runs", body))
        assert new_run["result"]["sample_keys_sha256"] == formal_run["result"]["sample_keys_sha256"]

    evidence(tmp_path, "recovery.json", {"b1_commit":baseline, "b1_python_receipt":old_run["receipt_hash"],
             "b1_alignment_id":old_alignment["alignment_id"], "b1_dta_sha256":upgraded_dta["source_sha256"],
             "cancellation":stopped, "queued_cancellation":ready_cancelled, "cancelled_pid":halted.pid,
             "timeout":timed, "timeout_pid":timed_process.pid, "interrupted":recovered, "interrupted_pid":orphan.pid,
             "processes_exited":True, "partial_outputs_published":0, "backup":backup, "restore":restore,
             "restored_formal":formal_run, "restored_new_run":new_run})
