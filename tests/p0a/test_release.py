import concurrent.futures
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import stat
from threading import Barrier

import psutil
import pytest

from argoism.core import Ledger
from argoism.storage import DvcBackend
from conftest import start
from support import CSV, call, dataset, delegate, fixture, import_request, ok, stage_file


def test_install_personal(service):
    first = service.init()
    assert service.init() == first
    assert first["profile"] == "P-Public"
    health = service.request("GET", "/health", token=False).json()
    assert health["disabled_profiles"] == ["P-Secure"]
    assert health["disabled_access_tiers"] == ["A1", "A2", "A3"]
    denied = service.request("POST", "/spaces/init", token=False,
                             json={"space_name": "restricted", "profile": "P-Secure"})
    assert denied.status_code == 403
    parent = psutil.Process(service.process.pid)
    listeners = [socket.laddr.ip for proc in [parent, *parent.children(recursive=True)]
                 for socket in proc.net_connections(kind="tcp") if socket.status == psutil.CONN_LISTEN]
    assert listeners == ["127.0.0.1"]
    assert list(service.root.glob("*.sqlite")) == [service.root / "argoism.sqlite"]
    with Ledger(service.root).connection() as sql:
        tables = {row[0] for row in sql.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert tables == {
            "alembic_version", "principals", "research_sessions", "session_bindings", "delegations",
            "staged_uploads", "datasets", "dataset_snapshots", "dataset_heads", "storage_objects",
            "snapshot_files", "catalog_search_index", "data_grants", "change_revisions", "review_decisions",
            "workspaces", "workspace_checkpoints", "runs", "run_inputs", "run_artifacts", "acceptance_receipts",
            "audit_events", "operation_journal",
            "variable_revisions", "snapshot_columns", "lineage_edges", "research_structures", "research_candidates",
            "mixed_records", "mixed_outputs",
            "members", "assignments", "task_identities", "submissions", "opinions", "sync_outbox", "node_inbox",
        }
        assert sql.execute("SELECT id FROM principals WHERE kind='owner'").fetchone()[0] == first["owner_id"]
        assert sql.execute("SELECT count(*) FROM principals WHERE kind='owner'").fetchone()[0] == 1
        assert sql.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0006_team"
        assert {"cancel_requested_at", "terminal_reason"} <= {row["name"] for row in sql.execute("PRAGMA table_info(runs)")}
        assert sql.execute("PRAGMA foreign_key_check").fetchall() == []
    print("A-01 loopback listener, original 22 and exact 14 added business tables, owner replay, phase gate")


def describe(service, snapshot_id, **options):
    return ok(service.request("GET", f"/snapshots/{snapshot_id}", **options))


def draft(service, original, kind, **fields):
    return call(service, "/changes", {"dataset_id": original["dataset_id"], "base_snapshot_id": original["snapshot_id"],
                                      "kind": kind, "reason": "复核虚构样本", **fields})["candidate_id"]


def patch(service, original, value=220):
    return draft(service, original, "patch",
                 patch_or_file_token=[{"key": {"city_id": "C02", "year": 2021}, "column": "gdp", "value": value}])


def preview(service, change):
    result = call(service, f"/changes/{change}/preview", {})
    assert result["validation_status"] == "validated"
    assert len(result["bound_hash"]) == len(result["manifest_hash"]) == len(result["diff_hash"]) == 64
    return result


def confirm_payload(source, result):
    return {"expected_base": source["snapshot_id"], "expected_hash": result["bound_hash"], "reason": "确认预演"}


def confirm(service, change, payload, **options):
    return service.request("POST", f"/changes/{change}/confirm", json=payload, **options)


def backend(service):
    with Ledger(service.root).connection() as sql:
        domain = sql.execute("SELECT namespace_id FROM principals WHERE kind='owner'").fetchone()[0]
    return DvcBackend(service.root / "data", domain, "standard")


def authority(service, snapshot):
    entry = describe(service, snapshot)["files"][0]
    body = backend(service).remote_blob(entry["sha256"]).read_bytes()
    assert sha256(body).hexdigest() == entry["sha256"]
    return body


def test_import_and_restore(service):
    service.init()
    for tier in ("A1", "A2", "A3"):
        response = stage_file(service, tier=tier)
        assert response.status_code == 403 and response.json()["error_code"] == "CONSENT_RESTRICTED"
    assert not (service.root / "data/staging").exists()
    original = dataset(service)
    base_id = original["snapshot_id"]
    assert authority(service, base_id) == CSV
    assert len(CSV.splitlines()) == 5 and CSV.splitlines()[-1] == b"C02,2021,,21"
    for body in (CSV + b"C01,2020,999,10\n", CSV.replace(b"C01,2020", b",2020")):
        staged = ok(stage_file(service, body))
        response = service.request("POST", "/datasets/import", json=import_request(staged["file_token"]))
        assert response.status_code == 422 and response.json()["error_code"] == "INVALID_DATASET"
    original_dta = fixture("original.dta")
    handle = ok(stage_file(service, original_dta, "original.dta"))
    assert handle["sha256"] == "50b7b3ac8626887c86a9b517d5c3e23075c72ee122b5282fda01ff7f522c3206"
    dta = call(service, "/datasets/import", import_request(handle["file_token"], dta=True))
    assert describe(service, dta["snapshot_id"])["columns"] == []
    assert authority(service, dta["snapshot_id"]) == original_dta
    assert service.request("POST", "/datasets/import", json=import_request(handle["file_token"])).status_code == 409

    change = patch(service, original)
    newer = ok(confirm(service, change, confirm_payload(original, preview(service, change))))
    target = call(service, f"/datasets/{original['dataset_id']}/restore-candidate",
                  {"target_snapshot_id": base_id, "current_base": newer["snapshot_id"]})["candidate_id"]
    viewed = preview(service, target)
    assert viewed["diff"]["cells"] == [
        {"operation": "update", "key": {"city_id": "C02", "year": 2021}, "column": "gdp", "old": 220, "new": None}
    ]
    restored = ok(confirm(service, target, confirm_payload(newer, viewed)))
    assert restored["version"] == 3
    assert authority(service, restored["snapshot_id"]) == CSV
    assert describe(service, restored["snapshot_id"])["parent_id"] == newer["snapshot_id"]
    assert authority(service, base_id) == CSV

    digest = sha256(CSV).hexdigest()
    blob = backend(service).remote_blob(digest)
    blob.chmod(stat.S_IREAD | stat.S_IWRITE)
    blob.write_bytes(b"x" + CSV[1:])
    tampered = service.request("GET", f"/snapshots/{base_id}")
    assert tampered.status_code == 409 and tampered.json()["error_code"] == "STORAGE_INTEGRITY"
    rejected_restore = service.request("POST", f"/datasets/{original['dataset_id']}/restore-candidate",
                                       json={"target_snapshot_id": base_id, "current_base": restored["snapshot_id"]})
    assert rejected_restore.status_code == 409
    blob.write_bytes(CSV)
    print(f"A-02 V1 and restored V3 CSV SHA-256 {digest}, DTA SHA-256 {handle['sha256']}; classification and tamper denied")


def test_catalog_semantics(service):
    service.init()
    original = dataset(service)
    old_id = original["snapshot_id"]
    old = describe(service, old_id)
    token = delegate(service, old_id)
    hidden = dataset(service, name="未授权资产", body=CSV.replace(b",100,", b",101,"))
    with Ledger(service.root).connection() as sql:
        assert sql.execute("SELECT count(*) FROM delegations WHERE token_digest=?", (sha256(token.encode()).hexdigest(),)).fetchone()[0] == 1
    for credential in (None, "x" * 43):
        assert service.request("GET", "/datasets", token=credential).status_code == 401
    match = ok(service.request("GET", "/datasets", token=token, params={"query": "地区生产总值"}))["matches"]
    assert [row["dataset_id"] for row in match] == [original["dataset_id"]]
    assert ok(service.request("GET", "/datasets", token=token, params={"query": "未授权资产"}))["matches"] == []
    assert service.request("GET", f"/snapshots/{hidden['snapshot_id']}", token=token).status_code == 404
    assert service.request("GET", "/snapshots/missing", token=token).status_code == 404

    change = draft(service, original, "metadata_only", columns_meta={"gdp": {"aliases": ["地区生产总值", "经济总量"],
                                                                           "definition": "地区经济产出"}})
    result = preview(service, change)
    assert result["diff"]["file"] is None and result["diff"]["cells"] == []
    assert result["diff"]["metadata"][0]["column"] == "gdp"
    assert result["diff"]["metadata"][0]["fields"]["aliases"]["old"] == ["地区生产总值"]
    published = ok(confirm(service, change, confirm_payload(original, result)))
    new = describe(service, published["snapshot_id"])
    assert old["dictionary_hash"] != new["dictionary_hash"]
    assert old["files"] == new["files"]
    assert describe(service, old_id) == old
    found = ok(service.request("GET", "/datasets", params={"query": "经济总量"}))["matches"]
    assert [row["variable_id"] for row in found] == [match[0]["variable_id"]]
    assert ok(service.request("GET", "/datasets", token=token, params={"query": "经济总量"}))["matches"] == []
    with Ledger(service.root).connection() as sql:
        assert sql.execute("SELECT count(*) FROM storage_objects WHERE id=?", (new["files"][0]["object_id"],)).fetchone()[0] == 1
    print(f"A-03 reused {old['files'][0]['sha256']}; dictionary {old['dictionary_hash']} → {new['dictionary_hash']}")


def test_owner_confirm_pr(service):
    service.init()
    original = dataset(service)
    token = delegate(service, original["snapshot_id"])
    change = patch(service, original)
    file_body = CSV.replace(b",100,", b",101,")
    file_token = ok(stage_file(service, file_body))["file_token"]
    replacement = draft(service, original, "file", file_token=file_token)
    file_diff = preview(service, replacement)
    assert file_diff["diff"]["cells"] == [
        {"operation": "update", "key": {"city_id": "C01", "year": 2020}, "column": "gdp", "old": 100, "new": 101}
    ]
    viewed = preview(service, change)
    assert viewed["diff"]["cells"] == [
        {"operation": "update", "key": {"city_id": "C02", "year": 2021}, "column": "gdp", "old": None, "new": 220}
    ]
    with Ledger(service.root).connection() as sql:
        upload = sql.execute("SELECT staged_path FROM staged_uploads WHERE file_token=?", (file_token,)).fetchone()
    staged_path = service.root / "data" / upload[0]
    staged_path.write_bytes(file_body.replace(b",101,", b",102,"))
    refused = confirm(service, replacement, confirm_payload(original, file_diff))
    assert refused.status_code == 409 and refused.json()["error_code"] == "STORAGE_INTEGRITY"
    staged_path.write_bytes(file_body)
    body = confirm_payload(original, viewed)
    assert confirm(service, change, body, token=token).status_code == 403
    assert confirm(service, change, {**body, "role": "owner"}, token=token).status_code == 422
    bad = confirm(service, change, {**body, "expected_hash": "0" * 64})
    assert bad.status_code == 409 and bad.json()["error_code"] == "PREVIEW_MISMATCH"
    published = ok(confirm(service, change, body, key="approve-patch"))
    assert ok(confirm(service, change, body, key="approve-patch")) == published
    key_mismatch = confirm(service, change, {**body, "reason": "changed"}, key="approve-patch")
    assert key_mismatch.status_code == 409 and key_mismatch.json()["error_code"] == "IDEMPOTENCY_CONFLICT"
    with Ledger(service.root).connection() as sql:
        assert sql.execute("SELECT version FROM dataset_snapshots ORDER BY version").fetchall()[-1][0] == 2
        assert sql.execute("SELECT count(*) FROM dataset_snapshots").fetchone()[0] == 2
        assert sql.execute("SELECT count(*) FROM review_decisions").fetchone()[0] == 1
    assert authority(service, published["snapshot_id"]) == CSV.replace(b"C02,2021,,21", b"C02,2021,220,21")
    assert authority(service, original["snapshot_id"]) == CSV
    obsolete = confirm(service, replacement, confirm_payload(original, file_diff))
    assert obsolete.status_code == 409 and obsolete.json()["error_code"] == "NEEDS_REBASE"
    new_upload = ok(stage_file(service, file_body))["file_token"]
    new_file = draft(service, {**original, "snapshot_id": published["snapshot_id"]}, "file", file_token=new_upload)
    final = ok(confirm(service, new_file, confirm_payload(published, preview(service, new_file))))
    assert authority(service, final["snapshot_id"]) == file_body
    print(f"A-04 patch, file, owner checks and idempotency verified; approval bound hash {viewed['bound_hash']}")


def test_concurrent_publish_recovery(tmp_path):
    import sys
    import time

    root = tmp_path / "instance"
    with start(root, tmp_path / "race.log") as service:
        service.init()
        original = dataset(service)
        candidates = [patch(service, original, value) for value in (220, 221)]
        decisions = [confirm_payload(original, preview(service, candidate)) for candidate in candidates]

        # Independent connections from the same production Ledger factory observe the same committed baseline.
        factory = Ledger(root)
        with factory.connection() as left, factory.connection() as right:
            assert left is not right
            assert [c.execute("PRAGMA foreign_keys").fetchone()[0] for c in (left, right)] == [1, 1]
            assert [c.execute("SELECT snapshot_id FROM dataset_heads").fetchone()[0] for c in (left, right)] == [
                original["snapshot_id"], original["snapshot_id"]
            ]
        barrier = Barrier(2)

        def race(index):
            import requests

            headers = {"Authorization": f"Bearer {service.token}", "Idempotency-Key": f"race-{index}"}
            with requests.Session() as client:
                client.trust_env = False
                barrier.wait(timeout=5)
                return client.post(f"{service.base}/changes/{candidates[index]}/confirm",
                                   headers=headers, json=decisions[index], timeout=100)

        with concurrent.futures.ThreadPoolExecutor(2) as executor:
            results = list(executor.map(race, range(2)))
        assert sorted(response.status_code for response in results) == [200, 409]
        committed = next(result.json() for result in results if result.ok)
        loser = next(i for i, response in enumerate(results) if not response.ok)
        assert results[loser].json()["error_code"] == "NEEDS_REBASE"
        assert ok(confirm(service, candidates[1 - loser], decisions[1 - loser], key=f"race-{1 - loser}")) == committed
        with factory.connection() as sql:
            assert sql.execute("SELECT state FROM change_revisions WHERE id=?", (candidates[loser],)).fetchone()[0] == "needs_rebase"
            assert sql.execute("SELECT count(*) FROM review_decisions").fetchone()[0] == 1
        other = dataset(service, name="other")
        with factory.connection() as sql:
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
                sql.execute("UPDATE dataset_heads SET snapshot_id=? WHERE dataset_id=?",
                            (other["snapshot_id"], original["dataset_id"]))
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                sql.execute("UPDATE dataset_snapshots SET parent_id=NULL WHERE id=?", (committed["snapshot_id"],))
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
                sql.execute("UPDATE dataset_snapshots SET parent_id=? WHERE id=?",
                            (other["snapshot_id"], committed["snapshot_id"]))
        crash_base = {**original, "snapshot_id": committed["snapshot_id"]}
        crash_candidate = patch(service, crash_base, 222)
        crash_body = confirm_payload(crash_base, preview(service, crash_candidate))

    marker = tmp_path / "after-object.json"
    hook_command = [sys.executable, "-c",
                    "import runpy; runpy.run_path('tests/p0a/crash_server.py', run_name='__main__')",
                    str(root), str(marker)]
    with start(root, tmp_path / "interrupted.log", command=hook_command) as interrupted:
        with concurrent.futures.ThreadPoolExecutor(1) as executor:
            response = executor.submit(confirm, interrupted, crash_candidate, crash_body, key="crash-retry")
            try:
                deadline = time.monotonic() + 40
                while not marker.is_file() and not response.done() and time.monotonic() < deadline:
                    time.sleep(0.05)
                assert marker.is_file(), "Confirm did not reach the before-commit barrier"
                interrupted_info = json.loads(marker.read_text(encoding="utf-8"))
                assert interrupted_info["candidate_id"] == crash_candidate
                stored = backend(interrupted).remote_blob(interrupted_info["sha256"])
                assert sha256(stored.read_bytes()).hexdigest() == interrupted_info["sha256"]
                with factory.connection() as sql:
                    assert sql.execute("SELECT state,stage FROM operation_journal WHERE id=?",
                                       (interrupted_info["operation_id"],)).fetchone()[:] == ("pending", "prepared")
                    assert sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?",
                                       (original["dataset_id"],)).fetchone()[0] == committed["snapshot_id"]
                    assert sql.execute("SELECT 1 FROM review_decisions WHERE change_revision_id=?",
                                       (crash_candidate,)).fetchone() is None
            finally:
                processes = psutil.Process(interrupted.process.pid)
                for child in reversed(processes.children(recursive=True)):
                    child.kill()
                if interrupted.process.poll() is None:
                    interrupted.process.kill()
                interrupted.process.wait(timeout=12)
            import requests

            with pytest.raises(requests.ConnectionError):
                response.result(timeout=15)
            assert interrupted.process.returncode != 0
            print(f"A-05 terminated server PID {interrupted_info['pid']} exit {interrupted.process.returncode} "
                  f"after DVC wrote {interrupted_info['sha256']}")

    with start(root, tmp_path / "restarted.log") as recovered:
        with factory.connection() as sql:
            assert sql.execute("SELECT created_from_revision FROM dataset_snapshots WHERE created_from_revision=?",
                               (crash_candidate,)).fetchall() == []
            assert sql.execute("SELECT count(*) FROM storage_objects WHERE sha256=?",
                               (interrupted_info["sha256"],)).fetchone()[0] == 0
        released = ok(confirm(recovered, crash_candidate, crash_body, key="crash-retry"))
        assert ok(confirm(recovered, crash_candidate, crash_body, key="crash-retry")) == released
        assert released["version"] == 3 and recovered.process.pid != interrupted.process.pid
        assert authority(recovered, released["snapshot_id"]) == CSV.replace(b"C02,2021,,21", b"C02,2021,222,21")
        assert authority(recovered, original["snapshot_id"]) == CSV
        with factory.connection() as sql:
            assert sql.execute("PRAGMA foreign_key_check").fetchall() == []
            assert sql.execute("SELECT count(*) FROM review_decisions WHERE change_revision_id=?",
                               (crash_candidate,)).fetchone()[0] == 1
            assert sql.execute("SELECT state,stage FROM operation_journal WHERE id=?",
                               (interrupted_info["operation_id"],)).fetchone()[:] == ("succeeded", "committed")
        print("A-05 race one winner / one NEEDS_REBASE. No partial SQL after process death; restarted through same operation.")


def test_replacement_preview_new_alphanumeric_key(service):
    service.init()
    base = b"city_id,year,gdp\n1,2020,100\n2,2020,200\n"
    original = dataset(service, base)
    token = ok(stage_file(service, base.replace(b"2,2020,200\n", b"C03,2020,300\n")))["file_token"]
    candidate = draft(service, original, "file", file_token=token)
    result = preview(service, candidate)
    assert any(row["operation"] == "insert" and row["key"] == {"city_id": "C03", "year": 2020}
               for row in result["diff"]["cells"])
    assert any(row["operation"] == "delete" and row["key"] == {"city_id": 2, "year": 2020}
               for row in result["diff"]["cells"])

from a2_cases import (test_delegate_and_profile, test_run_checkpoint, test_formal_rerun,
                      test_backup_restore_audit)

from a10_cases import test_personal_e2e_harness_gui
