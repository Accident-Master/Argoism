"""R4-R1 regression tests for A (reuse constraint preservation), B (exact read-only targets), and C (final estimation sample keys)."""
import csv
import io
import itertools
import json
import math
import statistics
import zipfile

from tests.test_r4_runtime_mcp_and_backup import (
    FIX,
    _create_compute_session,
    _init_space,
    _install_upstream,
    _post,
    _upload_csv_dataset,
    _wait_r4,
)


def _enum_sen(raw_bytes, flt=None):
    rows = list(csv.DictReader(raw_bytes.decode("utf-8-sig").splitlines()))
    if flt == "period >= 2020":
        rows = [r for r in rows if int(r["period"]) >= 2020]
    elif flt == "invest >= 2":
        rows = [r for r in rows if float(r["invest"]) >= 2]
    keys = {(r["firm"], r["period"]) for r in rows}
    pts = [(float(r["invest"]), float(r["output_idx"])) for r in rows]
    slopes = [(y2 - y1) / (x2 - x1) for (x1, y1), (x2, y2) in itertools.combinations(pts, 2) if x2 != x1]
    return len(rows), len(slopes), statistics.median(slopes), keys


def _publish_v2(c, h, ds, v2_bytes, key="up-v2"):
    up = c.post(
        "/api/v1/uploads/stage?access_tier=A0&synthetic=true",
        files={"file": ("sen-v2.csv", v2_bytes, "text/csv")},
        headers={**h, "Idempotency-Key": key},
    )
    assert up.status_code == 200, up.text
    cand = _post(c, h, "/api/v1/changes", {
        "kind": "file", "dataset_id": ds["dataset_id"],
        "base_snapshot_id": ds["snapshot_id"],
        "patch_or_file_token": up.json()["file_token"],
        "reason": "R4-R1 V2 update",
    }).json()
    prev_c = _post(c, h, f"/api/v1/changes/{cand['candidate_id']}/preview", {}).json()
    pub = _post(c, h, f"/api/v1/changes/{cand['candidate_id']}/confirm", {
        "expected_base": ds["snapshot_id"],
        "expected_hash": prev_c["bound_hash"],
        "reason": "Publish R4-R1 V2",
    })
    assert pub.status_code == 200, pub.text
    return pub.json()["snapshot_id"]


def test_r4_r1_group_a_and_b_reuse_constraints_and_exact_readonly(tmp_path):
    """Covers R4-R1 A (no silently dropped filter/p-hack/missing-outcome/version conflict) & B (exact read-only routing)."""
    v1_bytes = (FIX / "sen-v1.csv").read_bytes()
    v1_rows = list(csv.DictReader(v1_bytes.decode("utf-8-sig").splitlines()))
    v2_neg_bytes = (
        "firm,period,invest,output_idx\n"
        + "".join(f"{r['firm']},{r['period']},{r['invest']},{100 - 1.125 * float(r['invest'])}\n" for r in v1_rows)
    ).encode("utf-8")
    n_full, p_full, s_full, _ = _enum_sen(v2_neg_bytes, None)
    n_flt, p_flt, s_flt, _ = _enum_sen(v2_neg_bytes, "period >= 2020")
    assert (n_full, p_full, s_full) == (21, 197, -1.125)
    assert (n_flt, p_flt, s_flt) == (14, 78, -1.125)

    with _init_space(tmp_path, "r4-r1-ab") as (_inst, _app, c, h, own):
        _install_upstream(c, h)
        ds = _upload_csv_dataset(
            c, h, "投资产出面板", "sen-v1.csv", v1_bytes, ["firm", "period"],
            columns_meta={"invest": {"unit": "index"}, "output_idx": {"unit": "index"}},
        )
        _create_compute_session(c, h, own, ds["dataset_id"], ds["snapshot_id"], ["firm", "period", "invest", "output_idx"], [])
        pid = _post(c, h, "/api/v1/r4/projects", {"title": "R4-R1 AB", "question": "续做与只读"}).json()["id"]

        # R1 on V1 (full sample)
        req1 = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。", "aux_mode": "builtin"}
        pv1 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req1).json()
        r1_id = _post(c, h, f"/api/v1/r4/projects/{pid}/approve", {"request": req1, "expected": pv1["expected"]}).json()["round_id"]
        r1_done = _wait_r4(c, h, r1_id, timeout=90)["round"]
        assert r1_done["summary"]["sen_slope"] == 2.375

        v2_snap = _publish_v2(c, h, ds, v2_neg_bytes, key="up-v2-neg")
        _create_compute_session(c, h, own, ds["dataset_id"], v2_snap, ["firm", "period", "invest", "output_idx"], [])

        # --- B (when only R1 exists): missing R99 & compare R1/R2 MUST NOT fall back or return preview! ---
        def _count_rounds():
            return len(c.get(f"/api/v1/r4/projects/{pid}", headers=h).json()["rounds"])

        r_before = _count_rounds()
        b_miss = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "仅查看 R99 原报告。"}).json()
        assert b_miss["status"] == "clarify" and b_miss.get("target_round_id") is None and not b_miss.get("expected")
        b_one_cmp = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "仅比较 R1 和 R2 已有结果。"}).json()
        assert b_one_cmp["status"] == "clarify" and b_one_cmp.get("left_round_id") is None and not b_one_cmp.get("expected")
        b_miss_v = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "仅查看 V99 原报告。"}).json()
        assert b_miss_v["status"] == "clarify" and b_miss_v.get("target_round_id") is None and not b_miss_v.get("expected")
        b_ok_v1 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "仅查看 V1 原报告。"}).json()
        assert b_ok_v1["status"] == "view_only" and b_ok_v1["target_round_id"] == r1_id and not b_ok_v1.get("expected")
        assert _count_rounds() == r_before

        # --- A negatives (all zero-round, zero-expected!) ---
        a_sel = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次口径，改用 V2，只保留显著的结果。"}).json()
        assert a_sel["status"] == "block" and not a_sel.get("expected")
        a_roa = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次口径，改用 V2，因变量改为 ROA。"}).json()
        assert a_roa["status"] in ("clarify", "block") and not a_roa.get("expected")
        a_ver_c = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次口径，改用 V2。", "structured": {"dataset_version": 1}}).json()
        assert a_ver_c["status"] in ("clarify", "block") and not a_ver_c.get("expected")
        assert _count_rounds() == r_before

        # --- A positives: reuse-filter == explicit-source == structured-filter ---
        pv_rf = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次口径，改用 V2，只看 period >= 2020。"}).json()
        pv_es = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "基于 R1，改用 V2，只看 period >= 2020。"}).json()
        pv_sf = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次口径，改用 V2。", "structured": {"sample_filter": "period >= 2020"}}).json()
        for pv in (pv_rf, pv_es, pv_sf):
            assert pv["status"] == "preview", pv
            assert pv["plan"]["r3_summary_card"]["snapshot_version"] == 2
            assert pv["plan"]["r3_summary_card"]["sample_filter"] == "period >= 2020"
            assert pv["plan"]["requirement_trace"]

        # Execute R2 (filtered negative V2 -> 14 rows / 78 pairs / -1.125, limited_comparable vs R1 21/197!)
        req2 = {"goal": "沿用上次口径，改用 V2，只看 period >= 2020。", "aux_mode": "builtin"}
        r2_id = _post(c, h, f"/api/v1/r4/projects/{pid}/approve", {"request": req2, "expected": pv_rf["expected"]}).json()["round_id"]
        r2_done = _wait_r4(c, h, r2_id, timeout=90)["round"]
        assert r2_done["summary"]["sample"] == {"valid_obs": 14, "pairs": 78}
        assert math.isclose(r2_done["summary"]["sen_slope"], -1.125, abs_tol=1e-9)
        c2 = r2_done["comparison"]
        assert c2["status"] == "limited_comparable" and c2["sample_changed"] is True
        assert c2["estimation_sample_diff"]["intersection_n"] == 14 and c2["estimation_sample_diff"]["only_left_n"] == 7

        # B with R1 & R2: missing R99 must NOT compare R1/R2!
        b_miss_cmp = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "仅比较 R1 和 R99 已有结果。"}).json()
        assert b_miss_cmp["status"] == "clarify" and b_miss_cmp.get("left_round_id") is None and not b_miss_cmp.get("expected")

        # Execute R3 (full negative V2 -> 21 rows / 197 pairs / -1.125, directly_comparable vs R1!)
        req3 = {"goal": "沿用上次口径，改用 V2，解释结果为什么变化。", "aux_mode": "builtin", "parent_round_id": r1_id}
        pv3 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req3).json()
        assert pv3["plan"]["r3_summary_card"]["sample_filter"] == ""
        r3_id = _post(c, h, f"/api/v1/r4/projects/{pid}/approve", {"request": req3, "expected": pv3["expected"]}).json()["round_id"]
        r3_done = _wait_r4(c, h, r3_id, timeout=90)["round"]
        assert r3_done["summary"]["sample"] == {"valid_obs": 21, "pairs": 197}
        assert math.isclose(r3_done["summary"]["sen_slope"], -1.125, abs_tol=1e-9)
        assert r3_done["comparison"]["status"] == "directly_comparable" and r3_done["comparison"]["delta"] == -3.5

        # B with R1, R2, R3: explicit R1/R2 returns EXACTLY R1/R2 (and reversed order flips delta sign!)
        rounds_before = _count_rounds()
        cmp_12 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "仅比较 R1 和 R2 已有结果。"}).json()
        assert cmp_12["status"] == "compare_only" and cmp_12["left_round_id"] == r1_id and cmp_12["right_round_id"] == r2_id
        assert cmp_12["comparison"]["delta"] == -3.5
        cmp_21 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "仅比较 R2 和 R1 已有结果。"}).json()
        assert cmp_21["status"] == "compare_only" and cmp_21["left_round_id"] == r2_id and cmp_21["right_round_id"] == r1_id
        assert cmp_21["comparison"]["delta"] == 3.5

        # B ambiguous V2 (R2 and R3 both ran on V2!) -> MUST clarify, never pick latest silently!
        amb_v2 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "仅查看 V2 原报告。"}).json()
        assert amb_v2["status"] == "clarify" and amb_v2.get("target_round_id") is None and len(amb_v2["options"]) == 2
        assert _count_rounds() == rounds_before


def test_r4_r1_group_c_final_estimation_sample_keys_swap_counterexample(tmp_path):
    """Covers R4-R1 C: raw 21 keys unchanged, V2 swaps rows 0&1, filter invest>=2 -> 20/20/19 overlap MUST be limited_comparable."""
    v1_bytes = (FIX / "sen-v1.csv").read_bytes()
    v2_rows = list(csv.DictReader((FIX / "sen-v2-expected.csv").read_bytes().decode("utf-8-sig").splitlines()))
    for k in ("invest", "output_idx"):
        v2_rows[0][k], v2_rows[1][k] = v2_rows[1][k], v2_rows[0][k]
    v2_swap_bytes = ("firm,period,invest,output_idx\n" + "".join(",".join(r.values()) + "\n" for r in v2_rows)).encode("utf-8")

    n1, p1, s1, k1 = _enum_sen(v1_bytes, "invest >= 2")
    n2, p2, s2, k2 = _enum_sen(v2_swap_bytes, "invest >= 2")
    assert (n1, p1, s1) == (20, 177, 2.375)
    assert (n2, p2, s2) == (20, 177, 3.375)
    assert len(k1 & k2) == 19 and k1 != k2

    with _init_space(tmp_path, "r4-r1-c") as (_inst, _app, c, h, own):
        _install_upstream(c, h)
        ds = _upload_csv_dataset(
            c, h, "投资产出面板", "sen-v1.csv", v1_bytes, ["firm", "period"],
            columns_meta={"invest": {"unit": "index"}, "output_idx": {"unit": "index"}},
        )
        _create_compute_session(c, h, own, ds["dataset_id"], ds["snapshot_id"], ["firm", "period", "invest", "output_idx"], [])
        pid = _post(c, h, "/api/v1/r4/projects", {"title": "R4-R1 C", "question": "最终估计样本核验"}).json()["id"]

        req1 = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率，只看 invest >= 2。", "aux_mode": "builtin"}
        pv1 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req1).json()
        r1_id = _post(c, h, f"/api/v1/r4/projects/{pid}/approve", {"request": req1, "expected": pv1["expected"]}).json()["round_id"]
        _wait_r4(c, h, r1_id, timeout=90)

        v2_snap = _publish_v2(c, h, ds, v2_swap_bytes, key="up-v2-swap")
        _create_compute_session(c, h, own, ds["dataset_id"], v2_snap, ["firm", "period", "invest", "output_idx"], [])

        req2 = {"goal": "沿用上次口径，改用 V2，解释结果为什么变化。", "aux_mode": "builtin"}
        pv2 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req2).json()
        r2_id = _post(c, h, f"/api/v1/r4/projects/{pid}/approve", {"request": req2, "expected": pv2["expected"]}).json()["round_id"]
        r2_done = _wait_r4(c, h, r2_id, timeout=90)["round"]
        cc = r2_done["comparison"]

        assert cc["status"] == "limited_comparable"
        assert cc["sample_changed"] is True
        assert cc["sample_evidence_verified"] is True
        assert "可直接比较" not in cc["explanation"]
        assert "样本键完全一致" not in cc["explanation"]
        assert "共 21 行" not in cc["explanation"]
        esd = cc["estimation_sample_diff"]
        assert esd["available"] is True and esd["same_sample_keys"] is False
        assert (esd["left_n"], esd["right_n"], esd["intersection_n"], esd["only_left_n"], esd["only_right_n"]) == (20, 20, 19, 1, 1)
        assert "firm" not in json.dumps(esd, ensure_ascii=False).replace('"firm"', "")  # zero raw firm keys!

        # Manual compare endpoint AND exported ZIP report MUST match exact same verdict!
        manual = c.get(f"/api/v1/r4/rounds/{r2_id}/compare/{r1_id}", headers=h).json()
        assert manual["status"] == "limited_comparable"
        assert manual["table_diff"]["same_raw_keys"] is True and "same_sample_keys" not in manual["table_diff"]
        assert manual["estimation_sample_diff"]["same_sample_keys"] is False
        assert manual["estimation_sample_diff"]["intersection_n"] == 19

        zb = c.get(f"/api/v1/r4/rounds/{r2_id}/bundle", headers=h)
        assert zb.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zb.content), "r") as zf:
            zcmp = json.loads(zf.read("comparison.json").decode("utf-8"))
            zmd = zf.read("report.md").decode("utf-8")
            assert zcmp["status"] == "limited_comparable"
            assert zcmp["estimation_sample_diff"]["intersection_n"] == 19
            assert "交集 19 行" in zmd and "样本键完全一致" not in zmd


def test_r4_r1_twfe_loo_toggle_and_real_receipt(tmp_path):
    """Verify real TWFE dual-engine final sample key extraction (253/36) and reuse LOO toggle override/conflict."""
    from argoism import research_panel as panel
    from tests.test_r4_runtime_mcp_and_backup import STANDARD_UNITS

    with _init_space(tmp_path, "r4-r1-twfe") as (_inst, _app, c, h, own):
        _install_upstream(c, h)
        ds_tw = _upload_csv_dataset(
            c, h, "A面板", "a.csv", panel.synthetic().encode("utf-8"), ["code", "year"],
            columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        )
        _create_compute_session(c, h, own, ds_tw["dataset_id"], ds_tw["snapshot_id"], list(panel.FIELDS), [])
        pid = _post(c, h, "/api/v1/r4/projects", {"title": "R4-R1 TWFE", "question": "留一开关与样本键"}).json()["id"]

        req_tw = {
            "goal": "分析已授权面板中数字化转型对 TFP_LP 的关系，使用双向固定效应并做逐企业留一敏感性检查。",
            "aux_mode": "builtin",
        }
        pv1 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req_tw).json()
        assert pv1["status"] == "preview" and pv1["plan"]["r3_summary_card"]["sensitivity_enabled"] is True
        r1_id = _post(c, h, f"/api/v1/r4/projects/{pid}/approve", {"request": req_tw, "expected": pv1["expected"]}).json()["round_id"]
        done1 = _wait_r4(c, h, r1_id, timeout=180)["round"]
        assert done1["phase"] == "complete"
        assert done1["summary"]["sample"]["N"] == 253 and done1["summary"]["sample"]["G"] == 36
        assert done1["summary"]["loo"]["succeeded"] == 36

        # Real dual-engine TWFE final sample key receipt extraction via manual compare!
        scmp = c.get(f"/api/v1/r4/rounds/{r1_id}/compare/{r1_id}", headers=h).json()
        esd = scmp["estimation_sample_diff"]
        assert scmp["status"] == "directly_comparable" and scmp["delta"] == 0.0
        assert esd["available"] is True and esd["same_sample_keys"] is True
        assert esd["left_source"] == "r2_verified_twfe_dual_engine_keys"
        assert (esd["left_n"], esd["right_n"], esd["intersection_n"]) == (253, 253, 253)

        # Publish V2 via Data PR (respects R2 anti-rerun guard on V1 TWFE snapshot!) and grant V2 compute
        tw_rows = panel.synthetic().splitlines()
        tw_v2_bytes = ("\n".join(tw_rows[:1]) + "\n" + "\n".join(tw_rows[1:]) + "\n").encode("utf-8")
        # Change one trailing newline/value so Data PR produces a distinct V2 snapshot
        tw_recs = list(csv.DictReader(panel.synthetic().splitlines()))
        tw_recs[0]["TFP_LP"] = str(round(float(tw_recs[0]["TFP_LP"]) + 0.01, 6))
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(panel.FIELDS), lineterminator="\n")
        w.writeheader()
        w.writerows(tw_recs)
        tw_v2_bytes = buf.getvalue().encode("utf-8")
        v2_tw_snap = _publish_v2(c, h, ds_tw, tw_v2_bytes, key="up-tw-v2")
        _create_compute_session(c, h, own, ds_tw["dataset_id"], v2_tw_snap, list(panel.FIELDS), [])

        # Reuse TWFE on V2 with explicit "不做留一" MUST override inherited loo=True -> False!
        pv_off = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次口径，改用 V2，不做留一。", "aux_mode": "builtin"}).json()
        assert pv_off["status"] == "preview", pv_off
        assert pv_off["plan"]["r3_summary_card"]["snapshot_version"] == 2
        assert pv_off["plan"]["r3_summary_card"]["sensitivity_enabled"] is False
        assert any("留一" in x and "未启用" in x for x in pv_off["plan"]["changed"])

        # Reuse TWFE text "不做留一" vs structured sensitivity=leave_one_out MUST clarify conflict!
        pv_conf = c.post(
            f"/api/v1/r4/projects/{pid}/preview", headers=h,
            json={"goal": "沿用上次口径，改用 V2，不做留一。", "structured": {"sensitivity": "leave_one_out"}, "aux_mode": "builtin"},
        ).json()
        assert pv_conf["status"] == "clarify" and not pv_conf.get("expected")
