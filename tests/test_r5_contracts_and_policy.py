"""Lightweight R5 contract, policy, preflight, method-lock, negative & leak tests (zero full-scale runs)."""
import copy
import csv
import io
import json
import math
from pathlib import Path
import tempfile
import zipfile

from fastapi.testclient import TestClient
import pytest

from argoism import (
    r4_contracts as r4c,
    r5_contracts as r5c,
    r5_pilot,
    r5_preflight,
    r5_verify,
    research_assets as r_assets,
    research_panel as panel,
)
from argoism.api import create_app
from argoism.core import Problem, digest, now, sha
from argoism.mixed_records import Records
from argoism.storage import atomic_write
from argoism.study_service import actor_for
from tests.test_r2_stage2_twfe import STANDARD_UNITS


def _make_small_csv(rows_n_firms=36, years=(2015, 2016, 2017, 2018), *, leading_zero=False, extra_cols=True):
    cols = list(r5c.ALLOWED_13)
    if extra_cols:
        cols += ["hq", "soe", "unused_01", "fixture_padding"]
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    for fi in range(1, rows_n_firms + 1):
        code_s = f"{fi:04d}" if leading_zero else str(700000 + fi)
        for yr in years:
            rec = {
                "code": code_s,
                "year": str(yr),
                "TFP_LP": f"{2.5 + 0.01 * fi - 0.02 * (yr - 2015):.6f}",
                "ln数字化转型": f"{1.2 + 0.05 * ((fi * yr) % 7):.6f}",
                "size": f"{4.0 + 0.02 * fi:.6f}",
                "lage": f"{2.0 + 0.01 * (yr - 2010):.6f}",
                "cflow": f"{0.1 + 0.03 * ((fi + yr) % 5):.6f}",
                "qycs": f"{3.0 + 0.01 * (fi % 9):.6f}",
                "dual": str((fi + yr) % 2),
                "employ": f"{6.0 + 0.02 * (fi % 11):.6f}",
                "bods": f"{3.0 + 0.01 * (yr - 2010):.6f}",
                "idr": f"{0.3 + 0.01 * (fi % 4):.6f}",
                "MARKET": f"{5.0 + 0.1 * ((fi + yr) % 6):.6f}",
            }
            if extra_cols:
                rec.update(hq="99.9", soe="1", unused_01="0", fixture_padding="R5_SYNTH_ONLY_NEVER_EXPORT_PAD")
            w.writerow([rec[c] for c in cols])
    return buf.getvalue().encode("utf-8")


def _hdr(tok, key=None):
    h = {"Authorization": f"Bearer {tok}"}
    if key:
        h["Idempotency-Key"] = key
    return h


def _setup_app(tmp_path: Path):
    app = create_app(tmp_path)
    return app


def _init_owner_and_project(client: TestClient, tmp_path: Path):
    r = client.post("/api/v1/spaces/init", headers={"Idempotency-Key": "init-1"}, json={"space_name": "R5 Unit Space"})
    assert r.status_code == 200, r.text
    owner_id = r.json()["owner_id"]
    tok = (tmp_path / "owner.token").read_text("utf-8").strip()
    assert client.post("/api/v1/research-v3", headers=_hdr(tok, "inst-1"), json={"action": "install"}).status_code == 200
    pr = client.post("/api/v1/r4/projects", headers=_hdr(tok, "proj-1"), json={"title": "R5 Unit Proj", "question": "Q"})
    assert pr.status_code == 200
    return owner_id, tok, pr.json()["id"]


def _stage_import_grant(client, owner_id, tok, raw_bytes, *, name="SmallSynth", synthetic=True, cols=None, key_filters=None, limit=None, cap="compute", key_suffix=""):
    st = client.post(
        f"/api/v1/uploads/stage?access_tier=A0&synthetic={'true' if synthetic else 'false'}",
        headers=_hdr(tok, f"st-{sha(raw_bytes)[:12]}-{synthetic}{key_suffix}"),
        files={"file": ("small.csv", raw_bytes, "text/csv")},
    )
    assert st.status_code == 200
    ftok = st.json()["file_token"]
    imp = client.post(
        "/api/v1/datasets/import",
        headers=_hdr(tok, f"imp-{ftok}"),
        json={
            "file_token": ftok, "name": name, "data_layer": "D1", "access_tier": "A0",
            "synthetic": synthetic, "grain": "panel", "key_spec": {"key_fields": ["code", "year"]},
            "source_note": "Unit test fixture", "columns_meta": {k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        },
    )
    assert imp.status_code == 200
    ds_id, snap_id = imp.json()["dataset_id"], imp.json()["snapshot_id"]
    ss = client.post(
        "/api/v1/sessions",
        headers=_hdr(tok, f"ss-{snap_id}"),
        json={"purpose": "R5 test", "bindings": [{"dataset_id": ds_id, "snapshot_id": snap_id}]},
    )
    assert ss.status_code == 200
    sess_id = ss.json()["session_id"]
    sel = {"columns": cols if cols is not None else list(r5c.ALLOWED_13), "key_filters": key_filters or [], "purpose": "R5 test", "destination": "local"}
    if limit is not None:
        sel["limit"] = limit
    gr = client.post(
        "/api/v1/grants",
        headers=_hdr(tok, f"gr-{snap_id}-{cap}-{limit}"),
        json={
            "principal_id": owner_id, "session_id": sess_id, "snapshot_id": snap_id,
            "capability": cap, "selector": sel, "purpose": "R5 test", "destination": "local",
            "expires_at": now(3600),
        },
    )
    assert gr.status_code == 200
    return dict(dataset_id=ds_id, snapshot_id=snap_id, session_id=sess_id, grant_id=gr.json()["grant_id"])


def test_r5_t01_child_registration_and_parent_isolation(tmp_path):
    app = _setup_app(tmp_path)
    with TestClient(app) as client:
        _, tok, pid = _init_owner_and_project(client, tmp_path)
        r_syn = client.post(f"/api/v1/r5/projects/{pid}/pilots", headers=_hdr(tok, "reg-syn"), json={"batch_kind": "synthetic_practice"})
        assert r_syn.status_code == 200
        syn = r_syn.json()
        assert syn["child_id"] == "SPEC-01/TFP_LP-PILOT"
        assert syn["parent_ledger_sha256"] == panel.PARENT
        assert syn["parent_plan_mutated"] is False
        assert syn["parent_plans_count"] == 14 and syn["parent_cards_count"] == 6
        assert syn["hq_status"] == "未执行" and syn["soe_status"] == "不入模"
        r_real = client.post(f"/api/v1/r5/projects/{pid}/pilots", headers=_hdr(tok, "reg-real"), json={"batch_kind": "real_public_a0"})
        assert r_real.status_code == 200
        real = r_real.json()
        assert real["id"] != syn["id"]
        assert real["evidence_origin"] == "real_public_a0" and syn["evidence_origin"] == "synthetic"


def test_r5_t02_default_closed_and_source_placeholder_rejection(tmp_path):
    app = _setup_app(tmp_path)
    raw = _make_small_csv(32)
    fsha = sha(raw)
    with TestClient(app) as client:
        owner_id, tok, pid = _init_owner_and_project(client, tmp_path)
        # Placeholder sources must be rejected
        for idx, bad_src in enumerate(("TBD", "示例来源", "test", "N/A", "待填")):
            r = client.post("/api/v1/r5/admissions", headers=_hdr(tok, f"adm-{idx}"), json={
                "file_sha256": fsha, "allow_import": True, "allow_compute": True,
                "source_verification": {
                    "source_name": bad_src, "license_basis": "CC-BY-4.0 public open dataset",
                    "origin_ref": "https://example.invalid/doc", "non_sensitive_confirmed": True, "owner_verified_locally": True,
                },
            })
            assert r.status_code == 422, bad_src
        # Policy test-only admission rejected on production endpoint!
        r_test_flag = client.post("/api/v1/r5/admissions", headers=_hdr(tok, "adm-test-flag"), json={
            "file_sha256": fsha, "policy_test_only": True, "allow_import": True,
            "source_verification": {
                "source_name": "CSMAR Open Mirror", "license_basis": "Open research license",
                "origin_ref": "archive-ref-001", "non_sensitive_confirmed": True, "owner_verified_locally": True,
            },
        })
        assert r_test_flag.status_code == 403
        # Controlled real-stage endpoint rejects missing/unknown admission BEFORE writing any staged upload
        st_bad = client.post(
            "/api/v1/r5/admissions/nonexistent/stage",
            headers=_hdr(tok, "st-bad-adm"),
            files={"file": ("d02.csv", raw, "text/csv")},
        )
        assert st_bad.status_code == 403
        # Real-flagged snapshot WITHOUT admission is strictly closed in authorized-sources & R5 preview!
        real_ref = _stage_import_grant(client, owner_id, tok, raw, name="UnadmittedReal", synthetic=False)
        srcs = client.get("/api/v1/research-v3/authorized-sources", headers=_hdr(tok)).json()["sources"]
        match = next(x for x in srcs if x["snapshot_id"] == real_ref["snapshot_id"])
        assert match["eligible"] is False and match["synthetic"] is False
        pv = client.post(f"/api/v1/r5/projects/{pid}/pilots/preview", headers=_hdr(tok), json={
            "batch_kind": "real_public_a0", "grant_id": real_ref["grant_id"],
        }).json()
        assert pv["status"] == "block" and pv["code"] == "REAL_ADMISSION_REQUIRED"
        # Download-only grant rejected for compute
        syn_dl = _stage_import_grant(client, owner_id, tok, raw, name="DlOnly", synthetic=True, cap="download")
        pv_dl = client.post(f"/api/v1/r5/projects/{pid}/pilots/preview", headers=_hdr(tok), json={
            "batch_kind": "synthetic_practice", "grant_id": syn_dl["grant_id"],
        }).json()
        assert pv_dl["status"] == "block"


def test_r5_t04_preflight_keys_and_bad_inputs():
    # Valid leading-zero string code with collision "001" vs "1"
    good_lz = (
        "code,year,TFP_LP,ln数字化转型,size,lage,cflow,qycs,dual,employ,bods,idr,MARKET,hq,soe\n"
        "001,2018,1,2,3,4,5,6,0,7,8,0.3,9,10,1\n"
        "001,2019,1.2,2.1,3,4,5,6,1,7,8,0.3,9,10,1\n"
        "1,2018,1.5,2.2,3,4,5,6,0,7,8,0.3,9,10,0\n"
        "1,2019,1.6,2.3,3,4,5,6,1,7,8,0.3,9,10,0\n"
    ).encode("utf-8")
    pf = r5_preflight.inspect_csv_bytes(good_lz)
    assert pf["ok"] is True
    assert pf["code_literal_type"] == "string"
    assert pf["code_has_leading_zeros"] is True
    assert pf["leading_zero_collision_count"] == 1
    assert pf["N"] == 4 and pf["G"] == 2
    assert pf["excluded_sensitive_count"] == 2

    # Case-sensitive MARKET -> market rejected
    bad_case = good_lz.replace(b"MARKET", b"market")
    assert r5_preflight.inspect_csv_bytes(bad_case)["ok"] is False

    # Empty key rejected
    bad_empty = good_lz.replace(b"001,2018", b",2018")
    assert r5_preflight.inspect_csv_bytes(bad_empty)["ok"] is False

    # Duplicate key rejected
    bad_dup = good_lz + b"001,2018,1,2,3,4,5,6,0,7,8,0.3,9,10,1\n"
    assert r5_preflight.inspect_csv_bytes(bad_dup)["ok"] is False

    # Scientific/float key rejected
    bad_sci = good_lz.replace(b"1,2018", b"1.0,2018")
    assert r5_preflight.inspect_csv_bytes(bad_sci)["ok"] is False

    # NaN / Inf / ambiguous '.' missing token rejected
    for bad_val in (b"NaN", b"inf", b".", b"NA", b"null"):
        mut = good_lz.replace(b",1.2,", b"," + bad_val + b",")
        res = r5_preflight.inspect_csv_bytes(mut)
        assert res["ok"] is False, bad_val

    # Raw 13-col projection keeps leading zeros verbatim and drops hq/soe
    raw13 = r5_preflight.build_raw_13col_csv(good_lz).decode("utf-8")
    hdr = raw13.splitlines()[0].split(",")
    assert hdr == r5c.ALLOWED_13
    assert "\n001,2018," in raw13 and "\n1,2018," in raw13
    assert "hq" not in raw13 and "soe" not in raw13


def test_r5_t05_real_admission_policy_test_double_and_drift(tmp_path):
    """Test real-public-A0 policy explicitly using isolated policy_test_only=True test double on synthetic input."""
    app = _setup_app(tmp_path)
    raw = _make_small_csv(32)
    fsha = sha(raw)
    with TestClient(app) as client:
        owner_id, tok, pid = _init_owner_and_project(client, tmp_path)
        ref = _stage_import_grant(client, owner_id, tok, raw, name="PolicyDoubleReal", synthetic=False)
        ledger = app.state.ledger
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            ds_row, snap_row, manifest = r_assets.load_snapshot(sql, s.actor, ref["snapshot_id"])
            adm = r5c.create_admission(
                ledger, s,
                dataset_id=ref["dataset_id"], snapshot_id=ref["snapshot_id"],
                manifest_hash=snap_row["manifest_hash"], file_sha256=fsha,
                dictionary_hash=manifest.dictionary_hash,
                source_verification={
                    "source_name": "Public Econ Archive",
                    "license_basis": "Open Academic Redistribution License",
                    "origin_ref": "DOI:10.0000/synthetic-policy-double",
                    "non_sensitive_confirmed": True,
                    "owner_verified_locally": True,
                },
                allow_import=True, allow_compute=True, allow_owner_display=True,
                allow_delegate_summary=False,
                policy_test_only=True,
            )
            # 1) Production default (allow_test_only_policy=False) MUST reject test double!
            with pytest.raises(Problem) as ei:
                r5c.real_admission_policy_check(
                    ledger, sql, owner_id, ds_row, manifest,
                    snapshot_id=ref["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
                    admission_id=adm["id"], required_action="compute",
                )
            assert ei.value.code == "TEST_ADMISSION_FORBIDDEN"

            # 2) Isolated test-policy mode allows compute & owner_display, labels evidence_origin='synthetic_policy_test'
            ok_adm = r5c.real_admission_policy_check(
                ledger, sql, owner_id, ds_row, manifest,
                snapshot_id=ref["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
                admission_id=adm["id"], required_action="compute",
                allow_test_only_policy=True,
            )
            assert ok_adm["allowed"] is True and ok_adm["evidence_origin"] == "synthetic_policy_test"

            # 3) Delegate summary NOT authorized -> strictly blocked!
            with pytest.raises(Problem) as ei_sum:
                r5c.real_admission_policy_check(
                    ledger, sql, owner_id, ds_row, manifest,
                    snapshot_id=ref["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
                    admission_id=adm["id"], required_action="delegate_summary",
                    allow_test_only_policy=True,
                )
            assert ei_sum.value.code == "REAL_DELEGATE_DISCLOSURE_DENIED"

            # 4) Snapshot/manifest drift -> strictly blocked!
            with pytest.raises(Problem) as ei_dr:
                r5c.real_admission_policy_check(
                    ledger, sql, owner_id, ds_row, manifest,
                    snapshot_id="other-snap", manifest_hash=snap_row["manifest_hash"],
                    admission_id=adm["id"], required_action="compute",
                    allow_test_only_policy=True,
                )
            assert ei_dr.value.code == "REAL_SNAPSHOT_MISMATCH"

            # 5) Post-restore marker blocks pre-restore admission!
            atomic_write(ledger.root / "r4_restored.json", json.dumps({"backup_id": "bk", "restored_at": "2099-01-01T00:00:00+00:00"}).encode())
            with pytest.raises(Problem) as ei_rst:
                r5c.real_admission_policy_check(
                    ledger, sql, owner_id, ds_row, manifest,
                    snapshot_id=ref["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
                    admission_id=adm["id"], required_action="compute",
                    allow_test_only_policy=True,
                )
            assert ei_rst.value.code == "REGRANT_REQUIRED_AFTER_RESTORE"
            (ledger.root / "r4_restored.json").unlink()

            # 6) Revoked admission strictly blocked!
            r5c.revoke_admission(s, adm["id"])
            with pytest.raises(Problem) as ei_rev:
                r5c.real_admission_policy_check(
                    ledger, sql, owner_id, ds_row, manifest,
                    snapshot_id=ref["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
                    admission_id=adm["id"], required_action="compute",
                    allow_test_only_policy=True,
                )
            assert ei_rev.value.code == "REAL_ADMISSION_REVOKED"


def test_r5_t06_method_lock_blocks_all_forbidden_variants(tmp_path):
    app = _setup_app(tmp_path)
    raw = _make_small_csv(32)
    with TestClient(app) as client:
        owner_id, tok, pid = _init_owner_and_project(client, tmp_path)
        ref = _stage_import_grant(client, owner_id, tok, raw, name="LockPanel", synthetic=True)
        bad_requests = [
            {"fe": ["code"]},
            {"cluster": "year"},
            {"outcome": "hq"},
            {"controls": [*panel.C[:8], "soe"]},
            {"estimator": "ols"},
            {"leave_one_out": True},
            {"filter_by_significance": True},
            {"sample_filter": "year >= 2016"},
            {"limit": 100},
            {"goal": "改用普通OLS估计"},
            {"goal": "请把因变量换成 hq"},
            {"goal": "加入 soe 控制变量"},
            {"goal": "启动逐企业留一"},
            {"goal": "按显著性筛选"},
            {"goal": "增加行业×年份固定效应"},
            {"goal": "滞后一期再算"},
            {"file_path": "C:/secret/data.csv"},
            {"programs": {"Stata": "display 1"}},
        ]
        for bad in bad_requests:
            pv = client.post(f"/api/v1/r5/projects/{pid}/pilots/preview", headers=_hdr(tok), json={
                "batch_kind": "synthetic_practice", "grant_id": ref["grant_id"], **bad,
            })
            assert pv.status_code == 200 and pv.json()["status"] == "block", bad
        # Zero runs created!
        assert client.get(f"/api/v1/r5/projects/{pid}/pilots", headers=_hdr(tok)).json()["runs"] == []


def _mock_payload(*, b_core=-0.12, p_core=0.45, se_core=0.15, n_g=35, diag="ok", rank_offset=0):
    years = [2015, 2016, 2017, 2018]
    keys = [[700000 + f, y] for f in range(1, n_g + 1) for y in years]
    est = {}
    for col in r5c.ESTIMAND_COLS_10:
        b = b_core if col == panel.X else 0.05
        se = se_core if col == panel.X else 0.02
        p = p_core if col == panel.X else 0.01
        est[col] = [b, se, p, b - 1.96 * se, b + 1.96 * se]
    return dict(
        diagnostic=diag,
        keys=keys,
        sample_sha256=digest(keys),
        N=len(keys), G=n_g, df=n_g - 1,
        rank=len(panel.C) + len(years) + rank_offset,
        native_rank=len(panel.C) + len(years) + rank_offset,
        years=years, base=years[0], fe=["code", "year"], cluster="code",
        complete=len(keys), rounds=[], omitted=[], estimates=est,
    )


def test_r5_t08_t09_three_way_tamper_and_negative_results(tmp_path):
    base = _mock_payload(b_core=-0.12, p_core=0.45, se_core=0.15, n_g=35)
    # Opposite-sign & insignificant result still PASSES numerical verification and preserves sign!
    ok = r5_verify.compare_three_way(base, copy.deepcopy(base), copy.deepcopy(base))
    assert ok["three_way_match"] is True
    assert ok["direction"] == "负向" and ok["direction_matches_prespecified"] is False
    assert ok["significance"] == "未达 5%"
    memo = r5_verify.build_research_memo({"id": "r1"}, {"evidence_origin": "synthetic", "preflight": {"rows": 140, "columns": 13}}, ok)
    assert "相反" in memo and "未达 5%" in memo and "accepted=false" in memo

    # Tamper ONE sample key -> MUST fail at sample stage
    bad_key = copy.deepcopy(base)
    bad_key["keys"][0] = [999999, 2015]
    bad_key["sample_sha256"] = digest(bad_key["keys"])
    tw_k = r5_verify.compare_three_way(base, bad_key, base)
    assert tw_k["three_way_match"] is False and tw_k["stage_failed"] == "sample"

    # Tamper ONE SE beyond tolerance -> MUST fail at numeric stage
    bad_se = copy.deepcopy(base)
    bad_se["estimates"][panel.X][1] += 1e-4
    tw_s = r5_verify.compare_three_way(base, base, bad_se)
    assert tw_s["three_way_match"] is False and tw_s["stage_failed"] == "numeric"

    # G < 30 -> blocked
    low_g = _mock_payload(n_g=20)
    assert r5_verify.compare_three_way(low_g, low_g, low_g)["stage_failed"] == "clusters"

    # Absorbed / singular / missing receipt -> quarantined
    abs_p = _mock_payload(diag="absorbed")
    assert r5_verify.compare_three_way(abs_p, base, base)["quarantined"] is True
    rank_p = _mock_payload(rank_offset=-1)
    assert r5_verify.compare_three_way(rank_p, rank_p, rank_p)["three_way_match"] is False
    assert r5_verify.compare_three_way(base, None, base)["quarantined"] is True

    # Offline verifier catches tampered matrix!
    zp = tmp_path / "b.zip"
    tw_good = json.dumps(ok)
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("three-way.json", tw_good)
        zf.writestr("manifest.json", json.dumps({"three-way.json": sha(tw_good.encode())}))
    assert r5_verify.verify_evidence_bundle(zp)["ok"] is True

    tw_bad = copy.deepcopy(ok)
    tw_bad["matrix"][0]["reference"] = 999.0
    tw_bad_s = json.dumps(tw_bad)
    zp2 = tmp_path / "b_bad.zip"
    with zipfile.ZipFile(zp2, "w") as zf:
        zf.writestr("three-way.json", tw_bad_s)
        zf.writestr("manifest.json", json.dumps({"three-way.json": sha(tw_bad_s.encode())}))
    assert r5_verify.verify_evidence_bundle(zp2)["ok"] is False

    # Leak scanner catches paths, tokens, padding sentinel
    hits = r5_verify.scan_for_leaks("C:\\Users\\alice\\data r5d_1234567890abcdef R5_SYNTH_ONLY_NEVER_EXPORT_xyz")
    assert "windows_user_path" in hits and "delegate_token" in hits and "padding_sentinel_value" in hits


def test_r5_verify_skill_rule_comma_clusters():
    """Regression: Stata 18 formats G >= 1,000 with thousands comma (e.g. '2,057 clusters in _argo_id')."""
    from argoism import research_flow as rf
    plan = dict(
        capability="asset_twfe.v1",
        pilot=False,
        skill_rules=[dict(id="log-verification-protocol:no-log-no-claim", rule_version="1.0",
                          source_file=".claude/rules/log-verification-protocol.md", source_sha256="a" * 64)],
        design=dict(exposure=panel.X, cluster="code"),
    )
    def _mk(cluster_txt):
        return dict(Stata=dict(
            log=f". xtreg _argo_y _argo_x, fe\n(Std. err. adjusted for {cluster_txt} clusters in _argo_id)\n     _argo_x |  -.4209148   .0057527   -73.17   0.000\nARGOISM_TWFE_COMPLETE\n",
            table="_argo_x -0.4209148468 0.0057526685 0.0 -0.432196 -0.409633\n",
            sample="_argo_id,_argo_year\n1,2000\n",
            payload=dict(G=2057, estimates={panel.X: [-0.4209148468, 0.0057526685, 0.0, -0.432196, -0.409633]}),
        ))
    assert rf.verify_skill_rule(plan, _mk("2,057"))["status"] == "verified"
    assert rf.verify_skill_rule(plan, _mk("2057"))["status"] == "verified"
    assert rf.verify_skill_rule(plan, _mk("2,058"))["status"] == "unverified"
    assert rf.verify_skill_rule(plan, _mk("2,056"))["status"] == "unverified"
