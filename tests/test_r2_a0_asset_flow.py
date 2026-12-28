"""R2-A0 end-to-end tests: authorized asset research, exact independent reference, governance, F1-F5 fixes."""
import hashlib
import json

import pytest

from argoism import research_runtime as rt
from argoism.core import canonical, digest, now
from argoism.mixed_records import Records
from argoism.research_assets import PLAN, STATE
from argoism.research_checks import MAX_SEN_OBS
from argoism.study_service import actor_for
from sdk.research import credential
from tests.fixtures.r2_a0_reference import all_reference_cases, load_panel_bytes
from tests.test_r2_a0_blockers import EXAMPLES, _init_space, _post, _wait_run


def _upload_csv_dataset(client, headers, name, filename, csv_bytes, key_fields, columns_meta=None):
    st = client.post(
        "/api/v1/uploads/stage?access_tier=A0&synthetic=true",
        headers={**headers, "Idempotency-Key": f"up-{filename}-{now()}"},
        files={"file": (filename, csv_bytes, "text/csv")},
    )
    assert st.status_code == 200, st.text
    file_token = st.json()["file_token"]
    imp = _post(client, headers, "/api/v1/datasets/import", {
        "file_token": file_token,
        "name": name,
        "data_layer": "D1",
        "access_tier": "A0",
        "synthetic": True,
        "grain": "panel",
        "key_spec": {"key_fields": key_fields},
        "source_note": "R2 A0 synthetic test",
        "columns_meta": columns_meta or {},
    })
    assert imp.status_code == 200, imp.text
    return imp.json()


def _create_compute_session(client, headers, owner_id, dataset_id, snapshot_id, columns, key_filters, purpose="R2 A0 research", capability="compute"):
    sess = _post(client, headers, "/api/v1/sessions", {
        "purpose": purpose,
        "bindings": [{"dataset_id": dataset_id, "snapshot_id": snapshot_id}],
    })
    assert sess.status_code == 200, sess.text
    session_id = sess.json()["session_id"]
    selector = {
        "columns": columns,
        "key_filters": key_filters,
        "purpose": purpose,
        "destination": "local",
    }
    gr = _post(client, headers, "/api/v1/grants", {
        "principal_id": owner_id,
        "session_id": session_id,
        "snapshot_id": snapshot_id,
        "capability": capability,
        "selector": selector,
        "purpose": purpose,
        "destination": "local",
        "expires_at": now(1200),
    })
    assert gr.status_code == 200, gr.text
    grant_id = gr.json()["grant_id"]
    return session_id, grant_id, selector


def _run_asset_spec(client, headers, sk_id, asset_ref, outcome, exposure, sample_filter="", controls=None, goal="R2资产探索"):
    tpl_r = _post(client, headers, "/api/v1/research-v3/template", {
        "asset": asset_ref,
        "outcome": outcome,
        "exposure": exposure,
        "controls": controls or [],
        "sample_filter": sample_filter,
        "skill": sk_id,
    })
    assert tpl_r.status_code == 200, tpl_r.text
    tpl = tpl_r.json()
    req = {
        "asset": asset_ref,
        "method": None,
        "skill": sk_id,
        "mode": "explore",
        "goal": goal,
        "project": "SPEC-01",
        "seconds": 30,
        "attempts": 1,
        "lean": False,
        "tools": ["Python"],
        "design": tpl["design"],
        "programs": {"Python": tpl["program"]},
        "check_binding": tpl["check_binding"],
    }
    pv_r = client.post("/api/v1/research-v3/preview", headers=headers, json=req)
    assert pv_r.status_code == 200, pv_r.text
    pv = pv_r.json()
    ap_r = _post(client, headers, "/api/v1/research-v3", {
        "action": "approve",
        "request": req,
        "expected": pv["expected"],
    })
    assert ap_r.status_code == 200, ap_r.text
    return _wait_run(client, headers, ap_r.json()["id"])


def test_r2_authorized_panel_matches_astra_reference_and_enforces_governance(tmp_path):
    csv_bytes = load_panel_bytes()
    exp = all_reference_cases()
    assert hashlib.sha256(csv_bytes).hexdigest() == exp["csv_sha256"]

    v2_pack = json.loads((EXAMPLES / "local-panel-skill-v2.json").read_text("utf-8"))
    with _init_space(tmp_path, "r2-ref") as (inst, app, client, headers, owner_id):
        pv = client.post(
            "/api/v1/research-v3/extensions/preview",
            headers=headers,
            json={"filename": "v2.json", "content": json.dumps(v2_pack)},
        ).json()
        sk_id = _post(client, headers, "/api/v1/research-v3", pv["action_payload"]["body"]).json()["id"]

        item = _upload_csv_dataset(
            client, headers, "A0 synthetic firms", "panel.csv", csv_bytes, ["firm_no", "period"],
            columns_meta={k: {"unit": "index"} for k in ("invest", "output_idx", "wage_idx")},
        )
        session_id, grant_id, selector = _create_compute_session(
            client, headers, owner_id, item["dataset_id"], item["snapshot_id"],
            exp["selector_columns"],
            [{"field": "period", "operator": "between", "value": [2019, 2022]}],
        )

        # Authorized sources endpoint exposes asset metadata without aux_hidden
        srcs = client.get("/api/v1/research-v3/authorized-sources", headers=headers).json()["sources"]
        assert len(srcs) == 1
        src = srcs[0]
        assert src["grant_id"] == grant_id
        assert src["version"] == 1 and src["is_head"] is True
        assert src["key_fields"] == ["firm_no", "period"]
        assert "aux_hidden" not in src["allowed_columns"]

        # Reject requesting out-of-scope aux_hidden column
        bad_asset = {"session_id": session_id, "grant_id": grant_id, "snapshot_id": item["snapshot_id"],
                     "selector": {**selector, "columns": [*exp["selector_columns"], "aux_hidden"]}}
        assert _post(client, headers, "/api/v1/research-v3/template", {
            "asset": bad_asset, "outcome": "output_idx", "exposure": "invest", "skill": sk_id,
        }).status_code == 403

        # Run all 4 reference combinations and assert exact counts, slope, valid_keys, SHA, and stage isolation
        asset_ref = {"session_id": session_id, "grant_id": grant_id, "snapshot_id": item["snapshot_id"]}
        cases = [
            ("output_idx", "", exp["output_idx_2019"], "output_idx_2019"),
            ("output_idx", "period >= 2020", exp["output_idx_2020"], "output_idx_2020"),
            ("wage_idx", "", exp["wage_idx_2019"], "wage_idx_2019"),
            ("wage_idx", "period >= 2020", exp["wage_idx_2020"], "wage_idx_2020"),
        ]
        run_ids = {}
        for outcome, flt, ref, label in cases:
            d = _run_asset_spec(client, headers, sk_id, asset_ref, outcome, "invest", flt, goal=label)
            assert d["state"]["phase"] == "complete"
            assert d["plan"]["source_kind"] == "asset"
            py = d["results"]["Python"]["payload"]
            assert py["input_columns_received"] == exp["selector_columns"]
            assert "aux_hidden" not in py["input_columns_received"]
            assert py["valid_obs"] == ref["valid"]
            assert py["dropped_missing_rows"] == ref["dropped"]
            assert py["per_column_missing"] == ref["missing"]
            assert py["pairs"] == ref["pairs"]
            assert py["slope"] == pytest.approx(ref["slope"])
            assert py["valid_keys"] == ref["keys"]
            assert py["sample_sha256"] == hashlib.sha256(canonical(ref["keys"]).encode("utf-8")).hexdigest()
            assert [row for row in py["valid_keys"] if row[1] == 2018] == []

            decl = d["state"]["summary"]["declarative_checks"]
            assert decl["input_verification"]["valid_obs"] == ref["valid"]
            assert decl["execution_verification"]["status"] == "通过"
            assert decl["execution_verification"]["script_controlled"] is True
            assert decl["execution_verification"]["receipt_complete"] is True
            assert decl["execution_verification"]["sample_digest_matched"] is True
            assert decl["execution_verification"]["numeric_verified"] is True
            assert decl["execution_verification"]["numeric_status"] == "数值已复核"
            assert decl["statistical_conclusion"]["slope"] == pytest.approx(ref["slope"])
            assert decl["sample_summary"]["valid_keys"] == ref["keys"]
            # No raw CSV rows, valid_keys JSON, or secret aux_hidden in plain attempt logs/diagnoses/events
            attempt_logs = "\n".join((a.get("body", {}).get("result") or {}).get("log", "") for a in d["attempts"])
            attempt_diags = "\n".join((a.get("body", {}).get("result") or {}).get("diagnosis", "") for a in d["attempts"])
            event_text = json.dumps(d.get("events", []), ensure_ascii=False)
            assert attempt_logs.startswith("AR3_PY_SUMMARY")
            assert "aux_hidden" not in attempt_logs and "valid_keys" not in attempt_logs
            assert "valid_keys" not in attempt_diags and "valid_keys" not in event_text
            run_ids[label] = d["id"]

        # Controls are explicitly flagged as complete_case_filter_only, not regression adjustment
        d_ctrl = _run_asset_spec(client, headers, sk_id, asset_ref, "output_idx", "invest", controls=["wage_idx"], goal="带控制过滤")
        assert d_ctrl["state"]["summary"]["declarative_checks"]["controls_role"] == "complete_case_filter_only"

        # Delegate projection cannot see valid_keys or approve runs
        tok, dig = credential()
        dlg_tpl = _post(client, headers, "/api/v1/research-v3/template", {
            "asset": asset_ref, "outcome": "output_idx", "exposure": "invest", "skill": sk_id,
        }).json()
        dlg_req = {
            "asset": asset_ref, "method": None, "skill": sk_id, "mode": "explore", "goal": "委托隔离检查",
            "project": "SPEC-01", "seconds": 30, "attempts": 1, "lean": False, "tools": ["Python"],
            "delegate": dig, "design": dlg_tpl["design"],
            "programs": {"Python": ""}, "check_binding": dlg_tpl["check_binding"],
        }
        dlg_pv = client.post("/api/v1/research-v3/preview", headers=headers, json=dlg_req).json()
        dlg_rid = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": dlg_req, "expected": dlg_pv["expected"],
        }).json()["id"]
        sub_h = {"Authorization": f"Bearer {tok}"}
        assert _post(client, sub_h, "/api/v1/research-v3", {
            "action": "submit", "run": dlg_rid, "node": "Python",
            "design": dlg_tpl["design"], "parent": None, "source": dlg_tpl["program"],
        }).status_code == 200
        _wait_run(client, headers, dlg_rid)
        dlg_view = client.get(f"/api/v1/research-v3/{dlg_rid}", headers=sub_h)
        assert dlg_view.status_code == 200, dlg_view.text
        dlg_dump = json.dumps(dlg_view.json())
        assert "valid_keys" not in dlg_dump and "sample_sha256" not in dlg_dump
        assert _post(client, sub_h, "/api/v1/research-v3", {"action": "approve", "request": {}, "expected": {}}).status_code == 403
        # Session delegate cannot read unbound Owner runs or approve
        sess_dlg = _post(client, headers, f"/api/v1/sessions/{session_id}/delegations", {
            "requested_scope": ["run"], "expires_at": now(600),
        })
        assert sess_dlg.status_code == 200, sess_dlg.text
        sd_h = {"Authorization": f"Bearer {sess_dlg.json()['delegate_token']}"}
        assert client.get(f"/api/v1/research-v3/{run_ids['output_idx_2019']}", headers=sd_h).status_code == 403
        assert _post(client, sd_h, "/api/v1/research-v3", {"action": "approve", "request": {}, "expected": {}}).status_code == 403

        # Prepare compute view explicitly on valid V1 binding and confirm /download returns 403
        prep_r = _post(client, headers, "/api/v1/inputs/prepare", {
            "session_id": session_id, "grant_id": grant_id, "snapshot_id": item["snapshot_id"], "selector": selector,
        })
        assert prep_r.status_code == 200, prep_r.text
        prep = prep_r.json()
        assert client.get(f"/api/v1/inputs/{prep['view_ref']}/download", headers=headers).status_code == 403

        # Publish V2 snapshot & rebind session: V1 historical run keeps frozen V1 values + marks is_head=False
        chg_r = _post(client, headers, "/api/v1/changes", {
            "kind": "patch",
            "dataset_id": item["dataset_id"],
            "base_snapshot_id": item["snapshot_id"],
            "reason": "Publish V2 value update",
            "edits": [{"key": {"firm_no": 101, "period": 2019}, "column": "output_idx", "value": 999}],
        })
        assert chg_r.status_code == 200, chg_r.text
        chg = chg_r.json()
        cpv_r = _post(client, headers, f"/api/v1/changes/{chg['candidate_id']}/preview", {})
        assert cpv_r.status_code == 200, cpv_r.text
        cpv = cpv_r.json()
        v2_r = _post(client, headers, f"/api/v1/changes/{chg['candidate_id']}/confirm", {
            "expected_base": item["snapshot_id"],
            "expected_hash": cpv["bound_hash"],
            "reason": "Confirm V2",
        })
        assert v2_r.status_code == 200, v2_r.text
        v2_pub = v2_r.json()
        assert v2_pub["version"] == 2
        rebind_r = _post(client, headers, f"/api/v1/sessions/{session_id}/bindings", {
            "expected_revision": 1,
            "bindings": [{"dataset_id": item["dataset_id"], "snapshot_id": v2_pub["snapshot_id"]}],
        })
        assert rebind_r.status_code == 200, rebind_r.text

        v1_after = client.get(f"/api/v1/research-v3/{run_ids['output_idx_2019']}", headers=headers).json()
        assert v1_after["results"]["Python"]["payload"]["slope"] == pytest.approx(2.375)
        assert v1_after["dataset_status"]["frozen_version"] == 1
        assert v1_after["dataset_status"]["latest_version"] == 2
        assert v1_after["dataset_status"]["is_head"] is False

        # Rebound session snapshot revokes V1 grant usage in template/preview and inputs/prepare
        assert _post(client, headers, "/api/v1/research-v3/template", {
            "asset": asset_ref, "outcome": "output_idx", "exposure": "invest", "skill": sk_id,
        }).status_code == 403
        assert _post(client, headers, "/api/v1/inputs/prepare", {
            "session_id": session_id, "grant_id": grant_id, "snapshot_id": item["snapshot_id"], "selector": selector,
        }).status_code == 403

        # Revoking a grant mid-run immediately halts worker without publishing results
        s2, g2, _ = _create_compute_session(
            client, headers, owner_id, item["dataset_id"], v2_pub["snapshot_id"],
            exp["selector_columns"], [{"field": "period", "operator": "between", "value": [2019, 2022]}],
        )
        mid_req = {
            "asset": {"session_id": s2, "grant_id": g2, "snapshot_id": v2_pub["snapshot_id"]},
            "method": None, "skill": sk_id, "mode": "explore", "goal": "运行中撤权测试",
            "project": "SPEC-01", "seconds": 30, "attempts": 1, "lean": False, "tools": ["Python"],
            "design": {"unit": "enterprise-year", "sample": "全部非缺失", "assumptions": "自由探索",
                       "exposure": "invest", "outcome": "output_idx", "controls": [], "estimator": "Sen slope"},
            "programs": {"Python": "import json, time\ntime.sleep(1.5)\nprint(json.dumps({'slope': 99.0}))\n"},
            "check_binding": None,
        }
        mid_pv_r = client.post("/api/v1/research-v3/preview", headers=headers, json=mid_req)
        assert mid_pv_r.status_code == 200, mid_pv_r.text
        mid_pv = mid_pv_r.json()
        mid_ap_r = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": mid_req, "expected": mid_pv["expected"],
        })
        assert mid_ap_r.status_code == 200, mid_ap_r.text
        mid_id = mid_ap_r.json()["id"]
        assert _post(client, headers, f"/api/v1/grants/{g2}/revoke", {}).status_code == 200
        d_mid = _wait_run(client, headers, mid_id)
        assert d_mid["state"]["phase"] == "revoked"
        assert "Python" not in (d_mid.get("results") or {}) or "slope" not in json.dumps(d_mid.get("results") or {})
        assert _post(client, headers, "/api/v1/research-v3/template", {
            "asset": {"session_id": s2, "grant_id": g2, "snapshot_id": v2_pub["snapshot_id"]},
            "outcome": "output_idx", "exposure": "invest", "skill": sk_id,
        }).status_code == 403


def test_r2_download_grant_rejected_arbitrary_keys_constant_x_and_sen_limits(tmp_path):
    v2_pack = json.loads((EXAMPLES / "local-panel-skill-v2.json").read_text("utf-8"))
    with _init_space(tmp_path, "r2-edge") as (inst, app, client, headers, owner_id):
        pv = client.post(
            "/api/v1/research-v3/extensions/preview",
            headers=headers,
            json={"filename": "v2.json", "content": json.dumps(v2_pack)},
        ).json()
        sk_id = _post(client, headers, "/api/v1/research-v3", pv["action_payload"]["body"]).json()["id"]

        # 1. Reordered 2-key CSV ("t_step, metric_x, metric_y, unit_code") with key_fields=["unit_code", "t_step"]
        reordered_csv = "\n".join([
            "t_step,metric_x,metric_y,unit_code",
            "2021,2,4,B",
            "2020,1,2,A",
            "2021,3,7,A",
            "2020,5,13,B",
        ]).encode("utf-8") + b"\n"
        item1 = _upload_csv_dataset(client, headers, "Reordered keys", "reord.csv", reordered_csv, ["unit_code", "t_step"])
        # Download-only grant MUST be forbidden for research compute
        sd, gd, _ = _create_compute_session(
            client, headers, owner_id, item1["dataset_id"], item1["snapshot_id"],
            ["unit_code", "t_step", "metric_x", "metric_y"], [], capability="download",
        )
        assert _post(client, headers, "/api/v1/research-v3/template", {
            "asset": {"session_id": sd, "grant_id": gd, "snapshot_id": item1["snapshot_id"]},
            "outcome": "metric_y", "exposure": "metric_x", "skill": sk_id,
        }).status_code == 403

        # Compute grant on reordered keys sorts strictly by ["unit_code", "t_step"]
        sc, gc, _ = _create_compute_session(
            client, headers, owner_id, item1["dataset_id"], item1["snapshot_id"],
            ["unit_code", "t_step", "metric_x", "metric_y"], [], capability="compute",
        )
        d1 = _run_asset_spec(
            client, headers, sk_id, {"session_id": sc, "grant_id": gc, "snapshot_id": item1["snapshot_id"]},
            "metric_y", "metric_x", goal="任意主键顺序",
        )
        py1 = d1["results"]["Python"]["payload"]
        assert py1["valid_keys"] == [["A", 2020], ["A", 2021], ["B", 2020], ["B", 2021]]

        # 2. Multi-row constant X (4 rows, all x == 5) -> zero_variance diagnostic
        const_csv = "\n".join([
            "u,t,x,y",
            "1,2020,5,10",
            "1,2021,5,12",
            "2,2020,5,14",
            "2,2021,5,16",
        ]).encode("utf-8") + b"\n"
        c_item = _upload_csv_dataset(client, headers, "Constant X", "const.csv", const_csv, ["u", "t"])
        sc0, gc0, _ = _create_compute_session(
            client, headers, owner_id, c_item["dataset_id"], c_item["snapshot_id"],
            ["u", "t", "x", "y"], [], capability="compute",
        )
        d_const = _run_asset_spec(
            client, headers, sk_id, {"session_id": sc0, "grant_id": gc0, "snapshot_id": c_item["snapshot_id"]},
            "y", "x", goal="常数自变量零变异",
        )
        py_const = d_const["results"]["Python"]["payload"]
        assert py_const["diagnostic"] == "zero_variance" and py_const["valid_obs"] == 4 and py_const["pairs"] == 0
        assert d_const["state"]["summary"]["slope_blocked"] is True
        assert "零变异" in d_const["state"]["summary"]["contract"]

        # 3. Over-limit Sen obs (> MAX_SEN_OBS=2000) MUST reject upfront without silent truncation
        big_lines = ["u,t,x,y"] + [f"1,{i},{i},{2*i}" for i in range(1, MAX_SEN_OBS + 15)]
        big_item = _upload_csv_dataset(client, headers, "Too large Sen", "big.csv", ("\n".join(big_lines) + "\n").encode("utf-8"), ["u", "t"])
        sb, gb, _ = _create_compute_session(
            client, headers, owner_id, big_item["dataset_id"], big_item["snapshot_id"],
            ["u", "t", "x", "y"], [], capability="compute",
        )
        big_r = _post(client, headers, "/api/v1/research-v3/template", {
            "asset": {"session_id": sb, "grant_id": gb, "snapshot_id": big_item["snapshot_id"]},
            "outcome": "y", "exposure": "x", "skill": sk_id,
        })
        assert big_r.status_code == 409


def test_r2_f1_to_f5_unified_spec_receipt_text_keys_and_legacy_audit(tmp_path, monkeypatch):
    csv_bytes = load_panel_bytes()
    exp = all_reference_cases()
    v2_pack = json.loads((EXAMPLES / "local-panel-skill-v2.json").read_text("utf-8"))

    with _init_space(tmp_path, "r2-f1-f5") as (inst, app, client, headers, owner_id):
        pv = client.post(
            "/api/v1/research-v3/extensions/preview",
            headers=headers,
            json={"filename": "v2.json", "content": json.dumps(v2_pack)},
        ).json()
        sk_id = _post(client, headers, "/api/v1/research-v3", pv["action_payload"]["body"]).json()["id"]

        item = _upload_csv_dataset(
            client, headers, "A0 synthetic firms", "panel.csv", csv_bytes, ["firm_no", "period"],
            columns_meta={k: {"unit": "index"} for k in ("invest", "output_idx", "wage_idx")},
        )
        sid, gid, _ = _create_compute_session(
            client, headers, owner_id, item["dataset_id"], item["snapshot_id"],
            exp["selector_columns"], [{"field": "period", "operator": "between", "value": [2019, 2022]}],
        )
        asset_ref = {"session_id": sid, "grant_id": gid, "snapshot_id": item["snapshot_id"]}

        # F1: Individual single-field metadata/digest/skill conflicts rejected upfront without adding runs
        for bad_tpl in (
            {"estimator_id": "ols"},
            {"estimator_version": "7.2"},
            {"template_id": "unknown_tpl"},
            {"key_fields": ["firm_no", "wrong"]},
            {"controls_role": "regression_adjustment"},
            {"unknown_extra": 123},
        ):
            r = _post(client, headers, "/api/v1/research-v3/template", {
                "asset": asset_ref, "outcome": "output_idx", "exposure": "invest", "skill": sk_id, **bad_tpl,
            })
            assert r.status_code in (409, 422), (bad_tpl, r.text)

        tpl = _post(client, headers, "/api/v1/research-v3/template", {
            "asset": asset_ref, "outcome": "output_idx", "exposure": "invest", "skill": sk_id,
        }).json()
        base_req = {
            "asset": asset_ref, "method": None, "skill": sk_id, "mode": "explore", "goal": "F1 单点冲突检查",
            "project": "SPEC-01", "seconds": 30, "attempts": 1, "lean": False, "tools": ["Python"],
            "design": tpl["design"], "programs": {"Python": tpl["program"]}, "check_binding": tpl["check_binding"],
        }
        runs_before = len(client.get("/api/v1/research-v3", headers=headers).json()["runs"])
        for label, bad_patch in (
            ("design_est_id", {"design": {**tpl["design"], "estimator_id": "ols"}}),
            ("design_est_ver", {"design": {**tpl["design"], "estimator_version": "7.2"}}),
            ("design_sample_text", {"design": {**tpl["design"], "sample": "period >= 2020"}}),
            ("cb_ver", {"check_binding": {**tpl["check_binding"], "estimator_version": "7.2"}}),
            ("cb_spec_digest", {"check_binding": {**tpl["check_binding"], "spec_digest": "0" * 64}}),
            ("cb_calc_digest", {"check_binding": {**tpl["check_binding"], "calc_spec_digest": "0" * 64}}),
            ("skill_swap", {"skill": None}),
        ):
            r_pv = client.post("/api/v1/research-v3/preview", headers=headers, json={**base_req, **bad_patch})
            assert r_pv.status_code in (409, 422), (label, r_pv.text)
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == runs_before

        # F2: Simulated tampered receipts (missing sample_sha256, slope=99, pairs=1) MUST quarantine & never pass
        orig_exec = rt.execute
        tok_d, dig_d = credential()

        def _make_mutated_runner(mutator):
            def _wrapped(ledger, job, raw, control):
                res = orig_exec(ledger, job, raw, control)
                if res.get("success") and isinstance(res.get("payload"), dict):
                    pl = dict(res["payload"])
                    mutator(pl)
                    res["payload"] = pl
                    res["receipt"] = digest(pl)
                return res
            return _wrapped

        for mode_label, mutator in (
            ("missing_sha", lambda pl: pl.pop("sample_sha256", None)),
            ("bad_slope", lambda pl: pl.__setitem__("slope", 99.0)),
            ("bad_pairs", lambda pl: pl.__setitem__("pairs", 1)),
        ):
            monkeypatch.setattr(rt, "execute", _make_mutated_runner(mutator))
            req_m = {**base_req, "goal": f"F2-{mode_label}", "delegate": dig_d if mode_label == "missing_sha" else None}
            if req_m["delegate"] is None:
                req_m.pop("delegate")
            p_m = client.post("/api/v1/research-v3/preview", headers=headers, json=req_m).json()
            rid_m = _post(client, headers, "/api/v1/research-v3", {"action": "approve", "request": req_m, "expected": p_m["expected"]}).json()["id"]
            d_m = _wait_run(client, headers, rid_m)
            dc_m = d_m["state"]["summary"]["declarative_checks"]
            assert d_m["state"]["summary"]["slope_blocked"] is True
            assert "检查通过" not in dc_m["pass_status"]
            assert "样本一致" not in d_m["state"]["summary"]["contract"]
            assert dc_m["statistical_conclusion"]["slope"] is None
            for att_m in d_m["attempts"]:
                res_m = att_m.get("body", {}).get("result") or {}
                assert "valid_keys" not in (res_m.get("log") or "")
                assert "valid_keys" not in (res_m.get("diagnosis") or "")
            assert "valid_keys" not in json.dumps(d_m.get("events", []), ensure_ascii=False)
            if mode_label == "missing_sha":
                assert dc_m["execution_verification"]["sample_digest_matched"] is False
                proj_m = client.get(f"/api/v1/research-v3/{rid_m}", headers={"Authorization": f"Bearer {tok_d}"}).json()
                assert proj_m["slope_blocked"] is True and proj_m["declarative_checks"]["sample_digest_matched"] is False
                assert "检查通过" not in proj_m["declarative_checks"]["pass_status"]

        monkeypatch.setattr(rt, "execute", orig_exec)

        # F2: Large sample (> 50,000 combinations, <= MAX_SEN_PAIRS) reports 数值未复核 cleanly without failing
        med_lines = ["u,t,x,y"] + [f"1,{i},{i},{2*i + (i % 3)}" for i in range(1, 380)]
        med_item = _upload_csv_dataset(client, headers, "Medium panel", "med.csv", ("\n".join(med_lines) + "\n").encode("utf-8"), ["u", "t"])
        sm, gm, _ = _create_compute_session(client, headers, owner_id, med_item["dataset_id"], med_item["snapshot_id"], ["u", "t", "x", "y"], [])
        d_med = _run_asset_spec(client, headers, sk_id, {"session_id": sm, "grant_id": gm, "snapshot_id": med_item["snapshot_id"]}, "y", "x", goal="中等规模未复核边界")
        dc_med = d_med["state"]["summary"]["declarative_checks"]
        assert dc_med["execution_verification"]["sample_digest_matched"] is True
        assert dc_med["execution_verification"]["numeric_verified"] is False
        assert dc_med["execution_verification"]["numeric_status"] == "数值未复核"
        assert "数值未复核" in d_med["state"]["summary"]["contract"]

        # F3: Legacy 506a3b9 run with compound filter `year >= 2019 and year <= 2020` stays readable with 旧记录口径冲突
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            leg_p = dict(
                protocol=3, pilot=False, goal="506a3b9 旧复合筛选运行", source_kind="asset", batch=None,
                asset=dict(dataset_id=item["dataset_id"], dataset_name="A0 synthetic firms", snapshot_id=item["snapshot_id"],
                           snapshot_version=1, key_fields=["firm_no", "period"], allowed_columns=exp["selector_columns"],
                           view_hash="h", materialized_rows=24),
                spec={}, input="h",
                design=dict(tpl["design"], sample_filter="year >= 2019 and year <= 2020"),
                design_digest="d", method=None, method_binding="none", frozen_binding=None, assumptions="探索",
                skill=sk_id, checks=["log", "missing_summary"], skill_rules=[], tools={"Python": {}},
                programs={"Python": tpl["program"]}, program_digests={}, code="c",
                capability="program.explore.v1", principal=None, limits=dict(seconds=30, attempts=1),
                proof=None, synthetic=True, columns=exp["selector_columns"], destination="local", min_clusters=30,
                external=False, check_binding=dict(tpl["check_binding"], sample_filter="year >= 2019 and year <= 2020"),
            )
            leg_id = s.append(PLAN, leg_p)["id"]
            s.append(STATE, dict(phase="complete", principal=None, nodes={}, attempts=[], events=[],
                                 summary=dict(contract="受控探索", declarative_checks=dict(pass_status="检查通过")),
                                 expires=now(999)), leg_id)
        idx_res = client.get("/api/v1/research-v3", headers=headers)
        assert idx_res.status_code == 200
        assert any(r["id"] == leg_id and r.get("historical_conflict") for r in idx_res.json()["runs"])
        leg_det = client.get(f"/api/v1/research-v3/{leg_id}", headers=headers)
        assert leg_det.status_code == 200
        leg_j = leg_det.json()
        assert "旧记录口径冲突" in (leg_j.get("historical_mismatch_notice") or "")
        assert leg_j["state"]["summary"]["declarative_checks"]["pass_status"] != "检查通过"

        # F4: Text keys preserve leading zeros ("001", "1", "A02") under both row shuffle & column reorder, and reject unsupported key types
        text_csv_1 = "\n".join([
            "firm_no,period,invest,output_idx",
            "001,2020,1,3",
            "1,2020,2,5",
            "A02,2021,4,9",
        ]).encode("utf-8") + b"\n"
        text_csv_2 = "\n".join([
            "output_idx,period,invest,firm_no",
            "9,2021,4,A02",
            "5,2020,2,1",
            "3,2020,1,001",
        ]).encode("utf-8") + b"\n"
        d_txt1_item = _upload_csv_dataset(client, headers, "Text keys v1", "tk1.csv", text_csv_1, ["firm_no", "period"])
        d_txt2_item = _upload_csv_dataset(client, headers, "Text keys reordered", "tk2.csv", text_csv_2, ["firm_no", "period"])
        st1, gt1, _ = _create_compute_session(client, headers, owner_id, d_txt1_item["dataset_id"], d_txt1_item["snapshot_id"], ["firm_no", "period", "invest", "output_idx"], [])
        st2, gt2, _ = _create_compute_session(client, headers, owner_id, d_txt2_item["dataset_id"], d_txt2_item["snapshot_id"], ["firm_no", "period", "invest", "output_idx"], [])
        r_txt1 = _run_asset_spec(client, headers, sk_id, {"session_id": st1, "grant_id": gt1, "snapshot_id": d_txt1_item["snapshot_id"]}, "output_idx", "invest", goal="文本前导零1")
        r_txt2 = _run_asset_spec(client, headers, sk_id, {"session_id": st2, "grant_id": gt2, "snapshot_id": d_txt2_item["snapshot_id"]}, "output_idx", "invest", goal="文本前导零乱序2")
        py_t1, py_t2 = r_txt1["results"]["Python"]["payload"], r_txt2["results"]["Python"]["payload"]
        assert py_t1["valid_obs"] == 3 and py_t1["valid_keys"] == [["001", 2020], ["1", 2020], ["A02", 2021]]
        assert py_t1["sample_sha256"] == py_t2["sample_sha256"] and py_t1["slope"] == pytest.approx(2.0)

        dec_key_csv = "d_key,period,invest,output_idx\n1.5,2020,1,3\n2.5,2021,2,5\n".encode("utf-8")
        dec_item = _upload_csv_dataset(client, headers, "Decimal key unsupported", "deckey.csv", dec_key_csv, ["d_key", "period"])
        sdc, gdc, _ = _create_compute_session(client, headers, owner_id, dec_item["dataset_id"], dec_item["snapshot_id"], ["d_key", "period", "invest", "output_idx"], [])
        r_dec = _post(client, headers, "/api/v1/research-v3/template", {
            "asset": {"session_id": sdc, "grant_id": gdc, "snapshot_id": dec_item["snapshot_id"]},
            "outcome": "output_idx", "exposure": "invest", "skill": sk_id,
        })
        assert r_dec.status_code == 409 and "主键类型" in r_dec.text

        # F5: Failing runner printing valid_keys & CSV rows never leaks them into logs/diagnosis/events/projection
        from argoism.research_runtime import _safe_python_log
        leaked_err = '{"valid_keys": [["001", 2020], ["A02", 2021]], "rows": [[1, 2]]}\nfirm_no,period,invest,output_idx\n001,2020,1,3\nValueError: intentional boom'
        sanitized = _safe_python_log(None, leaked_err, rc=1)
        assert "001" not in sanitized and "A02" not in sanitized and "valid_keys" not in sanitized or "[redacted]" in sanitized
        assert '[["001"' not in sanitized and "001,2020,1,3" not in sanitized
        # Also verify actual failed run path via free script printing valid_keys before failing
        fail_script = 'import json\nprint(json.dumps({"valid_keys": [["F01", 2019], ["F02", 2020]]}))\nraise RuntimeError("boom")\n'
        decl_cb = {"mode": "declared", "outcome": "output_idx", "exposure": "invest", "controls": [], "sample_filter": "", "estimator": "Sen slope"}
        req_fail = {
            "asset": asset_ref, "method": None, "skill": sk_id, "mode": "explore", "goal": "F5失败日志",
            "project": "SPEC-01", "seconds": 30, "attempts": 1, "lean": False, "tools": ["Python"],
            "design": tpl["design"], "programs": {"Python": fail_script}, "check_binding": decl_cb,
        }
        r_pf = _post(client, headers, "/api/v1/research-v3/preview", req_fail)
        assert r_pf.status_code == 200, r_pf.text
        p_fail = r_pf.json()
        rid_fail = _post(client, headers, "/api/v1/research-v3", {"action": "approve", "request": req_fail, "expected": p_fail["expected"]}).json()["id"]
        d_fail = _wait_run(client, headers, rid_fail)
        for att_f in d_fail["attempts"]:
            res_f = att_f.get("body", {}).get("result") or {}
            assert "F01" not in (res_f.get("log") or "") and "F02" not in (res_f.get("log") or "")
            assert "F01" not in (res_f.get("diagnosis") or "")


def test_r2_f2_pair_counts_boundary_and_tamper_quarantine(tmp_path, monkeypatch):
    """Verify unified host pair stats at 316/317 boundary, duplicate/-0.0 X, type/sum-preserving tampers, and persistence."""
    import copy
    from argoism import research_checks as ck, research_flow as flow

    # 1. Duplicate X (including -0.0 / 0.0 / 0 equivalence), host single-pass reuse, and legal diagnostic states
    dup_csv = "u,t,x,y\n1,2020,0.0,1\n2,2020,-0.0,2\n3,2020,0,3\n4,2020,2,5\n5,2020,2,7\n6,2020,5,11\n"
    call_count = 0
    orig_stats = ck._exposure_pair_stats

    def _counting_stats(rows, exp_col):
        nonlocal call_count
        call_count += 1
        return orig_stats(rows, exp_col)

    monkeypatch.setattr(ck, "_exposure_pair_stats", _counting_stats)
    samp_dup = ck.select_valid_sample(dup_csv, outcome="y", exposure="x", key_fields=["u", "t"], key_types=["integer", "integer"])
    assert call_count == 1
    assert samp_dup["pair_stats"]["distinct_exposure"] == 3
    assert samp_dup["pair_stats"]["total_combinations"] == 15
    assert samp_dup["pair_stats"]["equal_x_pairs"] == 4
    assert samp_dup["pair_stats"]["valid_pairs"] == 11

    spec_dig_dup = ck.calc_spec_digest(outcome="y", exposure="x", key_fields=["u", "t"], key_types=["integer", "integer"])
    ctrl_dup = ck.controlled_a0_program(outcome="y", exposure="x", key_fields=["u", "t"], key_types=["integer", "integer"], spec_digest=spec_dig_dup)
    base_plan = dict(
        pilot=False, skill="sk-1", checks=["log", "missing_summary", "zero_variance_guard"],
        skill_rules=[], tools={"Python": {}},
        asset=dict(key_fields=["u", "t"]),
        canonical_spec=dict(key_fields=["u", "t"], key_types=["integer", "integer"], calc_digest=spec_dig_dup,
                            estimator_id="sen_slope", estimator_version="1.0"),
        design=dict(outcome="y", exposure="x", estimator="Sen slope", sample="全获准范围", assumptions="探索"),
        check_binding=dict(mode="controlled_a0", outcome="y", exposure="x", spec_digest=spec_dig_dup,
                           key_fields=["u", "t"], key_types=["integer", "integer"]),
        programs={"Python": ctrl_dup},
        columns=["u", "t", "x", "y"],
    )
    ok_dup_pl = dict(
        template=ck.CONTROLLED_TEMPLATE_ID, spec_digest=spec_dig_dup, estimator_id="sen_slope", estimator_version="1.0",
        outcome="y", exposure="x", key_fields=["u", "t"], input_columns_received=["u", "t", "x", "y"],
        raw_rows=6, filtered_rows=6, valid_obs=6, dropped_missing_rows=0, per_column_missing={"y": 0, "x": 0},
        distinct_exposure=3, total_combinations=15, equal_x_pairs=4, pairs=11, slope=2.0, diagnostic="ok",
        valid_keys=samp_dup["valid_keys"], sample_sha256=samp_dup["sample_sha256"],
    )
    call_count = 0
    dc_dup_ok = ck.evaluate_declarative_checks(
        base_plan, {"Python": dict(success=True, exit=0, log="AR3_PY_SUMMARY {}", payload=ok_dup_pl, receipt=digest(ok_dup_pl))},
        raw_csv=dup_csv, allowed_fields=["u", "t", "x", "y"],
    )
    assert call_count == 1  # Computed once per evaluate_declarative_checks and reused across checks
    assert dc_dup_ok["pass_status"] == "检查通过" and dc_dup_ok["execution_verification"]["numeric_verified"] is True
    assert dc_dup_ok["statistical_conclusion"]["pairs"] == 11 and dc_dup_ok["statistical_conclusion"]["equal_x_pairs"] == 4

    # Sum-preserving split tamper on duplicate X (12 + 3 == 15) must quarantine
    bad_dup_pl = dict(ok_dup_pl, pairs=12, equal_x_pairs=3)
    dc_dup_bad = ck.evaluate_declarative_checks(
        base_plan, {"Python": dict(success=True, exit=0, log="AR3_PY_SUMMARY {}", payload=bad_dup_pl, receipt=digest(bad_dup_pl))},
        raw_csv=dup_csv, allowed_fields=["u", "t", "x", "y"],
    )
    assert dc_dup_bad["slope_blocked"] is True and dc_dup_bad["receipt_incomplete"] is True
    assert dc_dup_bad["statistical_conclusion"]["slope"] is None and dc_dup_bad["statistical_conclusion"]["pairs"] is None
    assert dc_dup_bad["statistical_conclusion"]["equal_x_pairs"] is None

    # Legal zero_obs / insufficient_obs / zero_variance diagnostics remain intact; wrong pairs on zero_variance quarantined
    for csv_txt, expected_code, pl_patch in (
        ("u,t,x,y\n1,2020,,1\n", "zero_obs", dict(raw_rows=1, filtered_rows=1, valid_obs=0, dropped_missing_rows=1, per_column_missing={"y": 0, "x": 1}, distinct_exposure=0, total_combinations=0, equal_x_pairs=0, pairs=0, slope=None, diagnostic="zero_obs")),
        ("u,t,x,y\n1,2020,5,10\n", "insufficient_obs", dict(raw_rows=1, filtered_rows=1, valid_obs=1, dropped_missing_rows=0, per_column_missing={"y": 0, "x": 0}, distinct_exposure=1, total_combinations=0, equal_x_pairs=0, pairs=0, slope=None, diagnostic="insufficient_obs")),
        ("u,t,x,y\n1,2020,5,10\n2,2020,5,20\n3,2020,5,30\n", "zero_variance", dict(raw_rows=3, filtered_rows=3, valid_obs=3, dropped_missing_rows=0, per_column_missing={"y": 0, "x": 0}, distinct_exposure=1, total_combinations=3, equal_x_pairs=3, pairs=0, slope=None, diagnostic="zero_variance")),
    ):
        s_case = ck.select_valid_sample(csv_txt, outcome="y", exposure="x", key_fields=["u", "t"], key_types=["integer", "integer"])
        pl_case = dict(ok_dup_pl, **pl_patch, valid_keys=s_case["valid_keys"], sample_sha256=s_case["sample_sha256"])
        dc_case = ck.evaluate_declarative_checks(
            base_plan, {"Python": dict(success=True, exit=0, log="AR3_PY_SUMMARY {}", payload=pl_case, receipt=digest(pl_case))},
            raw_csv=csv_txt, allowed_fields=["u", "t", "x", "y"],
        )
        assert dc_case["slope_blocked"] is True and not dc_case.get("receipt_incomplete")
        assert any(item["code"] == expected_code for item in dc_case["results"] if item["status"] == "failed")
        if expected_code == "zero_variance":
            bad_zv = dict(pl_case, pairs=1, equal_x_pairs=2)
            dc_zv_bad = ck.evaluate_declarative_checks(
                base_plan, {"Python": dict(success=True, exit=0, log="AR3_PY_SUMMARY {}", payload=bad_zv, receipt=digest(bad_zv))},
                raw_csv=csv_txt, allowed_fields=["u", "t", "x", "y"],
            )
            assert dc_zv_bad["receipt_incomplete"] is True and dc_zv_bad["statistical_conclusion"]["pairs"] is None

    monkeypatch.setattr(ck, "_exposure_pair_stats", orig_stats)

    # 2. Live API 316-row (49,770 <= 50,000 -> 数值已复核) vs 317-row (50,086 > 50,000 -> 数值未复核) + persisted tamper
    v2_pack = json.loads((EXAMPLES / "local-panel-skill-v2.json").read_text("utf-8"))
    with _init_space(tmp_path, "r2-f2-pair") as (inst, app, client, headers, owner_id):
        pv_sk = client.post(
            "/api/v1/research-v3/extensions/preview",
            headers=headers,
            json={"filename": "v2.json", "content": json.dumps(v2_pack)},
        ).json()
        sk_id = _post(client, headers, "/api/v1/research-v3", pv_sk["action_payload"]["body"]).json()["id"]

        def _setup_panel(n_rows, label):
            csv_b = ("firm_no,period,invest,output_idx\n" + "".join(f"{i},2020,{i},{2 * i + 1}\n" for i in range(1, n_rows + 1))).encode("utf-8")
            it = _upload_csv_dataset(client, headers, label, f"p{n_rows}.csv", csv_b, ["firm_no", "period"])
            sid, gid, _ = _create_compute_session(client, headers, owner_id, it["dataset_id"], it["snapshot_id"], ["firm_no", "period", "invest", "output_idx"], [])
            return dict(session_id=sid, grant_id=gid, snapshot_id=it["snapshot_id"]), csv_b

        ref316, _ = _setup_panel(316, "Panel 316")
        d316 = _run_asset_spec(client, headers, sk_id, ref316, "output_idx", "invest", goal="Boundary 316")
        dc316 = d316["state"]["summary"]["declarative_checks"]
        assert dc316["pass_status"] == "检查通过"
        assert dc316["execution_verification"]["numeric_verified"] is True
        assert dc316["execution_verification"]["numeric_status"] == "数值已复核"
        assert dc316["statistical_conclusion"]["pairs"] == 49_770
        assert dc316["statistical_conclusion"]["equal_x_pairs"] == 0
        assert dc316["statistical_conclusion"]["slope"] == pytest.approx(2.0)

        ref317, raw317 = _setup_panel(317, "Panel 317")
        tpl317 = _post(client, headers, "/api/v1/research-v3/template", {
            "asset": ref317, "outcome": "output_idx", "exposure": "invest", "skill": sk_id,
        }).json()
        tok_d, dig_d = credential()
        req317 = {
            "asset": ref317, "method": None, "skill": sk_id, "mode": "explore", "goal": "Boundary 317 clean",
            "project": "SPEC-01", "seconds": 30, "attempts": 1, "lean": False, "tools": ["Python"],
            "design": tpl317["design"], "check_binding": tpl317["check_binding"], "programs": {"Python": tpl317["program"]},
        }
        pv317 = _post(client, headers, "/api/v1/research-v3/preview", req317).json()

        orig_exec = rt.execute
        captured = {}

        def _capture_and_tamper(ledger, job, raw, control):
            res = orig_exec(ledger, job, raw, control)
            if "clean" not in captured:
                captured["clean"] = copy.deepcopy(res)
                return res
            tampered = copy.deepcopy(res)
            tampered["payload"].update(pairs=1, equal_x_pairs=50_085)
            tampered["receipt"] = digest(tampered["payload"])
            return tampered

        monkeypatch.setattr(rt, "execute", _capture_and_tamper)
        # Clean 317 run: accepted with 数值未复核
        rid317_ok = _post(client, headers, "/api/v1/research-v3", {"action": "approve", "request": req317, "expected": pv317["expected"]}).json()["id"]
        d317_ok = _wait_run(client, headers, rid317_ok)
        dc317_ok = d317_ok["state"]["summary"]["declarative_checks"]
        assert dc317_ok["pass_status"] == "检查通过"
        assert dc317_ok["execution_verification"]["receipt_complete"] is True
        assert dc317_ok["execution_verification"]["sample_digest_matched"] is True
        assert dc317_ok["execution_verification"]["numeric_verified"] is False
        assert dc317_ok["execution_verification"]["numeric_status"] == "数值未复核"
        assert dc317_ok["statistical_conclusion"]["pairs"] == 50_086
        assert dc317_ok["statistical_conclusion"]["equal_x_pairs"] == 0
        assert dc317_ok["statistical_conclusion"]["slope"] == pytest.approx(2.0)

        # Matrix of tampered receipts on 317 rows evaluated through flow.conclusion
        clean_res = captured["clean"]
        muts = [
            ("wrong_distinct", lambda p: p.__setitem__("distinct_exposure", 1)),
            ("wrong_pairs_sum_same", lambda p: p.update(pairs=1, equal_x_pairs=50_085)),
            ("bool_pairs", lambda p: p.__setitem__("pairs", True)),
            ("bool_equal_x", lambda p: p.__setitem__("equal_x_pairs", False)),
            ("float_distinct", lambda p: p.__setitem__("distinct_exposure", 317.0)),
            ("missing_distinct", lambda p: p.pop("distinct_exposure", None)),
            ("missing_equal_x", lambda p: p.pop("equal_x_pairs", None)),
            ("missing_pairs", lambda p: p.pop("pairs", None)),
            ("missing_total", lambda p: p.pop("total_combinations", None)),
            ("missing_sha", lambda p: p.pop("sample_sha256", None)),
        ]
        for label, mutate in muts:
            bad = copy.deepcopy(clean_res)
            mutate(bad["payload"])
            bad["receipt"] = digest(bad["payload"])
            summ = flow.conclusion(pv317["plan"], {"Python": bad}, raw_csv=raw317, allowed_fields=["firm_no", "period", "invest", "output_idx"])
            dc_bad = summ["declarative_checks"]
            assert summ["slope_blocked"] is True, label
            assert dc_bad["receipt_incomplete"] is True and dc_bad["consistency_mismatch"] is True, label
            assert "检查通过" not in dc_bad["pass_status"] and "检查通过" not in summ["contract"], label
            assert "可报告" not in dc_bad["statistical_conclusion"]["status"], label
            assert dc_bad["statistical_conclusion"]["slope"] is None, label
            assert dc_bad["statistical_conclusion"]["pairs"] is None, label
            assert dc_bad["statistical_conclusion"]["equal_x_pairs"] is None, label
            assert dc_bad["execution_verification"]["receipt_complete"] is False, label
            assert dc_bad["execution_verification"]["numeric_verified"] is False, label
            if label == "missing_sha":
                assert dc_bad["execution_verification"]["sample_digest_matched"] is False

        # Persisted tampered 317-row run: re-read owner detail, agent projection & check raw evidence preserved
        req317_bad = dict(req317, goal="Boundary 317 tampered", delegate=dig_d)
        pv317_bad = _post(client, headers, "/api/v1/research-v3/preview", req317_bad).json()
        rid317_bad = _post(client, headers, "/api/v1/research-v3", {"action": "approve", "request": req317_bad, "expected": pv317_bad["expected"]}).json()["id"]
        _wait_run(client, headers, rid317_bad)
        d_bad = client.get(f"/api/v1/research-v3/{rid317_bad}", headers=headers).json()
        sm_bad = d_bad["state"]["summary"]
        dc_p = sm_bad["declarative_checks"]
        assert sm_bad["slope_blocked"] is True
        assert dc_p["receipt_incomplete"] is True and dc_p["consistency_mismatch"] is True
        assert "检查通过" not in sm_bad["contract"] and "可报告" not in dc_p["statistical_conclusion"]["status"]
        assert dc_p["statistical_conclusion"]["slope"] is None
        assert dc_p["statistical_conclusion"]["pairs"] is None
        assert dc_p["statistical_conclusion"]["equal_x_pairs"] is None
        assert dc_p["execution_verification"]["receipt_complete"] is False
        assert dc_p["execution_verification"]["numeric_verified"] is False
        # Raw tampered evidence preserved on attempt record
        assert d_bad["attempts"][0]["body"]["result"]["payload"]["pairs"] == 1
        assert d_bad["attempts"][0]["body"]["result"]["payload"]["equal_x_pairs"] == 50_085
        # Delegate / Agent summary projection must also stay quarantined
        proj_bad = client.get(f"/api/v1/research-v3/{rid317_bad}", headers={"Authorization": f"Bearer {tok_d}"}).json()
        assert proj_bad["slope_blocked"] is True and "aggregate" not in proj_bad
        pdc = proj_bad["declarative_checks"]
        assert pdc["receipt_incomplete"] is True and pdc["consistency_mismatch"] is True
        assert pdc["numeric_verified"] is False and "检查通过" not in pdc["pass_status"]

