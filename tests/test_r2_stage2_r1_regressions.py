"""R2 Stage 2 R1 regressions (R1-A variable identity, R1-B strict parsing & terminal states, R1-C Stata primary source).

Uses strictly in-repo fixtures (panel.synthetic() + synthetic stubs); zero dependency on prep/ or archived evidence dirs.
"""
import copy
import csv
import hashlib
import io
import json
import time

import pytest

from argoism import research_asset_twfe as twfe
from argoism import research_flow as flow
from argoism import research_panel as panel
from argoism import research_runtime as rt
from argoism.core import digest, now
from sdk.research import credential
from tests.test_r2_a0_asset_flow import _create_compute_session, _upload_csv_dataset
from tests.test_r2_a0_blockers import _init_space, _post
from tests.test_r2_stage2_twfe import (
    STANDARD_UNITS,
    _build_asset_twfe_request,
    _format_stata_table_and_keys,
    _install_upstream,
    _make_baseline_pair,
    _portable_csv_bytes,
)


def _wait_terminal(client, headers, run_id, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        d = client.get(f"/api/v1/research-v3/{run_id}", headers=headers).json()
        if d["state"]["phase"] != "active":
            return d
        time.sleep(0.15)
    raise AssertionError(f"Run {run_id} stayed active past {timeout}s")


def _build_canonical_raw_artifacts(canon_bytes, entity_map, *, estimates=None):
    """Build matched raw Stata (log/table/sample/payload) and raw Python canonical payload for stubs."""
    est_info = twfe.estimate_sample(canon_bytes)
    rows_k = []
    for rec in csv.DictReader(io.StringIO(canon_bytes.decode("utf-8"))):
        if any(str(rec[c]).strip() == "" for c in (twfe.Y_COL, *twfe.X_COLS)):
            continue
        rows_k.append((int(rec[twfe.ENTITY_COL]), int(rec[twfe.YEAR_COL])))
    while rows_k:
        ec, yc = {}, {}
        for ei, yi in rows_k:
            ec[ei] = ec.get(ei, 0) + 1
            yc[yi] = yc.get(yi, 0) + 1
        kept = [(ei, yi) for ei, yi in rows_k if ec[ei] > 1 and yc[yi] > 1]
        if len(kept) == len(rows_k):
            break
        rows_k = kept
    rows_k.sort()
    by_id_raw = {int(e["id"]): e["raw"] for e in entity_map}
    by_id_type = {int(e["id"]): e["type"] for e in entity_map}
    dec = sorted(
        ((0, by_id_raw[ei]) if by_id_type[ei] == "integer" else (1, by_id_raw[ei]), yi, [by_id_raw[ei], yi])
        for ei, yi in rows_k
    )
    decoded_keys = [item[2] for item in dec]
    sample_sha = digest(decoded_keys)
    role_est = estimates or {
        role: [0.059381547623173804 + idx * 0.01, 0.08176475334804081, 0.4725154658085998,
               -0.1066097264001177 + idx * 0.01, 0.2253728216464653 + idx * 0.01]
        for idx, role in enumerate(twfe.MODEL_ROLES)
    }
    rank = len(panel.C) + len(est_info["years"])
    common = dict(
        diagnostic="ok",
        N=est_info["final_n"],
        G=est_info["final_g"],
        df=est_info["final_g"] - 1,
        rank=rank,
        years=est_info["years"],
        base=est_info["base"],
        fe=["code", "year"],
        cluster="code",
        complete=est_info["complete"],
        rounds=est_info["rounds"],
        omitted=[],
    )
    st_pl = dict(
        common,
        stata_df_m=rank - 1,
        stata_model="fe",
        stata_clustvar=twfe.ENTITY_COL,
        keys=decoded_keys,
        sample_sha256=sample_sha,
        estimates=copy.deepcopy(role_est),
    )
    py_pl = dict(
        common,
        keys=decoded_keys,
        sample_sha256=sample_sha,
        estimates=copy.deepcopy(role_est),
    )
    py_raw = dict(
        common,
        keys=[[ei, yi] for ei, yi in rows_k],
        estimates={twfe.ROLE_TO_CANON[r]: list(role_est[r]) for r in twfe.MODEL_ROLES},
    )
    table, sample = _format_stata_table_and_keys(st_pl, entity_map)
    bx, sx, px, lx, hx = role_est[panel.X]
    log = (
        "xtreg _argo_y _argo_x _argo_c1, fe vce(cluster _argo_id)\n"
        f"                            (Std. err. adjusted for {common['G']} clusters in _argo_id)\n"
        f"     _argo_x |   {bx:.7f}   {sx:.7f}    0.73   0.473   {lx:.7f}   {hx:.7f}\n"
        "ARGOISM_TWFE_COMPLETE\n"
    )
    return dict(st_pl=st_pl, py_pl=py_pl, py_raw=py_raw, table=table, sample=sample, log=log)


def test_r1a_economic_variable_binding_five_cases(tmp_path):
    """R1-A: standard+hq (canonical, wrong Y=hq, swapped X/Y, swapped controls) + legitimate custom alias."""
    with _init_space(tmp_path, "r1a-binding") as (inst, app, client, headers, owner_id):
        method_rec, skill_rec = _install_upstream(client, headers)
        rows = panel.synthetic().splitlines()
        raw_hq = ("\n".join([rows[0] + ",hq"] + [row + "," + str(i % 13) for i, row in enumerate(rows[1:])]) + "\n").encode("utf-8")
        units_hq = dict(STANDARD_UNITS, hq="another outcome")
        ds = _upload_csv_dataset(
            client, headers, "A0 双因变量面板", "panel_hq.csv", raw_hq, ["code", "year"],
            columns_meta={k: {"unit": v} for k, v in units_hq.items()},
        )
        sid, gid, _ = _create_compute_session(
            client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"], list(panel.FIELDS) + ["hq"], [],
            purpose="R1-A check", capability="compute",
        )
        asset = dict(session_id=sid, grant_id=gid, snapshot_id=ds["snapshot_id"])
        tpl_base = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset}).json()
        mp = tpl_base["field_mapping"]
        assert tpl_base["mapping_valid"] is True
        assert tpl_base["outcome_source"] == "TFP_LP"
        assert tpl_base["exposure_source"] == panel.X
        assert tpl_base["sample_estimate"]["final_n"] == 253

        # 1. Canonical preview passes
        req_ok = _build_asset_twfe_request(asset, method_rec["id"], skill_rec["id"], mp, goal="R1-A canonical")
        pv_ok = _post(client, headers, "/api/v1/research-v3/preview", req_ok)
        assert pv_ok.status_code == 200, pv_ok.text
        plan_ok = pv_ok.json()["plan"]
        assert plan_ok["design"]["outcome"] == "TFP_LP"
        assert plan_ok["asset_twfe"]["outcome_source"] == "TFP_LP"

        # 2-4. Wrong outcome=hq, swapped X/Y, swapped known controls MUST fail template, preview, and direct approve!
        bad_cases = [
            ("wrong_outcome_hq", dict(mp, outcome="hq")),
            ("swapped_xy", dict(mp, outcome=panel.X, **{panel.X: "TFP_LP"})),
            ("swapped_controls", dict(mp, size="lage", lage="size")),
        ]
        for label, bad_mp in bad_cases:
            t_bad = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset, "field_mapping": bad_mp})
            assert t_bad.status_code == 200 and t_bad.json()["mapping_valid"] is False, label
            assert t_bad.json()["mapping_error"], label
            req_bad = _build_asset_twfe_request(asset, method_rec["id"], skill_rec["id"], bad_mp, goal=label)
            assert _post(client, headers, "/api/v1/research-v3/preview", req_bad).status_code == 409, label
            # Direct approve with canonical's expected digest must also reject!
            assert _post(client, headers, "/api/v1/research-v3", {
                "action": "approve", "request": req_bad, "expected": pv_ok.json()["expected"],
            }).status_code == 409, label
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == 0

        # 5. Legitimate custom aliases with one column intentionally missing unit
        csv_bytes, p2_map, p2_meta, p2_cols = _portable_csv_bytes()
        p2_meta_missing = copy.deepcopy(p2_meta)
        p2_meta_missing["c_market"] = {}  # intentionally unlabeled unit
        ds2 = _upload_csv_dataset(client, headers, "异名合法面板", "alias_panel.csv", csv_bytes, ["firm_id", "yr"], columns_meta=p2_meta_missing)
        s2, g2, _ = _create_compute_session(
            client, headers, owner_id, ds2["dataset_id"], ds2["snapshot_id"],
            [c for c in p2_cols if c != "aux_hidden"],
            [{"field": "yr", "operator": "between", "value": [2014, 2021]}],
            purpose="R1-A alias", capability="compute",
        )
        asset2 = dict(session_id=s2, grant_id=g2, snapshot_id=ds2["snapshot_id"])
        t_alias = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset2, "field_mapping": p2_map})
        assert t_alias.status_code == 200 and t_alias.json()["mapping_valid"] is True
        assert t_alias.json()["outcome_source"] == "y_tfp"
        assert t_alias.json()["exposure_source"] == "x_dig"
        assert "c_market" in t_alias.json()["missing_units"]
        assert "outcome" in t_alias.json()["custom_aliases"]
        req_alias = _build_asset_twfe_request(asset2, method_rec["id"], skill_rec["id"], p2_map, goal="R1-A alias preview")
        pv_alias = _post(client, headers, "/api/v1/research-v3/preview", req_alias)
        assert pv_alias.status_code == 200
        pa = pv_alias.json()["plan"]
        assert pa["design"]["outcome"] == "TFP_LP"
        assert pa["asset_twfe"]["outcome_source"] == "y_tfp"
        assert pa["asset_twfe"]["exposure_source"] == "x_dig"
        assert "c_market" in pa["asset_twfe"]["missing_units"]
        # Changing mapping invalidates previous expected digest
        req_changed = dict(req_alias, field_mapping=dict(p2_map, size="c_lage", lage="c_size"))
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": req_changed, "expected": pv_alias.json()["expected"],
        }).status_code == 409
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == 0


def test_r1b_strict_raw_parsers_and_comparator():
    """R1-B: reject duplicate lines, missing diagnostic/N/G, fractional/bool keys, null CI/G, and raw/payload drift."""
    p, base_res, sv = _make_baseline_pair()
    em = p["asset_twfe"]["entity_map"]
    st_table = base_res["Stata"]["table"]
    st_keys = base_res["Stata"]["sample"]
    st_log = base_res["Stata"]["log"]

    # Valid baseline parse succeeds
    parsed_ok = twfe.parse_stata_report(st_table, st_keys, em)
    assert parsed_ok["diagnostic"] == "ok" and parsed_ok["N"] == base_res["Stata"]["payload"]["N"]

    # Duplicate _argo_c1 (both conflicting value 99 AND identical duplicate)
    with pytest.raises(ValueError, match="重复行"):
        twfe.parse_stata_report(st_table.replace("_argo_c1 ", "_argo_c1 99 1 0.4 97 101\n_argo_c1 ", 1), st_keys, em)
    orig_c1 = next(ln for ln in st_table.splitlines() if ln.startswith("_argo_c1 "))
    with pytest.raises(ValueError, match="重复行"):
        twfe.parse_stata_report(st_table + orig_c1 + "\n", st_keys, em)

    # Duplicate complete / diagnostic / model / years & missing diagnostic / missing complete / missing estimate row
    for line_prefix in ("complete ", "diagnostic ", "model ", "years "):
        dup_ln = next(ln for ln in st_table.splitlines() if ln.startswith(line_prefix))
        with pytest.raises(ValueError, match="重复行"):
            twfe.parse_stata_report(dup_ln + "\n" + st_table, st_keys, em)
    with pytest.raises(ValueError, match="diagnostic"):
        twfe.parse_stata_report(st_table.replace("diagnostic ok\n", ""), st_keys, em)
    with pytest.raises(ValueError, match="complete"):
        twfe.parse_stata_report(st_table.replace(f"complete {parsed_ok['complete']}\n", ""), st_keys, em)
    with pytest.raises(ValueError, match="缺少必需估计行"):
        twfe.parse_stata_report("\n".join(ln for ln in st_table.splitlines() if not ln.startswith("_argo_c9 ")) + "\n", st_keys, em)

    # Strict raw Python parser checks
    raw_py = dict(
        diagnostic="ok",
        N=parsed_ok["N"], G=parsed_ok["G"], df=parsed_ok["df"], rank=parsed_ok["rank"],
        years=parsed_ok["years"], base=parsed_ok["base"], fe=["code", "year"], cluster="code",
        complete=parsed_ok["complete"], rounds=parsed_ok["rounds"], omitted=[],
        keys=[[i, yr] for i in range(1, 33) for yr in parsed_ok["years"]],
        estimates={twfe.ROLE_TO_CANON[r]: list(parsed_ok["estimates"][r]) for r in twfe.MODEL_ROLES},
    )
    assert twfe.parse_python_payload(raw_py, em)["N"] == parsed_ok["N"]
    # String keys '001', '1', 'A02' stay distinct
    em_str = [{"id": 1, "raw": "001", "type": "string"}, {"id": 2, "raw": "1", "type": "string"}, {"id": 3, "raw": "A02", "type": "string"}]
    k_str, _ = twfe._decode_keys([[1, 2020], [2, 2020], [3, 2020]], em_str, from_csv=False)
    assert {k[0] for k in k_str} == {"001", "1", "A02"}

    for mut_label, mut_fn in [
        ("missing_N", lambda d: d.pop("N")),
        ("missing_G", lambda d: d.pop("G")),
        ("fractional_key", lambda d: d["keys"][0].__setitem__(0, 1.5)),
        ("bool_key", lambda d: d["keys"][0].__setitem__(0, True)),
        ("float_N", lambda d: d.__setitem__("N", float(d["N"]))),
        ("bool_G", lambda d: d.__setitem__("G", True)),
        ("null_ci", lambda d: d["estimates"]["_argo_c1"].__setitem__(3, None)),
    ]:
        bad = copy.deepcopy(raw_py)
        mut_fn(bad)
        with pytest.raises(ValueError, match="."):
            twfe.parse_python_payload(bad, em)

    # Comparator handles null CI, null G, and duplicate raw table WITHOUT TypeError
    p2, r2, sv2 = _make_baseline_pair()
    r2["Python"]["payload"]["estimates"]["size"][3] = None
    r2["Python"]["receipt"] = digest(r2["Python"]["payload"])
    q_ci = twfe.evaluate_comparison(p2, r2, sv2)
    assert q_ci["quarantined"] is True and q_ci["reportable"] is False and q_ci["stage_failed"] == "numeric"
    assert q_ci["merged_estimates"] is None

    p3, r3, sv3 = _make_baseline_pair()
    r3["Python"]["payload"]["G"] = None
    r3["Python"]["receipt"] = digest(r3["Python"]["payload"])
    q_g = twfe.evaluate_comparison(p3, r3, sv3)
    assert q_g["quarantined"] is True and q_g["reportable"] is False and q_g["stage_failed"] == "sample"

    p4, r4, sv4 = _make_baseline_pair()
    r4["Stata"]["table"] = st_table.replace("_argo_c1 ", "_argo_c1 99 1 0.4 97 101\n_argo_c1 ", 1)
    q_dup = twfe.evaluate_comparison(p4, r4, sv4)
    assert q_dup["quarantined"] is True and q_dup["reportable"] is False and q_dup["stage_failed"] == "identity"

    # verify_skill_rule also blocks duplicate _argo_x row in report.txt
    p_sv = dict(
        capability=twfe.CAPABILITY,
        design=panel.DESIGN,
        skill_rules=[dict(id="log-verification-protocol:no-log-no-claim", rule_version="1.0")],
    )
    bx, sx, _, lx, hx = parsed_ok["estimates"][panel.X]
    res_sv = {
        "Stata": dict(
            payload=parsed_ok,
            log=(
                "xtreg _argo_y _argo_x, fe vce(cluster _argo_id)\n"
                f"(Std. err. adjusted for {parsed_ok['G']} clusters in _argo_id)\n"
                f"_argo_x | {bx:.7f} {sx:.7f} 1.0 0.3 {lx:.7f} {hx:.7f}\n"
                "ARGOISM_TWFE_COMPLETE\n"
            ),
            table=st_table.replace("_argo_x ", "_argo_x 99 1 0.4 97 101\n_argo_x ", 1),
            sample=st_keys,
        )
    }
    assert flow.verify_skill_rule(p_sv, res_sv)["status"] == "unverified"


def test_r1b_persisted_terminal_states_and_delegate_readback(tmp_path, monkeypatch):
    """R1-B: duplicate row, null CI, and unexpected conclusion error MUST terminate promptly with 2 attempts and safe Delegate readback."""
    cases = ("dup_bypass_raw", "dup_parser_fail", "missing_ci", "conclusion_boom")
    real_conclusion = flow.conclusion

    for idx, mode in enumerate(cases):
        def _make_stub(cur_mode):
            def _stub(ledger, job, raw, control):
                eng = job["manifest"]["engine"]
                art = _build_canonical_raw_artifacts(raw, job["entity_map"])
                script = rt.prepare(job["manifest"], job["source"])
                res = dict(
                    success=True, exit=0, elapsed=0.01, diagnosis="",
                    input=job["input"], environment=job["environment"],
                    program=hashlib.sha256(script.encode()).hexdigest(),
                )
                if eng == "Stata":
                    table = art["table"]
                    if cur_mode in ("dup_bypass_raw", "dup_parser_fail"):
                        table = table.replace("_argo_c1 ", "_argo_c1 99 1 0.4 97 101\n_argo_c1 ", 1)
                    res.update(version="18.0", log=art["log"], table=table, sample=art["sample"])
                    if cur_mode == "dup_parser_fail":
                        try:
                            pl = twfe.parse_stata_report(table, art["sample"], job["entity_map"])
                        except ValueError as err:
                            return dict(res, success=False, exit=0, diagnosis=f"回执校验失败：{err}")
                    else:
                        pl = art["st_pl"]
                else:
                    pl = art["py_pl"]
                    if cur_mode == "missing_ci":
                        pl["estimates"]["size"][3] = None
                return dict(res, payload=pl, receipt=digest(pl))
            return _stub

        monkeypatch.setattr(rt, "execute", _make_stub(mode))
        if mode == "conclusion_boom":
            def _boom(*args, **kwargs):
                raise RuntimeError("injected conclusion failure")
            monkeypatch.setattr(flow, "conclusion", _boom)
        else:
            monkeypatch.setattr(flow, "conclusion", real_conclusion)

        with _init_space(tmp_path, f"r1b-{mode}-{idx}") as (inst, app, client, headers, owner_id):
            method_rec, skill_rec = _install_upstream(client, headers)
            ds = _upload_csv_dataset(
                client, headers, f"R1B-{mode}", f"{mode}.csv", panel.synthetic(), ["code", "year"],
                columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
            )
            sid, gid, _ = _create_compute_session(client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"], list(panel.FIELDS), [])
            asset = dict(session_id=sid, grant_id=gid, snapshot_id=ds["snapshot_id"])
            tpl = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset}).json()
            dlg_tok, dlg_sha = credential()
            req = _build_asset_twfe_request(asset, method_rec["id"], skill_rec["id"], tpl["field_mapping"], goal=f"R1-B {mode}")
            req["delegate"] = dlg_sha
            pv = _post(client, headers, "/api/v1/research-v3/preview", req).json()
            run_id = _post(client, headers, "/api/v1/research-v3", {"action": "approve", "request": req, "expected": pv["expected"]}).json()["id"]

            detail = _wait_terminal(client, headers, run_id, timeout=15)
            # Reload fresh from SQLite
            reloaded = client.get(f"/api/v1/research-v3/{run_id}", headers=headers).json()
            assert reloaded["state"]["phase"] != "active", mode
            assert len(reloaded["attempts"]) == 2, f"{mode}: expected 2 attempts, got {len(reloaded['attempts'])}"
            tw = reloaded["state"]["summary"]["asset_twfe"]
            assert tw["quarantined"] is True and tw["reportable"] is False, mode
            assert tw["merged_estimates"] is None, mode

            if mode == "dup_parser_fail":
                assert reloaded["state"]["phase"] == "failed"
                assert reloaded["state"]["nodes"]["Python"]["state"] == "done"
                assert reloaded["state"]["nodes"]["Stata"]["state"] == "failed"
            elif mode == "conclusion_boom":
                assert reloaded["state"]["phase"] == "failed"
                assert reloaded["state"]["terminal_reason"] == "verification_error"
            else:
                assert reloaded["state"]["phase"] == "complete"

            # Real bound Delegate readback
            dlg_r = client.get(f"/api/v1/research-v3/{run_id}", headers={"Authorization": f"Bearer {dlg_tok}"})
            assert dlg_r.status_code == 200, dlg_r.text
            dj = dlg_r.json()
            assert "aggregate" not in dj, mode
            assert dj["slope_blocked"] is True
            assert dj["twfe_summary"]["reportable"] is False and dj["twfe_summary"]["quarantined"] is True
            # Ensure zero raw numeric diffs leaked to Delegate
            dlg_txt = json.dumps(dj["twfe_summary"], ensure_ascii=False)
            assert "differences" not in dj["twfe_summary"]
            assert "0.059381" not in dlg_txt and "entity_map" not in dlg_txt and "keys" not in dj["twfe_summary"]

            # Unbound credentials stay denied (401 unknown token; 403 real session delegate not bound to run)
            other_tok, _ = credential()
            assert client.get(f"/api/v1/research-v3/{run_id}", headers={"Authorization": f"Bearer {other_tok}"}).status_code == 401
            sess_dlg = _post(client, headers, f"/api/v1/sessions/{sid}/delegations", {
                "requested_scope": ["run"], "expires_at": now(600),
            })
            assert sess_dlg.status_code == 200
            assert client.get(f"/api/v1/research-v3/{run_id}", headers={"Authorization": f"Bearer {sess_dlg.json()['delegate_token']}"}).status_code == 403

    monkeypatch.setattr(flow, "conclusion", real_conclusion)


def test_r1c_stata_primary_within_tol_out_of_tol_and_p05_boundary(tmp_path, monkeypatch):
    """R1-C: Stata is the single primary estimate source for Owner, merged_estimates, chart data, and Delegate aggregate."""
    # 1. Within-tolerance (+1e-9 on Python core b): Stata value MUST win identically in Owner & Delegate
    def _stub_within(ledger, job, raw, control):
        eng = job["manifest"]["engine"]
        art = _build_canonical_raw_artifacts(raw, job["entity_map"])
        script = rt.prepare(job["manifest"], job["source"])
        res = dict(
            success=True, exit=0, elapsed=0.01, diagnosis="",
            input=job["input"], environment=job["environment"],
            program=hashlib.sha256(script.encode()).hexdigest(),
        )
        if eng == "Stata":
            res.update(version="18.0", log=art["log"], table=art["table"], sample=art["sample"])
            pl = art["st_pl"]
        else:
            pl = art["py_pl"]
            pl["estimates"][panel.X][0] += 1e-9
        return dict(res, payload=pl, receipt=digest(pl))

    monkeypatch.setattr(rt, "execute", _stub_within)
    with _init_space(tmp_path, "r1c-within") as (inst, app, client, headers, owner_id):
        method_rec, skill_rec = _install_upstream(client, headers)
        ds = _upload_csv_dataset(
            client, headers, "R1C 主来源对照", "r1c.csv", panel.synthetic(), ["code", "year"],
            columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        )
        sid, gid, _ = _create_compute_session(client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"], list(panel.FIELDS), [])
        asset = dict(session_id=sid, grant_id=gid, snapshot_id=ds["snapshot_id"])
        tpl = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset}).json()
        dlg_tok, dlg_sha = credential()
        req = _build_asset_twfe_request(asset, method_rec["id"], skill_rec["id"], tpl["field_mapping"], goal="R1-C within tol")
        req["delegate"] = dlg_sha
        pv = _post(client, headers, "/api/v1/research-v3/preview", req).json()
        run_id = _post(client, headers, "/api/v1/research-v3", {"action": "approve", "request": req, "expected": pv["expected"]}).json()["id"]

        d = _wait_terminal(client, headers, run_id, timeout=15)
        tw = d["state"]["summary"]["asset_twfe"]
        st_b = d["results"]["Stata"]["payload"]["estimates"][panel.X][0]
        py_b = d["results"]["Python"]["payload"]["estimates"][panel.X][0]
        assert st_b != py_b
        assert tw["match"] is True and tw["reportable"] is True
        assert tw["primary_engine"] == "Stata"
        assert tw["core"]["b"] == st_b
        assert tw["merged_estimates"][panel.X][0] == st_b
        assert tw["has_numeric_diff"] is True
        assert abs(tw["max_abs_diff"] - 1e-9) < 1e-12

        dlg_r = client.get(f"/api/v1/research-v3/{run_id}", headers={"Authorization": f"Bearer {dlg_tok}"})
        assert dlg_r.status_code == 200
        dj = dlg_r.json()
        assert dj["aggregate"]["primary_engine"] == "Stata"
        assert dj["aggregate"]["estimates"][panel.X][0] == st_b
        assert dj["twfe_summary"]["primary_engine"] == "Stata"

    # 2. Out-of-tolerance (+2e-5) MUST quarantine
    p_o, r_o, sv_o = _make_baseline_pair()
    r_o["Python"]["payload"]["estimates"][panel.X][0] += 2e-5
    r_o["Python"]["receipt"] = digest(r_o["Python"]["payload"])
    q_o = twfe.evaluate_comparison(p_o, r_o, sv_o)
    assert q_o["quarantined"] is True and q_o["reportable"] is False and q_o["merged_estimates"] is None

    # 3. Within-tolerance p=0.05 threshold disagreement: keep both exact values, flag clearly, classify by unrounded Stata p!
    p_b, r_b, sv_b = _make_baseline_pair()
    r_b["Stata"]["payload"]["estimates"][panel.X][2] = 0.04999998
    r_b["Stata"]["table"], r_b["Stata"]["sample"] = _format_stata_table_and_keys(r_b["Stata"]["payload"], p_b["asset_twfe"]["entity_map"])
    r_b["Stata"]["receipt"] = digest(r_b["Stata"]["payload"])
    r_b["Python"]["payload"]["estimates"][panel.X][2] = 0.05000002
    r_b["Python"]["receipt"] = digest(r_b["Python"]["payload"])
    res_b = twfe.evaluate_comparison(p_b, r_b, sv_b)
    assert res_b["match"] is True and res_b["reportable"] is True
    assert res_b["significance"] == "双侧显著"
    assert res_b["significance_by_engine"] == {"stata": "双侧显著", "python": "未达 5%"}
    assert res_b["significance_disagreement"] is True
    assert "p=0.05" in res_b["significance_note"]
    proj_b = twfe.project_twfe_summary({"asset_twfe": res_b})
    assert proj_b["significance_disagreement"] is True
    assert proj_b["significance"] == "双侧显著"


def test_r1a_alias_conflicts_and_coexisting_unrelated_columns(tmp_path):
    """R1-A Alias fix: physical names and manifest aliases share one unified conflict validator."""
    from argoism.research_assets import ATTEMPT

    with _init_space(tmp_path, "r1a-alias-matrix") as (inst, app, client, headers, owner_id):
        method_rec, skill_rec = _install_upstream(client, headers)

        def _upload_aliased(tag, target_col, target_aliases, *, replace_col="TFP_LP", extra_cols=None, use_orig_name=False):
            lines = panel.synthetic().splitlines()
            hdr = lines[0].split(",")
            new_hdr = [target_col if (h == replace_col and not use_orig_name) else h for h in hdr]
            extra_cols = extra_cols or {}
            if extra_cols:
                new_hdr = new_hdr + list(extra_cols.keys())
            out_lines = [",".join(new_hdr)]
            for idx, ln in enumerate(lines[1:]):
                if extra_cols:
                    extras = ",".join(str((idx + j) % 7) for j in range(len(extra_cols)))
                    out_lines.append(f"{ln},{extras}")
                else:
                    out_lines.append(ln)
            raw = ("\n".join(out_lines) + "\n").encode("utf-8")
            phys_name = replace_col if use_orig_name else target_col
            meta = {k: {"unit": v} for k, v in STANDARD_UNITS.items() if k != replace_col}
            meta[phys_name] = {"unit": "index", "aliases": target_aliases}
            for ec, eu in extra_cols.items():
                meta[ec] = {"unit": eu}
            ds = _upload_csv_dataset(client, headers, f"Alias-{tag}", f"{tag}.csv", raw, ["code", "year"], columns_meta=meta)
            sid, gid, _ = _create_compute_session(
                client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"], list(new_hdr), [],
                purpose=f"Alias {tag}", capability="compute",
            )
            asset = dict(session_id=sid, grant_id=gid, snapshot_id=ds["snapshot_id"])
            mp = dict(entity="code", time="year", outcome="TFP_LP", **{k: k for k in [panel.X, *panel.C]})
            if replace_col == "TFP_LP":
                mp["outcome"] = phys_name
            else:
                mp[replace_col] = phys_name
            return asset, mp

        # Valid baseline digest source for direct-approve conflict testing (proves rejection is from spec check, not bad expected)
        asset_ok, mp_ok = _upload_aliased("valid_tfp", "response_value", ["TFP_LP"])
        auto_ok = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset_ok}).json()
        assert auto_ok["mapping_valid"] is True and auto_ok["field_mapping"]["outcome"] == "response_value"
        pv_ok = _post(client, headers, "/api/v1/research-v3/preview", _build_asset_twfe_request(asset_ok, method_rec["id"], skill_rec["id"], mp_ok))
        assert pv_ok.status_code == 200 and pv_ok.json()["plan"]["resource_estimate"]["final_n"] == 253
        valid_expected = pv_ok.json()["expected"]

        # Negative matrix: auto MUST NOT pick conflicting column; manual template invalid; preview & direct approve 409 by口径校验!
        neg_specs = [
            ("hq_only", "response_value", ["hq"], "TFP_LP", False, "hq"),
            ("lage_alias", "response_value", ["lage"], "TFP_LP", False, "lage"),
            ("tfp_and_hq", "response_value", ["TFP_LP", "hq"], "TFP_LP", False, "hq"),
            ("hq_and_tfp_rev", "response_value", ["hq", "TFP_LP"], "TFP_LP", False, "hq"),
            ("tfp_and_HQ_ws", "response_value", ["  TFP_LP  ", "  HQ  "], "TFP_LP", False, "hq"),
            ("tfp_and_soe", "response_value", ["TFP_LP", "soe"], "TFP_LP", False, "soe"),
            ("soe_and_tfp_ws", "response_value", ["  SoE ", "tfp_lp"], "TFP_LP", False, "soe"),
            ("ctrl_size_hq", "c_size", ["size", "hq"], "size", False, "hq"),
            ("ctrl_size_soe", "c_size", ["soe"], "size", False, "soe"),
            ("std_name_hq_alias", "TFP_LP", ["hq"], "TFP_LP", True, "hq"),
        ]
        for tag, col_name, aliases, rep_col, use_orig, expect_kw in neg_specs:
            asset_n, mp_n = _upload_aliased(tag, col_name, aliases, replace_col=rep_col, use_orig_name=use_orig)
            auto_n = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset_n}).json()
            role_key = "outcome" if rep_col == "TFP_LP" else rep_col
            assert auto_n["mapping_valid"] is False, tag
            assert auto_n["mapping_suggested"].get(role_key) is None, f"{tag}: auto picked conflicting column"

            man_n = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset_n, "field_mapping": mp_n}).json()
            assert man_n["mapping_valid"] is False, tag
            assert expect_kw in (man_n["mapping_error"] or "").lower(), (tag, man_n["mapping_error"])

            req_n = _build_asset_twfe_request(asset_n, method_rec["id"], skill_rec["id"], mp_n, goal=tag)
            pv_n = _post(client, headers, "/api/v1/research-v3/preview", req_n)
            assert pv_n.status_code == 409 and expect_kw in pv_n.text.lower(), (tag, pv_n.status_code, pv_n.text)

            ap_n = _post(client, headers, "/api/v1/research-v3", {"action": "approve", "request": req_n, "expected": valid_expected})
            assert ap_n.status_code == 409 and expect_kw in ap_n.text.lower(), (tag, ap_n.status_code, ap_n.text)
            assert "运行依赖变化" not in ap_n.text, tag

        # Positive coexistence: ordinary alias + non-standalone substring ('cashq', 'episode') + UNMAPPED hq & soe columns!
        asset_co, mp_co = _upload_aliased(
            "coexist_ok", "response_value", ["prod_index", "cashq"],
            extra_cols={"hq": "unused", "soe": "unused", "episode_flag": "unused"},
        )
        man_co = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset_co, "field_mapping": mp_co}).json()
        assert man_co["mapping_valid"] is True, man_co
        pv_co = _post(client, headers, "/api/v1/research-v3/preview", _build_asset_twfe_request(asset_co, method_rec["id"], skill_rec["id"], mp_co))
        assert pv_co.status_code == 200 and pv_co.json()["plan"]["resource_estimate"]["final_n"] == 253

        # Zero runs and zero attempts created throughout all conflict/preview tests
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == 0
        with app.state.ledger.connection() as sql:
            cnt = sql.execute("SELECT COUNT(*) FROM mixed_records WHERE kind=?", (ATTEMPT,)).fetchone()[0]
            assert cnt == 0
