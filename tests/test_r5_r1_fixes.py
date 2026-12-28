"""R5-R1 targeted tests for Blockers A, B, C, D using small synthetic fixtures ONLY.

Covers:
  A. Source (16-col) vs snapshot/dict vs ordered 13-col projection vs final sample identities,
     column reorder, CRLF vs LF, slice/order/dict/projection drift checks.
  B. Atomic real-admission import transaction rollback (zero orphan rows on dict drift & injected fault),
     idempotent same-key replay (200, NOT UPLOAD_CONSUMED), conflicting replay (409), concurrent
     different keys (only 1 snapshot), invalid classification rejection (no silent overwrite),
     and legacy D1 /datasets/import regression.
  C. Strict boolean validation, allow_owner_display=false never flipped to true, dynamic read-time
     enforcement across list/detail/events/bundle (owner_display_disabled, revoked, expired,
     post-restore), delegate summary gating, and production rejection of policy_test_only=True.
  D. GET /api/v1/r5/projects/{pid}/pilots?admission_id=... filtering without unauthorized leaks,
     unique vs multiple grant selection.
"""
import concurrent.futures
from contextlib import contextmanager
import csv
import io
import random
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from argoism import (
    r4_contracts as r4c,
    r5_contracts as r5c,
    r5_pilot,
    r5_preflight,
    r5_routes,
)
from argoism.api import create_app
from argoism.core import Problem, Ledger, now, sha
from argoism.datasets import import_dataset_in_tx
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from tests.test_r2_stage2_twfe import STANDARD_UNITS

EXTRA_COLS = ["hq", "soe", "fixture_padding"]
ALL_16_COLS = [*r5c.ALLOWED_13, *EXTRA_COLS]


def _make_panel_csv(n_firms: int = 36, n_years: int = 6, *, crlf: bool = False, reorder: bool = False) -> bytes:
    rng = random.Random(20261221)
    headers = list(ALL_16_COLS)
    if reorder:
        headers = [headers[1], headers[0], *headers[3:], headers[2]]
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n" if crlf else "\n")
    w.writerow(headers)
    for fi in range(1, n_firms + 1):
        for yi in range(2015, 2015 + n_years):
            vals = {
                "code": str(fi),
                "year": str(yi),
                "TFP_LP": f"{rng.uniform(4.0, 9.0):.6f}",
                "ln数字化转型": f"{rng.uniform(0.0, 5.0):.6f}",
                "size": f"{rng.uniform(19.0, 24.0):.6f}",
                "lage": f"{rng.uniform(1.0, 3.5):.6f}",
                "cflow": f"{rng.uniform(-0.1, 0.3):.6f}",
                "qycs": f"{rng.uniform(0.0, 0.5):.6f}",
                "dual": str(rng.randint(0, 1)),
                "employ": f"{rng.uniform(4.0, 10.0):.6f}",
                "bods": f"{rng.uniform(1.5, 2.5):.6f}",
                "idr": f"{rng.uniform(0.25, 0.5):.6f}",
                "MARKET": f"{rng.uniform(3.0, 11.0):.6f}",
                "hq": f"{rng.uniform(0.0, 1.0):.4f}",
                "soe": str(rng.randint(0, 1)),
                "fixture_padding": "R5_SYNTH_ONLY_NEVER_EXPORT",
            }
            # One missing cell on firm 1 in 2015 so attrition is exercised gently
            if fi == 1 and yi == 2015:
                vals["cflow"] = ""
            w.writerow([vals[h] for h in headers])
    return buf.getvalue().encode("utf-8")


def _hdr(tok: str, key: str | None = None):
    h = {"Authorization": f"Bearer {tok}"}
    if key:
        h["Idempotency-Key"] = key
    return h


def _db_counts(ledger: Ledger):
    with ledger.connection() as sql:
        return {
            "datasets": sql.execute("SELECT COUNT(*) FROM datasets").fetchone()[0],
            "snapshots": sql.execute("SELECT COUNT(*) FROM dataset_snapshots").fetchone()[0],
            "heads": sql.execute("SELECT COUNT(*) FROM dataset_heads").fetchone()[0],
            "search": sql.execute("SELECT COUNT(*) FROM catalog_search_index").fetchone()[0],
            "objects": sql.execute("SELECT COUNT(*) FROM storage_objects").fetchone()[0],
            "consumed_uploads": sql.execute("SELECT COUNT(*) FROM staged_uploads WHERE consumed_at IS NOT NULL").fetchone()[0],
            "admission_records": sql.execute("SELECT COUNT(*) FROM mixed_records WHERE kind=?", (r5c.ADMISSION_KIND,)).fetchone()[0],
        }


@contextmanager
def _make_env(tmp_path: Path):
    inst = tmp_path / "inst"
    app = create_app(inst)
    with TestClient(app) as client:
        sp = client.post("/api/v1/spaces/init", headers={"Idempotency-Key": str(uuid.uuid4())}, json={"space_name": "R5-R1 Unit Space"})
        assert sp.status_code == 200, sp.text
        owner_id = sp.json()["owner_id"]
        owner_tok = (inst / "owner.token").read_text("utf-8").strip()
        assert client.post("/api/v1/research-v3", headers=_hdr(owner_tok, str(uuid.uuid4())), json={"action": "install"}).status_code == 200
        pr = client.post("/api/v1/r4/projects", headers=_hdr(owner_tok, str(uuid.uuid4())), json={
            "title": "R5-R1 Unit Test Project",
            "question": "SPEC-01",
        })
        assert pr.status_code == 200, pr.text
        proj_id = pr.json()["id"]
        yield app.state.ledger, client, owner_tok, owner_id, proj_id


def _valid_sv(name="Argoism Synthetic Policy Double Panel"):
    return {
        "source_name": name,
        "license_basis": "Isolated synthetic verification charter",
        "origin_ref": "synthetic-fixture://panel-16col-v1",
        "non_sensitive_confirmed": True,
        "owner_verified_locally": True,
    }


def _create_test_policy_admission(ledger, owner_id, file_sha, *, dict_hash=None, allow_import=True, allow_compute=True,
                                  allow_owner_display=True, allow_delegate_summary=False, ttl_seconds=3600):
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        return r5c.create_admission(
            ledger, s,
            file_sha256=file_sha,
            dictionary_hash=dict_hash,
            source_verification=_valid_sv(),
            allow_import=allow_import,
            allow_compute=allow_compute,
            allow_owner_display=allow_owner_display,
            allow_delegate_summary=allow_delegate_summary,
            ttl_seconds=ttl_seconds,
            policy_test_only=True,
            label="unit-policy-test",
        )


def _patch_test_only_policy():
    """Pytest-only shim letting policy_test_only=True admissions run through real-admission routes."""
    orig_check = r5c.real_admission_policy_check
    orig_pre = r5c.check_pre_import_admission
    orig_list = r_assets_orig = None

    def _p_check(*args, **kwargs):
        kwargs["allow_test_only_policy"] = True
        return orig_check(*args, **kwargs)

    def _p_pre(*args, **kwargs):
        kwargs["allow_test_only_policy"] = True
        return orig_pre(*args, **kwargs)

    return patch.multiple(
        r5c,
        real_admission_policy_check=_p_check,
        check_pre_import_admission=_p_pre,
    )


def _grant_13(client, owner_tok, owner_id, dataset_id, snapshot_id, *, cols=None, key_filters=None, limit=None, expires_at="2099-01-01T00:00:00+00:00"):
    purpose = "SPEC-01/TFP_LP-PILOT"
    sr = client.post("/api/v1/sessions", headers=_hdr(owner_tok, str(uuid.uuid4())), json={
        "purpose": purpose,
        "exploration_execution_policy": "auto_run_trusted_a0",
        "bindings": [{"dataset_id": dataset_id, "snapshot_id": snapshot_id}],
    })
    assert sr.status_code == 200, sr.text
    sess_id = sr.json()["session_id"]
    gr = client.post("/api/v1/grants", headers=_hdr(owner_tok, str(uuid.uuid4())), json={
        "principal_id": owner_id,
        "session_id": sess_id,
        "snapshot_id": snapshot_id,
        "capability": "compute",
        "purpose": purpose,
        "destination": "local",
        "expires_at": expires_at,
        "selector": {
            "schema_version": 1,
            "type": "table",
            "columns": list(cols if cols is not None else r5c.ALLOWED_13),
            "key_filters": list(key_filters or []),
            "purpose": purpose,
            "destination": "local",
            "limit": limit,
        },
    })
    assert gr.status_code == 200, gr.text
    return sess_id, gr.json()["grant_id"]


def test_blocker_a_four_identities_and_drift_matrix(tmp_path: Path):
    with _make_env(tmp_path) as (ledger, client, tok, owner_id, proj_id):
        _run_test_a(ledger, client, tok, owner_id, proj_id)


def _run_test_a(ledger, client, tok, owner_id, proj_id):
    raw_lf = _make_panel_csv(36, 6, crlf=False, reorder=False)
    raw_crlf = _make_panel_csv(36, 6, crlf=True, reorder=False)
    raw_reord = _make_panel_csv(36, 6, crlf=False, reorder=True)
    raw_sha = sha(raw_lf)
    assert sha(raw_crlf) != raw_sha
    assert sha(raw_reord) != raw_sha

    adm = _create_test_policy_admission(ledger, owner_id, raw_sha)
    with _patch_test_only_policy():
        st = client.post(
            f"/api/v1/r5/admissions/{adm['id']}/stage",
            headers=_hdr(tok, str(uuid.uuid4())),
            files={"file": ("panel16.csv", raw_lf, "text/csv")},
        )
        assert st.status_code == 200, st.text
        imp = client.post(
            f"/api/v1/r5/admissions/{adm['id']}/import",
            headers=_hdr(tok, str(uuid.uuid4())),
            json={
                "file_token": st.json()["file_token"],
                "name": "panel16-unit",
                "key_spec": {"key_fields": ["code", "year"]},
                "columns_meta": {k: {"unit": v} for k, v in STANDARD_UNITS.items()},
                "source_note": "unit fixture",
            },
        )
        assert imp.status_code == 200, imp.text
        ds_id, snap_id = imp.json()["dataset_id"], imp.json()["snapshot_id"]
        assert imp.json()["source_file_sha256"] == raw_sha
        assert imp.json()["source_columns"] == 16

        # Unauthorized real snapshot must NOT leak when admission_id is omitted
        unfilt = client.get(f"/api/v1/r5/projects/{proj_id}/pilots", headers=_hdr(tok)).json()
        assert all(s["synthetic"] is True for s in unfilt["authorized_sources"])

        # Grant exact 13 cols and check filtered discovery
        sess_id, gid1 = _grant_13(client, tok, owner_id, ds_id, snap_id)
        filt = client.get(f"/api/v1/r5/projects/{proj_id}/pilots?admission_id={adm['id']}", headers=_hdr(tok)).json()
        assert any(s["grant_id"] == gid1 and s["evidence_origin"] == "synthetic_policy_test" for s in filt["authorized_sources"])

        # Wrong admission_id yields 0 real eligible grants
        bad_adm = _create_test_policy_admission(ledger, owner_id, sha(raw_crlf))
        filt_bad = client.get(f"/api/v1/r5/projects/{proj_id}/pilots?admission_id={bad_adm['id']}", headers=_hdr(tok)).json()
        assert all(s["synthetic"] is True for s in filt_bad["authorized_sources"])

        # Preview succeeds despite 16-col raw SHA != 13-col projection SHA (both implicit and explicit grant_id!)
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, owner_id))
            pv_imp = r5_pilot.preview_pilot(ledger, s, proj_id, {
                "batch_kind": "real_public_a0",
                "admission_id": adm["id"],
            }, allow_test_only_policy=True)
            assert pv_imp["status"] == "preview", pv_imp
            pv_exp = r5_pilot.preview_pilot(ledger, s, proj_id, {
                "batch_kind": "real_public_a0",
                "admission_id": adm["id"],
                "grant_id": gid1,
            }, allow_test_only_policy=True)
            assert pv_exp["status"] == "preview", pv_exp
            assert pv_imp["expected"] == pv_exp["expected"]

            pl = pv_exp["plan"]
            idents = pl["identities"]
            assert idents["source"]["sha256"] == raw_sha
            assert idents["source"]["columns"] == 16
            assert idents["projection"]["columns_count"] == 13
            assert idents["projection"]["sha256"] != raw_sha
            assert pl["asset"]["file_sha256"] == raw_sha
            assert pl["asset"]["view_hash"] == idents["projection"]["sha256"]
            assert pl["evidence_origin"] == "synthetic_policy_test"

            dplan = r5c.sanitize_pilot_plan_for_delegate(pl)
            assert dplan["schema"] == "r5_delegate_plan.v2"
            assert dplan["identities"]["source"]["sha256"] == raw_sha
            assert dplan["identities"]["projection"]["sha256"] == idents["projection"]["sha256"]

            # Tampered frozen view_hash must fail _recheck_live_permission
            tampered = dict(pl, asset=dict(pl["asset"], view_hash="0" * 64))
            with pytest.raises(Problem) as exc:
                r5_pilot._recheck_live_permission(ledger, s, tampered, allow_test_only_policy=True)
            assert exc.value.status == 409

        # CRLF and column-reordered CSVs MUST be rejected at stage against LF admission SHA
        st_crlf = client.post(
            f"/api/v1/r5/admissions/{adm['id']}/stage",
            headers=_hdr(tok, str(uuid.uuid4())),
            files={"file": ("crlf.csv", raw_crlf, "text/csv")},
        )
        assert st_crlf.status_code == 403 and st_crlf.json()["error_code"] == "REAL_FILE_DRIFT"
        st_reord = client.post(
            f"/api/v1/r5/admissions/{adm['id']}/stage",
            headers=_hdr(tok, str(uuid.uuid4())),
            files={"file": ("reord.csv", raw_reord, "text/csv")},
        )
        assert st_reord.status_code == 403 and st_reord.json()["error_code"] == "REAL_FILE_DRIFT"

        # Second eligible grant triggers AMBIGUOUS_SOURCE when grant_id omitted
        _, gid2 = _grant_13(client, tok, owner_id, ds_id, snap_id)
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, owner_id))
            pv_amb = r5_pilot.preview_pilot(ledger, s, proj_id, {
                "batch_kind": "real_public_a0",
                "admission_id": adm["id"],
            }, allow_test_only_policy=True)
            assert pv_amb["status"] == "block" and pv_amb["code"] == "AMBIGUOUS_SOURCE"

        # Reordered projection columns & row slice rejected
        reord_cols = [r5c.ALLOWED_13[1], r5c.ALLOWED_13[0], *r5c.ALLOWED_13[2:]]
        _, gid_reord_cols = _grant_13(client, tok, owner_id, ds_id, snap_id, cols=reord_cols)
        _, gid_slice = _grant_13(client, tok, owner_id, ds_id, snap_id, limit=50)
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, owner_id))
            b_ord = r5_pilot.preview_pilot(ledger, s, proj_id, {
                "batch_kind": "real_public_a0", "admission_id": adm["id"], "grant_id": gid_reord_cols,
            }, allow_test_only_policy=True)
            assert b_ord["status"] == "block" and b_ord["code"] in ("GRANT_INELIGIBLE", "COLUMNS_MISMATCH")
            b_lim = r5_pilot.preview_pilot(ledger, s, proj_id, {
                "batch_kind": "real_public_a0", "admission_id": adm["id"], "grant_id": gid_slice,
            }, allow_test_only_policy=True)
            assert b_lim["status"] == "block" and b_lim["code"] in ("GRANT_INELIGIBLE", "SLICE_FORBIDDEN")


def test_blocker_b_atomic_import_rollback_idempotency_concurrency_and_legacy(tmp_path: Path):
    with _make_env(tmp_path) as (ledger, client, tok, owner_id, _):
        _run_test_b(ledger, client, tok, owner_id)


def _run_test_b(ledger, client, tok, owner_id):
    raw = _make_panel_csv(32, 4)
    raw_sha = sha(raw)

    # 1) Legacy D1 synthetic import still works unchanged
    st_leg = client.post(
        "/api/v1/uploads/stage?access_tier=A0&synthetic=true",
        headers=_hdr(tok, str(uuid.uuid4())),
        files={"file": ("legacy.csv", raw, "text/csv")},
    )
    assert st_leg.status_code == 200, st_leg.text
    imp_leg = client.post(
        "/api/v1/datasets/import",
        headers=_hdr(tok, str(uuid.uuid4())),
        json={
            "file_token": st_leg.json()["file_token"],
            "name": "legacy-synth",
            "data_layer": "D1",
            "access_tier": "A0",
            "synthetic": True,
            "grain": "panel",
            "key_spec": {"key_fields": ["code", "year"]},
            "source_note": "legacy regression",
        },
    )
    assert imp_leg.status_code == 200, imp_leg.text

    # 2) Dictionary drift MUST roll back completely (ZERO orphan rows across all tables!)
    wrong_dict = "a" * 64
    adm_bad = _create_test_policy_admission(ledger, owner_id, raw_sha, dict_hash=wrong_dict)
    with _patch_test_only_policy():
        st1 = client.post(
            f"/api/v1/r5/admissions/{adm_bad['id']}/stage",
            headers=_hdr(tok, str(uuid.uuid4())),
            files={"file": ("drift.csv", raw, "text/csv")},
        )
        assert st1.status_code == 200, st1.text
        ft1 = st1.json()["file_token"]
        before = _db_counts(ledger)

        # Invalid classification fields rejected (NOT silently overwritten!)
        for bad_override in ({"synthetic": True}, {"access_tier": "A1"}, {"data_layer": "D2"}, {"grain": "opaque"}):
            rb = client.post(
                f"/api/v1/r5/admissions/{adm_bad['id']}/import",
                headers=_hdr(tok, str(uuid.uuid4())),
                json={
                    "file_token": ft1, "name": "bad-cls",
                    "key_spec": {"key_fields": ["code", "year"]},
                    "source_note": "x", **bad_override,
                },
            )
            assert rb.status_code == 422, f"{bad_override} -> {rb.status_code} {rb.text}"

        bad_imp = client.post(
            f"/api/v1/r5/admissions/{adm_bad['id']}/import",
            headers=_hdr(tok, str(uuid.uuid4())),
            json={
                "file_token": ft1,
                "name": "should-rollback",
                "key_spec": {"key_fields": ["code", "year"]},
                "source_note": "drift test",
            },
        )
        assert bad_imp.status_code == 409 and bad_imp.json()["error_code"] == "REAL_DICT_DRIFT", bad_imp.text
        after_fail = _db_counts(ledger)
        assert after_fail == before, f"Orphan state after failed import: before={before} after={after_fail}"

    # 3) Injected pre-commit fault inside after_insert MUST roll back DB completely
    adm_ok = _create_test_policy_admission(ledger, owner_id, raw_sha)
    from argoism.contracts import ImportDataset
    req_fault = ImportDataset.model_validate({
        "file_token": ft1, "name": "fault-rollback", "data_layer": "D1", "access_tier": "A0",
        "synthetic": False, "grain": "panel", "key_spec": {"key_fields": ["code", "year"]},
        "source_note": "fault test",
    })
    before_fault = _db_counts(ledger)
    with pytest.raises(RuntimeError, match="injected pre-commit fault"):
        with ledger.connection(write=True) as sql:
            actor = actor_for(sql, owner_id)
            def _boom(*args, **kwargs):
                raise RuntimeError("injected pre-commit fault")
            import_dataset_in_tx(sql, ledger, actor, str(uuid.uuid4()), req_fault, after_insert=_boom)
    assert _db_counts(ledger) == before_fault

    # 4) Fix & retry succeeds; same-key same-body replay returns original snapshot (200, NOT UPLOAD_CONSUMED);
    #    same-key conflicting body returns 409 IDEMPOTENCY_CONFLICT!
    with _patch_test_only_policy():
        imp_key = f"imp-{uuid.uuid4().hex}"
        imp_body = {
            "file_token": ft1,
            "name": "admitted-clean",
            "key_spec": {"key_fields": ["code", "year"]},
            "source_note": "fix and retry",
        }
        r_ok = client.post(f"/api/v1/r5/admissions/{adm_ok['id']}/import", headers=_hdr(tok, imp_key), json=imp_body)
        assert r_ok.status_code == 200, r_ok.text
        snap_orig = r_ok.json()["snapshot_id"]
        after_ok = _db_counts(ledger)
        assert after_ok["snapshots"] == before_fault["snapshots"] + 1
        assert after_ok["consumed_uploads"] == before_fault["consumed_uploads"] + 1

        # Same key, same body replay -> HTTP 200 & identical snapshot_id!
        r_rep = client.post(f"/api/v1/r5/admissions/{adm_ok['id']}/import", headers=_hdr(tok, imp_key), json=imp_body)
        assert r_rep.status_code == 200, r_rep.text
        assert r_rep.json()["snapshot_id"] == snap_orig
        assert _db_counts(ledger) == after_ok

        # Same key, conflicting body -> 409 IDEMPOTENCY_CONFLICT!
        r_conf = client.post(
            f"/api/v1/r5/admissions/{adm_ok['id']}/import",
            headers=_hdr(tok, imp_key),
            json={**imp_body, "name": "different-name"},
        )
        assert r_conf.status_code == 409 and r_conf.json()["error_code"] == "IDEMPOTENCY_CONFLICT", r_conf.text

    # 5) Concurrent different Idempotency-Keys on one fresh admission -> strictly 1 snapshot!
    adm_race = _create_test_policy_admission(ledger, owner_id, raw_sha)
    with _patch_test_only_policy():
        st_a = client.post(f"/api/v1/r5/admissions/{adm_race['id']}/stage", headers=_hdr(tok, str(uuid.uuid4())),
                           files={"file": ("a.csv", raw, "text/csv")})
        st_b = client.post(f"/api/v1/r5/admissions/{adm_race['id']}/stage", headers=_hdr(tok, str(uuid.uuid4())),
                           files={"file": ("b.csv", raw, "text/csv")})
        assert st_a.status_code == 200 and st_b.status_code == 200
        pre_race = _db_counts(ledger)

        def _do_imp(ft, nm):
            return client.post(
                f"/api/v1/r5/admissions/{adm_race['id']}/import",
                headers=_hdr(tok, str(uuid.uuid4())),
                json={"file_token": ft, "name": nm, "key_spec": {"key_fields": ["code", "year"]}, "source_note": "race"},
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(_do_imp, st_a.json()["file_token"], "race-a")
            fb = pool.submit(_do_imp, st_b.json()["file_token"], "race-b")
            ra, rb = fa.result(), fb.result()
        codes = sorted([ra.status_code, rb.status_code])
        assert codes == [200, 409], f"Race unexpected: {ra.status_code} {ra.text} | {rb.status_code} {rb.text}"
        assert _db_counts(ledger)["snapshots"] == pre_race["snapshots"] + 1


def test_blocker_c_disclosure_strict_booleans_and_live_enforcement(tmp_path: Path):
    with _make_env(tmp_path) as (ledger, client, tok, owner_id, proj_id):
        _run_test_c(ledger, client, tok, owner_id, proj_id)


def _run_test_c(ledger, client, tok, owner_id, proj_id):
    raw = _make_panel_csv(34, 5)
    raw_sha = sha(raw)

    # 1) Production unpatched POST /admissions MUST reject policy_test_only=True
    r_pto = client.post("/api/v1/r5/admissions", headers=_hdr(tok, str(uuid.uuid4())), json={
        "file_sha256": raw_sha,
        "allow_import": True,
        "allow_compute": True,
        "allow_owner_display": False,
        "allow_delegate_summary": False,
        "policy_test_only": True,
        "source_verification": _valid_sv(),
    })
    assert r_pto.status_code == 403, r_pto.text

    # 2) Strict boolean checks reject string "false"/"true" and int 0/1
    for field in ("allow_import", "allow_compute", "allow_owner_display", "allow_delegate_summary", "policy_test_only"):
        for bad_val in ("false", "true", 0, 1):
            rb = client.post("/api/v1/r5/admissions", headers=_hdr(tok, str(uuid.uuid4())), json={
                "file_sha256": raw_sha,
                "source_verification": _valid_sv(),
                field: bad_val,
            })
            assert rb.status_code == 422, f"{field}={bad_val!r} -> {rb.status_code} {rb.text}"

    rb_ttl = client.post("/api/v1/r5/admissions", headers=_hdr(tok, str(uuid.uuid4())), json={
        "file_sha256": raw_sha, "source_verification": _valid_sv(), "ttl_seconds": True,
    })
    assert rb_ttl.status_code == 422

    # 3) allow_owner_display=False MUST remain False in plan, and explicit True MUST block!
    adm_nodisp = _create_test_policy_admission(
        ledger, owner_id, raw_sha,
        allow_owner_display=False, allow_delegate_summary=False,
    )
    with _patch_test_only_policy():
        st = client.post(f"/api/v1/r5/admissions/{adm_nodisp['id']}/stage", headers=_hdr(tok, str(uuid.uuid4())),
                         files={"file": ("nodisp.csv", raw, "text/csv")})
        imp = client.post(f"/api/v1/r5/admissions/{adm_nodisp['id']}/import", headers=_hdr(tok, str(uuid.uuid4())),
                          json={"file_token": st.json()["file_token"], "name": "nodisp",
                                "key_spec": {"key_fields": ["code", "year"]},
                                "columns_meta": {k: {"unit": v} for k, v in STANDARD_UNITS.items()},
                                "source_note": "disp test"})
        assert imp.status_code == 200
        _, gid = _grant_13(client, tok, owner_id, imp.json()["dataset_id"], imp.json()["snapshot_id"])

        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            pv_def = r5_pilot.preview_pilot(ledger, s, proj_id, {
                "batch_kind": "real_public_a0", "admission_id": adm_nodisp["id"], "grant_id": gid,
            }, allow_test_only_policy=True)
            assert pv_def["status"] == "preview", pv_def
            assert pv_def["plan"]["disclosure"]["owner_display"] is False

            pv_force = r5_pilot.preview_pilot(ledger, s, proj_id, {
                "batch_kind": "real_public_a0", "admission_id": adm_nodisp["id"], "grant_id": gid,
                "allow_owner_display": True,
            }, allow_test_only_policy=True)
            assert pv_force["status"] == "block" and pv_force["code"] == "REAL_DISPLAY_DENIED"

            pv_del = r5_pilot.preview_pilot(ledger, s, proj_id, {
                "batch_kind": "real_public_a0", "admission_id": adm_nodisp["id"], "grant_id": gid,
                "allow_delegate_summary": True,
            }, allow_test_only_policy=True)
            assert pv_del["status"] == "block" and pv_del["code"] == "DISCLOSURE_NOT_AUTHORIZED"

            # Simulate completed run record with secret numeric value under owner_display=False plan
            run_id = str(uuid.uuid4())
            plan_id = str(uuid.uuid4())
            stored_plan = dict(pv_def["plan"], id=plan_id, run_id=run_id)
            s.append(r5c.PILOT_PLAN_KIND, stored_plan, stream=plan_id)
            fake_tw = {
                "three_way_match": True,
                "headline_reason": "SECRET_HEADLINE_12345",
                "sample": {"N": 170, "G": 34},
                "core": {"b": -0.421234, "se": 0.01},
            }
            rb = {
                "id": run_id, "pilot_id": "p1", "project_id": proj_id, "plan_id": plan_id,
                "child_id": r5c.CHILD_ID, "batch_kind": "real_public_a0",
                "evidence_origin": "synthetic_policy_test", "admission_id": adm_nodisp["id"],
                "phase": "complete", "paused": False, "terminal_reason": None,
                "three_way": fake_tw, "memo_md": "SECRET_MEMO_-0.421234",
                "nodes": {"memo_archive": {"state": "done", "output": {"accepted": False}}},
                "budget_used": {"stata_main": 1, "python_check": 1, "stata_ref": 1},
                "created_at": now(), "updated_at": now(), "expires_at": now(3600), "accepted": False,
            }
            s.append(r5c.PILOT_RUN_KIND, rb, stream=run_id)
            r5c.append_event(s, run_id, "verified", "memo_archive", "SECRET_DIFF_5.2e-15", payload={"max_abs_diff": 5.2e-15})

        # Verify list/detail/bundle ALL block or redact numbers while reporting evidence_retained=True!
        lst = client.get(f"/api/v1/r5/projects/{proj_id}/pilots", headers=_hdr(tok)).json()
        item = next(x for x in lst["runs"] if x["id"] == run_id)
        assert item["results_readable"] is False and item["evidence_retained"] is True
        assert item["disclosure_state"] == "owner_display_disabled"
        assert item["N"] is None and item["G"] is None and item["three_way_match"] is None

        det = client.get(f"/api/v1/r5/pilots/{run_id}", headers=_hdr(tok)).json()
        assert det["run"]["three_way"] is None and det["run"]["memo_md"] is None
        assert "SECRET" not in str(det["events"])
        assert det["disclosure_status"]["results_readable"] is False
        assert det["disclosure_status"]["evidence_retained"] is True
        assert next(s_i for s_i in det["status_ladder"] if s_i["key"] == "disclosure_authorized")["done"] is False

        b_res = client.get(f"/api/v1/r5/pilots/{run_id}/bundle", headers=_hdr(tok))
        assert b_res.status_code == 403
        v_res = client.get(f"/api/v1/r5/pilots/{run_id}/verify", headers=_hdr(tok))
        assert v_res.status_code == 403

    # 4) Revoke & restore marker dynamically block previously readable run
    adm_disp = _create_test_policy_admission(ledger, owner_id, raw_sha, allow_owner_display=True, allow_delegate_summary=False)
    with _patch_test_only_policy():
        st2 = client.post(f"/api/v1/r5/admissions/{adm_disp['id']}/stage", headers=_hdr(tok, str(uuid.uuid4())),
                          files={"file": ("disp.csv", raw, "text/csv")})
        imp2 = client.post(f"/api/v1/r5/admissions/{adm_disp['id']}/import", headers=_hdr(tok, str(uuid.uuid4())),
                           json={"file_token": st2.json()["file_token"], "name": "disp",
                                 "key_spec": {"key_fields": ["code", "year"]},
                                 "columns_meta": {k: {"unit": v} for k, v in STANDARD_UNITS.items()},
                                 "source_note": "disp rev"})
        _, gid2 = _grant_13(client, tok, owner_id, imp2.json()["dataset_id"], imp2.json()["snapshot_id"])
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            pv2 = r5_pilot.preview_pilot(ledger, s, proj_id, {
                "batch_kind": "real_public_a0", "admission_id": adm_disp["id"], "grant_id": gid2,
            }, allow_test_only_policy=True)
            assert pv2["status"] == "preview" and pv2["plan"]["disclosure"]["owner_display"] is True
            r2_id, p2_id = str(uuid.uuid4()), str(uuid.uuid4())
            s.append(r5c.PILOT_PLAN_KIND, dict(pv2["plan"], id=p2_id, run_id=r2_id), stream=p2_id)
            rb2 = {
                "id": r2_id, "pilot_id": "p2", "project_id": proj_id, "plan_id": p2_id,
                "child_id": r5c.CHILD_ID, "batch_kind": "real_public_a0",
                "evidence_origin": "synthetic_policy_test", "admission_id": adm_disp["id"],
                "phase": "complete", "paused": False, "terminal_reason": None,
                "three_way": {"three_way_match": True, "sample": {"N": 170, "G": 34}, "core": {"b": -0.2}},
                "memo_md": "MEMO_OK", "nodes": {"memo_archive": {"state": "done"}},
                "budget_used": {"stata_main": 1, "python_check": 1, "stata_ref": 1},
                "created_at": now(), "updated_at": now(), "expires_at": now(3600), "accepted": False,
            }
            s.append(r5c.PILOT_RUN_KIND, rb2, stream=r2_id)

        # Readable before revoke
        det_ok = client.get(f"/api/v1/r5/pilots/{r2_id}", headers=_hdr(tok)).json()
        assert det_ok["disclosure_status"]["results_readable"] is True

        # Strict bool check on delegate creation
        d_bad = client.post(f"/api/v1/r5/pilots/{r2_id}/delegations", headers=_hdr(tok, str(uuid.uuid4())), json={
            "allow_summary_disclosure": "false",
        })
        assert d_bad.status_code == 422

        # Post-restore marker blocks read dynamically
        with patch.object(r4c, "require_post_restore_grant", return_value=(False, "模拟恢复后需重新授权")):
            det_rest = client.get(f"/api/v1/r5/pilots/{r2_id}", headers=_hdr(tok)).json()
            assert det_rest["disclosure_status"]["results_readable"] is False
            assert det_rest["disclosure_status"]["disclosure_state"] == "restore_regrant_required"
            assert det_rest["run"]["three_way"] is None

        # Revoke admission blocks read & bundle dynamically
        rv = client.post(f"/api/v1/r5/admissions/{adm_disp['id']}/revoke", headers=_hdr(tok), json={"reason": "test_revoke"})
        assert rv.status_code == 200
        det_rev = client.get(f"/api/v1/r5/pilots/{r2_id}", headers=_hdr(tok)).json()
        assert det_rev["disclosure_status"]["results_readable"] is False
        assert det_rev["disclosure_status"]["disclosure_state"] == "admission_revoked"
        assert det_rev["disclosure_status"]["evidence_retained"] is True
        assert client.get(f"/api/v1/r5/pilots/{r2_id}/bundle", headers=_hdr(tok)).status_code == 403
