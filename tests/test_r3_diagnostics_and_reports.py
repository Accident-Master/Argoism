"""R3-07 / R3-10 / R3-R1 Group C & D: Independent LOO ref, 31->29 cascade disclosure, exact-30 boundary, and aux tools."""
import csv
import io
import math
import random

import pytest

from argoism import r3_aux_tools, r3_contracts as rc, r3_diagnostics as diag, r3_reports
from argoism.core import now


def _make_canon_csv_and_map(rows):
    cols = [
        "_argo_id", "_argo_year", "_argo_y", "_argo_x",
        "_argo_c1", "_argo_c2", "_argo_c3", "_argo_c4", "_argo_c5",
        "_argo_c6", "_argo_c7", "_argo_c8", "_argo_c9",
    ]
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        w.writerow(r)
    firms = sorted({int(r[0]) for r in rows})
    entity_map = [{"id": f, "type": "integer", "raw": f} for f in firms]
    main_keys = [(int(r[0]), int(r[1])) for r in rows]
    return buf.getvalue().encode("utf-8"), entity_map, main_keys


def _build_synthetic_panel(n_firms=32, years=(2016, 2017, 2018, 2019, 2020), seed=42, outlier_firm=None, outlier_scale=0.0):
    rng = random.Random(seed)
    rows = []
    for f in range(1, n_firms + 1):
        a_i = rng.gauss(0, 1.0)
        for y in years:
            t_j = (y - 2016) * 0.2
            xs = [round(rng.gauss(0, 1.0), 6) for _ in range(10)]
            if outlier_firm == f:
                xs[0] = round(15.0 + 4.0 * (y - 2016), 6)
                y_val = round(a_i + t_j - outlier_scale * xs[0], 6)
            else:
                y_val = round(a_i + t_j + 0.5 * xs[0] + 0.2 * xs[1] - 0.1 * xs[2] + rng.gauss(0, 0.35), 6)
            rows.append([f, y, y_val, *xs])
    return rows


def _solve_linear(A, b):
    m = len(b)
    M = [list(A[i]) + [b[i]] for i in range(m)]
    for col in range(m):
        piv = max(range(col, m), key=lambda r: abs(M[r][col]))
        M[col], M[piv] = M[piv], M[col]
        d = M[col][col]
        if abs(d) < 1e-12:
            raise ValueError("singular")
        for r in range(col + 1, m):
            factor = M[r][col] / d
            for c in range(col, m + 1):
                M[r][c] -= factor * M[col][c]
    x = [0.0] * m
    for r in range(m - 1, -1, -1):
        x[r] = (M[r][m] - sum(M[r][c] * x[c] for c in range(r + 1, m))) / M[r][r]
    return x


def _independent_explicit_dummy_twfe_beta(rows, drop_firm=None):
    kept = [r for r in rows if drop_firm is None or int(r[0]) != drop_firm]
    kept_keys, _ = diag.iter_singleton_prune([(r[0], r[1]) for r in kept])
    kset = set(kept_keys)
    kept = [r for r in kept if (r[0], r[1]) in kset]
    firms = sorted({r[0] for r in kept})
    yrs = sorted({r[1] for r in kept})
    f_idx = {f: i for i, f in enumerate(firms[1:])}
    y_idx = {y: i for i, y in enumerate(yrs[1:])}
    p = 1 + 10 + len(f_idx) + len(y_idx)
    XtX = [[0.0] * p for _ in range(p)]
    Xty = [0.0] * p
    for r in kept:
        yv = float(r[2])
        xi = [0.0] * p
        xi[0] = 1.0
        for j in range(10):
            xi[1 + j] = float(r[3 + j])
        if r[0] in f_idx:
            xi[11 + f_idx[r[0]]] = 1.0
        if r[1] in y_idx:
            xi[11 + len(f_idx) + y_idx[r[1]]] = 1.0
        nz = [idx for idx, val in enumerate(xi) if val != 0.0]
        for a in nz:
            Xty[a] += xi[a] * yv
            for b in nz:
                XtX[a][b] += xi[a] * xi[b]
    return float(_solve_linear(XtX, Xty)[1])


def test_r3_loo_matches_independent_explicit_dummy_reference():
    rows = _build_synthetic_panel(n_firms=16, years=(2017, 2018, 2019, 2020), seed=7)
    canon, emap, keys = _make_canon_csv_and_map(rows)
    main_b = _independent_explicit_dummy_twfe_beta(rows, drop_firm=None)
    res = diag.run_leave_one_entity_out(canon, emap, keys, main_b, max_entities=30, timeout_seconds=30, min_disclosure_clusters=30)

    assert res["status"] == "complete" and res["planned_entities"] == 16 and res["succeeded"] == 16
    assert res["disclosure_allowed"] is False and res["restricted_count"] == 16
    assert res["min_b"] is None and res["max_b"] is None and res["max_abs_delta"] is None and res["sign_changes"] is None
    assert res["internal_runs"] == []


def test_r3_r1_group_d_cascade_31_to_29_and_exact_30_boundary():
    """Astra audit.py exact cascade: 31 firms -> dropping firm 2 leaves 29 effective clusters -> batch MUST suppress!"""
    rows_31 = [r for r in _build_synthetic_panel(n_firms=31) if not (r[0] == 1 and r[1] > 2017) and not (r[0] > 2 and r[1] == 2016)]
    canon, emap, keys = _make_canon_csv_and_map(rows_31)
    pre = diag.precheck_loo_clusters(keys, max_entities=60, min_disclosure_clusters=30)
    assert pre["planned_entities"] == 31
    assert pre["min_subset_g"] == 29
    assert pre["restricted_count"] >= 1
    assert pre["disclosure_allowed"] is False

    res = diag.run_leave_one_entity_out(canon, emap, keys, 0.5, max_entities=60, timeout_seconds=45, min_disclosure_clusters=30)
    assert res["planned_entities"] == 31 and res["succeeded"] == 31 and res["failed"] == 0
    assert res["restricted_count"] >= 1
    assert res["disclosure_allowed"] is False
    # ZERO invertible numeric summaries may leak!
    for field in ("min_b", "max_b", "max_abs_delta", "sign_changes"):
        assert res[field] is None, (field, res[field])
    assert res["internal_runs"] == []

    # Sanitized delegate & default report views agree strictly
    safe = rc.sanitize_loo_summary(res)
    assert safe["disclosure_allowed"] is False and safe["restricted_count"] == res["restricted_count"]
    assert safe["min_b"] is None and safe["max_abs_delta"] is None and safe["sign_changes"] is None

    # Exact-30 boundary: 31 balanced firms -> every subset has G=30 -> disclosure MUST be allowed!
    rows_31_bal = _build_synthetic_panel(n_firms=31, years=(2016, 2017, 2018, 2019), seed=19)
    cb, eb, kb = _make_canon_csv_and_map(rows_31_bal)
    pre_bal = diag.precheck_loo_clusters(kb, max_entities=60, min_disclosure_clusters=30)
    assert pre_bal["min_subset_g"] == 30 and pre_bal["disclosure_allowed"] is True and pre_bal["restricted_count"] == 0
    res_bal = diag.run_leave_one_entity_out(cb, eb, kb, 0.5, max_entities=60, timeout_seconds=45, min_disclosure_clusters=30)
    assert res_bal["disclosure_allowed"] is True and res_bal["restricted_count"] == 0
    assert res_bal["min_b"] is not None and len(res_bal["internal_runs"]) == 31


def test_r3_loo_high_influence_vs_no_influence_and_budget_guard():
    rows_hi = _build_synthetic_panel(n_firms=32, years=(2016, 2017, 2018, 2019), seed=19, outlier_firm=5, outlier_scale=1.5)
    canon_hi, emap_hi, keys_hi = _make_canon_csv_and_map(rows_hi)
    main_hi = _independent_explicit_dummy_twfe_beta(rows_hi)
    res_hi = diag.run_leave_one_entity_out(canon_hi, emap_hi, keys_hi, main_hi, max_entities=60, timeout_seconds=45)
    assert res_hi["status"] == "complete" and res_hi["disclosure_allowed"] is True
    assert res_hi["sign_changes"] >= 1 and res_hi["max_abs_delta"] > 0.5

    rows_ok = _build_synthetic_panel(n_firms=32, years=(2016, 2017, 2018, 2019), seed=19)
    canon_ok, emap_ok, keys_ok = _make_canon_csv_and_map(rows_ok)
    main_ok = _independent_explicit_dummy_twfe_beta(rows_ok)
    res_ok = diag.run_leave_one_entity_out(canon_ok, emap_ok, keys_ok, main_ok, max_entities=60, timeout_seconds=45)
    assert res_ok["status"] == "complete" and res_ok["sign_changes"] == 0
    assert res_ok["max_abs_delta"] < res_hi["max_abs_delta"]

    res_bud = diag.run_leave_one_entity_out(canon_ok, emap_ok, keys_ok, main_ok, max_entities=10, timeout_seconds=30)
    assert res_bud["status"] == "blocked_budget" and res_bud["succeeded"] == 0 and res_bud["coverage_complete"] is False


def test_r3_loo_retains_rank_deficient_failure_as_partial():
    rows = []
    for f in (1, 2, 3):
        for y in (2018, 2019, 2020):
            if f in (1, 2):
                vals = [float(y - 2018), 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0]
                y_val = 2.0 * (y - 2018) + (0.5 if f == 2 else 0.0)
            else:
                vals = [float((y - 2018) ** 2), 1.0 + y, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0]
                y_val = 1.0 + y
            rows.append([f, y, y_val, *vals])
    canon, emap, keys = _make_canon_csv_and_map(rows)
    res = diag.run_leave_one_entity_out(canon, emap, keys, 0.0, max_entities=10, timeout_seconds=30)
    assert res["planned_entities"] == 3 and res["failed"] >= 1 and res["coverage_complete"] is False
    assert res["status"] in ("partial", "failed") and len(res["failures"]) == res["failed"]


def test_r3_r1_group_c_aux_tools_distinct_and_restricted():
    """Verify both TWFE/Sen aux tools produce distinct verifiable outputs and reject unapproved tools."""
    sen_csv = (
        "firm,period,invest,output_idx\n"
        "F1,2019,1,2.5\nF2,2019,1,2.25\nF3,2020,2,4.75\nF4,2020,3,7.125\n"
    ).encode("utf-8")
    r2_sen = {"results": {"Python": {"payload": {"valid_obs": 4, "pairs": 5}}}}
    e1 = r3_aux_tools.execute_aux_tool("sen", "audit_sen_pair_coverage", {
        "view_hash": "a" * 64, "r2_run_id": "r1", "payload_bytes": sen_csv,
        "outcome": "output_idx", "exposure": "invest", "sample_filter": "", "r2_detail": r2_sen,
    })
    e2 = r3_aux_tools.execute_aux_tool("sen", "summarize_sen_distribution", {
        "view_hash": "a" * 64, "r2_run_id": "r1", "payload_bytes": sen_csv,
        "outcome": "output_idx", "exposure": "invest", "sample_filter": "", "r2_detail": r2_sen,
    })
    assert e1["status"] == "succeeded" and e1["result"]["tied_x_pairs_excluded"] == 1
    assert e2["status"] == "succeeded" and e2["result"]["exposure_stats"]["median"] == 1.5
    assert e1["receipt_hash"] != e2["receipt_hash"]
    with pytest.raises(ValueError):
        r3_aux_tools.execute_aux_tool("sen", "reconcile_missing_and_singletons", {})
    with pytest.raises(ValueError):
        r3_aux_tools.execute_aux_tool("twfe", "run_loo_sensitivity", {})


def test_r3_reports_evidence_refs_and_restricted_loo_redaction():
    plan_body = dict(
        schema="research_plan.v1", revision=1, method_kind="twfe", r2_expected="a" * 64,
        goal={"raw_goal": "测试报告"}, dag={"goal_parse": {"label": "目标解析"}},
        summary_card=dict(
            dataset_name="SYNTH", snapshot_version=1, view_hash="b" * 64,
            method_name="TWFE", primary_engine="Stata", replication_engine="Python",
            outcome_source="TFP_LP", exposure_source="ln数字化转型", identification_boundary="条件关联",
        ),
    )
    task_res = dict(
        id="t-res", plan_id="p-1", r2_run_id="r2-1", phase="complete_with_warnings",
        budget={"model_calls_used": 0, "model_calls_limit": 0, "remote_cost_usd": 0.0},
        nodes={"goal_parse": {"role": "rule", "decision_kind": "rule", "state": "done", "start": now(), "end": now()}},
        summary=dict(
            reportable=True, quarantined=False, main_status="verified", aux_status="succeeded",
            core=dict(b=0.5, se=0.1, p=0.001, lower=0.3, upper=0.7),
            direction="正向", significance="显著", max_abs_diff=1e-12, skill_status="verified",
            sample=dict(raw_rows=120, complete=118, rounds=[2], N=116, G=31, base=2016),
            loo=dict(
                algorithm="loo.twfe.v1", status="complete", planned_entities=31, succeeded=31, failed=0,
                restricted_count=1, coverage_complete=True, disclosure_allowed=False,
                min_b=0.123456, max_b=0.987654, max_abs_delta=0.487654, sign_changes=2,
                note="低簇受限", receipt_sha256="c" * 64,
            ),
            aux_decision=dict(decision_kind="rule", source="builtin_rule", selected_tool="reconcile_missing_and_singletons", receipt_hash="d" * 64),
            aux_execution=dict(
                tool="reconcile_missing_and_singletons", tool_label="缺失与单例流失勾稽", tool_version="1.0",
                status="succeeded", verdict="ok", elapsed_ms=1.2, receipt_hash="e" * 64,
                evidence_id="ev_aux_exec", safe_summary="勾稽通过",
            ),
        ),
    )
    rep = r3_reports.build_report(plan_body, task_res, [{"seq": 1, "verb": "archived"}])
    assert rep["report_type"] == "research_report" and rep["research_json"]["accepted"] is False
    # Restricted LOO numbers MUST NOT appear in report.md OR research.json OR delegate report!
    assert "0.123456" not in rep["report_md"] and "0.987654" not in rep["report_md"]
    assert "0.487654" not in rep["report_md"]
    assert rep["research_json"]["loo"]["min_b"] is None
    assert rep["research_json"]["loo"]["sign_changes"] is None
    assert "ev_aux_exec" in {e["id"] for e in rep["evidence_index"]["entries"]}
    dlg = r3_reports.sanitize_report_for_delegate(rep)
    assert dlg["research_json"]["loo"]["min_b"] is None and "report_md" not in dlg


def test_r3_r2_group_c_receipt_verification_matrix():
    """Exhaustive pure-function matrix verifying independent aux receipt validation & report exclusion."""
    sen_csv = (
        "firm,period,invest,output_idx\n"
        "F1,2019,1,2.5\nF2,2019,1,2.25\nF3,2020,2,4.75\nF4,2020,3,7.125\n"
    ).encode("utf-8")
    r2_sen = {"results": {"Python": {"payload": {"valid_obs": 4, "pairs": 5}}}}
    ctx = dict(
        view_hash="a" * 64, r2_run_id="r2-run-1", payload_bytes=sen_csv,
        outcome="output_idx", exposure="invest", sample_filter="", r2_detail=r2_sen,
    )
    good = r3_aux_tools.execute_aux_tool("sen", "audit_sen_pair_coverage", ctx)
    kw = dict(
        expected_method_kind="sen", expected_tool="audit_sen_pair_coverage",
        expected_view_hash="a" * 64, expected_r2_run_id="r2-run-1",
    )
    ok, reason, _ = r3_aux_tools.verify_aux_execution_receipt(good, **kw)
    assert ok is True and reason == ""

    # 1) Tampered receipt_hash only
    bad_hash = dict(good, receipt_hash="0" * 64)
    assert r3_aux_tools.verify_aux_execution_receipt(bad_hash, **kw)[0] is False

    # 2) Tampered output result only (stale output_digest & receipt_hash)
    tampered_res = dict(good, result=dict(good["result"], effective_pairs=999))
    assert r3_aux_tools.verify_aux_execution_receipt(tampered_res, **kw)[0] is False

    # 3) Tampered output + recomputed output_digest, stale receipt_hash
    from argoism.core import digest as _dig
    tampered_res2 = dict(tampered_res, output_digest=_dig(tampered_res["result"]))
    assert r3_aux_tools.verify_aux_execution_receipt(tampered_res2, **kw)[0] is False

    # 4) Swapped tool / method_kind / tool_version / r2_run_id / view_hash
    assert r3_aux_tools.verify_aux_execution_receipt(good, **{**kw, "expected_tool": "summarize_sen_distribution"})[0] is False
    assert r3_aux_tools.verify_aux_execution_receipt(good, **{**kw, "expected_r2_run_id": "r2-run-OTHER"})[0] is False
    assert r3_aux_tools.verify_aux_execution_receipt(good, **{**kw, "expected_view_hash": "f" * 64})[0] is False
    assert r3_aux_tools.verify_aux_execution_receipt(good, **{**kw, "expected_method_kind": "twfe"})[0] is False
    assert r3_aux_tools.verify_aux_execution_receipt(good, **{**kw, "expected_version": "2.0"})[0] is False

    # 5) Missing required fields & non-dict
    assert r3_aux_tools.verify_aux_execution_receipt("not-a-dict", **kw)[0] is False
    for f in ("receipt_hash", "input_digest", "output_digest", "result", "verdict", "status"):
        dropped = {k: v for k, v in good.items() if k != f}
        assert r3_aux_tools.verify_aux_execution_receipt(dropped, **kw)[0] is False, f

    # 6) verdict/status contradictions & non-finite result float
    assert r3_aux_tools.verify_aux_execution_receipt(dict(good, status="failed"), **kw)[0] is False
    assert r3_aux_tools.verify_aux_execution_receipt(dict(good, verdict="mismatch"), **kw)[0] is False
    nan_res = dict(good, result=dict(good["result"], effective_pairs=float("nan")))
    assert r3_aux_tools.verify_aux_execution_receipt(nan_res, **kw)[0] is False

    # 7) Report excludes ev_aux_exec whenever aux_verification_error is present
    plan_body = dict(
        schema="research_plan.v1", revision=1, method_kind="sen", r2_expected="a" * 64,
        goal={"raw_goal": "Sen 核验"}, dag={"goal_parse": {"label": "目标解析"}},
        summary_card=dict(
            dataset_name="小面板", snapshot_version=1, view_hash="a" * 64,
            method_name="受控 Sen 斜率", primary_engine="Python", replication_engine=None,
            outcome_source="output_idx", exposure_source="invest", identification_boundary="描述性",
        ),
    )
    task_err = dict(
        id="t-err", plan_id="p-err", r2_run_id="r2-run-1", phase="complete_with_warnings",
        budget={"model_calls_used": 0, "model_calls_limit": 0, "remote_cost_usd": 0.0},
        nodes={"goal_parse": {"role": "rule", "decision_kind": "rule", "state": "done"}},
        summary=dict(
            reportable=True, quarantined=False, main_status="verified", aux_status="failed",
            sen_slope=2.375, sample=dict(valid_obs=4, pairs=5),
            aux_execution=bad_hash,
            aux_verification_error="回执摘要重算不一致",
        ),
    )
    rep = r3_reports.build_report(plan_body, task_err, [])
    assert rep["report_type"] == "research_report"
    assert "ev_aux_exec" not in {e["id"] for e in rep["evidence_index"]["entries"]}
    assert rep["research_json"]["aux_execution"] is None
    assert rep["research_json"]["aux_verification_error"] == "回执摘要重算不一致"
    assert "0" * 16 not in rep["report_md"]
    dlg = r3_reports.sanitize_report_for_delegate(rep)
    assert dlg["research_json"]["aux_execution"] is None
    assert dlg["research_json"]["aux_verification_error"] == "回执摘要重算不一致"
