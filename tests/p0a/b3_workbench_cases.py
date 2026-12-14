import asyncio
import csv
from io import StringIO
import json
import os
import shutil
import subprocess
import tarfile

from a10_cases import cli
from a2_cases import completed, freeze, put_script, run_payload, stdio
from a2_support import delegation, grant, prepare_body, selector, session
from argoism.core import Ledger, sha
from argoism.format_dta import compare
from argoism.stata import find_stata
from b3_support import evidence
from conftest import start
from support import call, dataset, fixture, import_request, ok, stage_file
from test_release import confirm, confirm_payload, draft, patch, preview
from test_stata import PANEL, PANEL_COLUMNS


BASELINE = "0223453f84e05af4df225c5f00068be59fcf2fd1"


def snapshot(service, identifier):
    return ok(service.request("GET", f"/snapshots/{identifier}"))


def results(service, identifier):
    return ok(service.request("GET", f"/runs/{identifier}/results"))


def workbench_recovery(tmp_path, xlsx_bytes, json_rows, rows):
    archive = tmp_path / "baseline.tar"
    checkout = tmp_path / "baseline"
    checkout.mkdir()
    subprocess.run(["git", "archive", f"--output={archive}", BASELINE], check=True, timeout=20)
    with tarfile.open(archive) as stream:
        stream.extractall(checkout, filter="data")
    root = tmp_path / "upgrade-instance"
    with start(root, tmp_path / "b2-server.log", cwd=checkout) as legacy:
        owner = legacy.init()["owner_id"]
        old = dataset(legacy)
        change = patch(legacy, old)
        newer = ok(confirm(legacy, change, confirm_payload(old, preview(legacy, change))))
        original = fixture("original.dta")
        upload = ok(stage_file(legacy, original, "original.dta"))["file_token"]
        dta = call(legacy, "/datasets/import", import_request(upload, name="B2 F2 DTA 原件", dta=True))
        active = session(legacy, old)
        scope = selector("C01")
        put_script(legacy, active)
        cp = freeze(legacy, active)
        request = prepare_body(active, old, grant(legacy, active, old, owner, scope), scope)
        old_run = completed(legacy, call(legacy, "/runs", run_payload(legacy, active, cp, request)))
        history = [snapshot(legacy, item["snapshot_id"]) for item in (old, newer, dta)]

    def check_history(service):
        for item in history:
            assert snapshot(service, item["snapshot_id"]) == item
        assert results(service, old_run["run_id"]) == old_run

    path = tmp_path / "b3-evidence"
    source_rows = [(row["area_id"], int(row["year"]), int(row["resident_population"]), int(row["post2020"]))
                   for row in csv.DictReader(StringIO(fixture(PANEL).decode("utf-8-sig")))]
    workbook = tmp_path / "census.xlsx"
    workbook.write_bytes(xlsx_bytes(source_rows, fields=PANEL_COLUMNS))
    with start(root, tmp_path / "server.log") as service:
        check_history(service)
        chrome = subprocess.run(["node", "frontend/formats-e2e.mjs"], capture_output=True, text=True,
            encoding="utf-8", timeout=150, env={**os.environ, "ARGOISM_URL":service.base,
            "ARGOISM_OWNER_TOKEN":service.token, "ARGOISM_FORMATS_EVIDENCE":str(path),
            "ARGOISM_FORMATS_WORKBOOK":str(workbook), "ARGOISM_LEGACY_DTA":dta["snapshot_id"]})
        assert chrome.returncode == 0, chrome.stderr.replace(service.token, "[REDACTED]")
        workbench = json.loads((path / "workbench.json").read_text(encoding="utf-8"))
        formal = results(service, workbench["formal"])
        assert formal["human_decision"] == "accepted"
        converted = workbench["converted"]
        report = cli(service, "formats", "verify-stata", converted)
        exported = tmp_path / "exported-original.dta"
        cli(service, "formats", "export", dta["snapshot_id"], str(exported))
        assert exported.read_bytes() == original
        rebuilt = tmp_path / "exported-rebuilt.dta"
        cli(service, "formats", "export", converted, str(rebuilt), "--rebuilt")
        source = tmp_path / "cities.jsonl"
        source.write_bytes(json_rows())
        staged = cli(service, "file", "stage", str(source), "--synthetic")
        body_path = tmp_path / "request.json"
        body = {"file_token":staged["file_token"], "name":"CLI typed cities", "source_note":"Synthetic cities",
                "synthetic":True, "options":{"key_fields":["city_id","year"],"partition_by":"year"}}
        body_path.write_text(json.dumps(body), encoding="utf-8")
        checked = cli(service, "formats", "preview", "--body", str(body_path))
        body_path.write_text(json.dumps({**body,"expected_hash":checked["expected_hash"]}), encoding="utf-8")
        cities = cli(service, "formats", "confirm", "--body", str(body_path), "--key", "cli-formats-confirm")
        replacement = tmp_path / "revised.jsonl"
        replacement.write_bytes(json_rows([*rows[:-1], ("C02",2021,220)]))
        staged = cli(service, "file", "stage", str(replacement), "--synthetic")
        candidate = draft(service, cities, "file", patch_or_file_token=staged["file_token"])
        difference = preview(service, candidate)
        assert sum(part["reused"] for part in difference["diff"]["partitions"]) == 1
        publication = ok(confirm(service, candidate, confirm_payload(cities, difference)))
        cities2 = snapshot(service, publication["snapshot_id"])
        typed = [snapshot(service, identifier) for identifier in
                 (cities["snapshot_id"], cities2["snapshot_id"], converted, workbench["census"])]
        active = session(service, cities2)
        member = delegation(service, active["session_id"])
        token = member["delegate_token"]
        allowed = selector("C01")
        grant_id = grant(service, active, cities2, member["principal_id"], allowed, "download")
        authorized = prepare_body(active, cities2, grant_id, allowed)
        denied = prepare_body(active, cities2, grant_id, selector("C02"))
        mcp_names, mcp = asyncio.run(stdio(service, token, [
            ("dataset_prepare_input", {**authorized,"idempotency_key":"b3-browser-test"}, True),
            ("dataset_prepare_input", {**denied,"idempotency_key":"b3-browser-denied"}, False)]))
        assert "C01,2021,110" in mcp[0]["csv"] and "C02" not in mcp[0]["csv"]
        denied_http = service.request("POST", "/inputs/prepare", token=token, json=denied)
        assert mcp[1] is None and denied_http.status_code == 403
        backup = cli(service, "backup", "create")
        backup_path = root / backup["backup_path"]
        destination = tmp_path / "empty-restored"
        restored = cli(service, "backup", "restore", str(backup_path), str(destination))
        assert restored["verified_objects"] >= 12
        bad = tmp_path / "damaged-backup"
        shutil.copytree(backup_path, bad)
        with (bad / "argoism.sqlite").open("ab") as stream:
            stream.write(b"invalid")
        rejected_path = tmp_path / "damaged-destination"
        corrupted = cli(service, "backup", "restore", str(bad), str(rejected_path), exit_code=1)
        assert not rejected_path.exists() and "Backup integrity verification failed" in corrupted
        existing = cli(service, "backup", "restore", str(backup_path), str(destination), exit_code=1)
        assert "Restore requires an independent empty directory" in existing

    with start(destination, tmp_path / "restored.log") as recovery:
        check_history(recovery)
        for item in typed:
            assert snapshot(recovery, item["snapshot_id"]) == item
        assert results(recovery, workbench["formal"]) == formal
        assert cli(recovery, "formats", "verify-stata", converted) == report
        new_rebuilt = tmp_path / "restored-rebuilt.dta"
        cli(recovery, "formats", "export", converted, str(new_rebuilt), "--rebuilt")
        restored_image = compare(find_stata(Ledger(destination))[0], tmp_path / "restored-native-compare",
                                 original, new_rebuilt.read_bytes(), ["id"])
        assert restored_image["state"] == "matched"
        body = {**workbench["input"], "outcome":"resident_population", "predictor":"post2020", "cluster":"area_id"}
        body_path.write_text(json.dumps(body), encoding="utf-8")
        again = cli(recovery, "stata", "run", "--body", str(body_path))
        calculated = completed(recovery, again)
        assert calculated["result"] == formal["result"]
    evidence(tmp_path, "upgrade-restore.json", {"baseline":BASELINE, "legacy_snapshots":history, "old_run":old_run,
        "workbench_formal":formal, "workbook_sha256":sha(workbook.read_bytes()), "typed_snapshots":typed,
        "stata_roundtrip":report, "rebuilt_sha256":sha(rebuilt.read_bytes()), "restored_native_compare":restored_image,
        "restored_rebuilt_sha256":sha(new_rebuilt.read_bytes()), "difference":difference,
        "mcp_names":sorted(mcp_names),"authorized_mcp_response":mcp[0],"mcp_scope_error":True,"rejected_rest_response":denied_http.json(),
        "backup":backup,"restore":restored,"corruption_rejected":True,"existing_directory_protected":True,
        "calculation_after_restore":calculated})
