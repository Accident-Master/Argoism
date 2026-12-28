"""R4-R2 regression tests: empty structured defaults, filter normalization, TWFE/filtered-parent inheritance, and unified CN/EN ref parsing."""
from argoism import r4_goals, research_panel as panel
from tests.test_r4_runtime_mcp_and_backup import (
    FIX,
    STANDARD_UNITS,
    _create_compute_session,
    _init_space,
    _install_upstream,
    _post,
    _upload_csv_dataset,
    _wait_r4,
)


def test_r4_r2_pure_ref_and_structured_normalization():
    # Unified ordered refs: R, V, 中文 版本N / 版本 N, UUID — preserves input order, ignores plain years/numbers!
    assert r4_goals._extract_ordered_refs("仅比较版本 2 与 V1，参考 2020 年数据") == [("version", 2), ("version", 1)]
    assert r4_goals._extract_ordered_refs("仅查看版本99原报告") == [("version", 99)]
    assert r4_goals._extract_ordered_refs("仅比较 R2 和版本 1") == [("round", 2), ("version", 1)]
    assert r4_goals._extract_ordered_refs("仅查看 period >= 2020") == []

    # Empty defaults normalize cleanly to unspecified (NEVER clear), while synonym/duplicate filters dedup!
    n1, flts1, keys1, emp1 = r4_goals._normalize_structured_defaults({
        "sample_filter": "  ", "sample_filters": [], "asset_hint": None, "cluster": "", "fixed_effects": [], "field_mapping": {},
    })
    assert n1 == {} and flts1 == [] and keys1 == set()
    assert set(emp1) == {"sample_filter", "sample_filters", "asset_hint", "cluster", "fixed_effects", "field_mapping"}

    # Equivalent single + plural filter deduplicate to ONE canonical expression
    n2, flts2, keys2, _ = r4_goals._normalize_structured_defaults({
        "sample_filter": "period>=2020", "sample_filters": ["period >= 2020.0"],
    })
    assert flts2 == ["period >= 2020"] and len(keys2) == 1 and n2 == {"sample_filter": "period >= 2020"}

    # Two distinct columns NEVER collapse to one!
    n3, flts3, keys3, _ = r4_goals._normalize_structured_defaults({
        "sample_filter": "period >= 2020", "sample_filters": ["invest >= 2"],
    })
    assert len(flts3) == 2 and len(keys3) == 2 and "sample_filters" in n3

    # Malformed filter expression preserved (never dropped as empty)
    _, flts4, keys4, _ = r4_goals._normalize_structured_defaults({"sample_filter": "period >= 2020 and invest > 1"})
    assert flts4 == ["period >= 2020 and invest > 1"] and len(keys4) == 1


def test_r4_r2_preview_matrix_sen_filtered_parent_twfe_and_cn_versions(tmp_path):
    """Covers empty defaults on filtered parent, TWFE filter+[], multi-col filter, bad types, and CN/EN/mixed version refs."""
    with _init_space(tmp_path, "r4-r2-mat") as (_inst, _app, c, h, own):
        _install_upstream(c, h)
        ds_sen = _upload_csv_dataset(
            c, h, "投资产出面板", "sen-v1.csv", (FIX / "sen-v1.csv").read_bytes(), ["firm", "period"],
            columns_meta={"invest": {"unit": "index"}, "output_idx": {"unit": "index"}},
        )
        _create_compute_session(c, h, own, ds_sen["dataset_id"], ds_sen["snapshot_id"], ["firm", "period", "invest", "output_idx"], [])
        ds_tw = _upload_csv_dataset(
            c, h, "A面板", "a.csv", panel.synthetic().encode("utf-8"), ["code", "year"],
            columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        )
        _create_compute_session(c, h, own, ds_tw["dataset_id"], ds_tw["snapshot_id"], list(panel.FIELDS), [])

        pid = _post(c, h, "/api/v1/r4/projects", {"title": "R4-R2 矩阵", "question": "解析与空值契约"}).json()["id"]

        # Create ONE real filtered Sen R1 (invest >= 2) to test filtered-parent inheritance against empty defaults!
        req1 = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率，只看 invest >= 2。", "aux_mode": "builtin"}
        pv1 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json=req1).json()
        assert pv1["status"] == "preview"
        r1_id = _post(c, h, f"/api/v1/r4/projects/{pid}/approve", {"request": req1, "expected": pv1["expected"]}).json()["round_id"]
        _wait_r4(c, h, r1_id, timeout=90)

        # 1) Empty structured defaults MUST NOT wipe filtered parent OR text filter!
        for st in ({}, {"sample_filters": []}, {"sample_filter": ""}, {"sample_filter": "   "}, {"sample_filter": None}, {"asset_hint": ""}):
            # Inherits parent's invest >= 2 when text has no filter
            p_inh = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次口径。", "structured": st}).json()
            assert p_inh["status"] == "preview" and p_inh["plan"]["r3_summary_card"]["sample_filter"] == "invest >= 2", (st, p_inh)
            # Preserves explicit text period >= 2020 (normalized synonym too!)
            p_txt = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次口径，只看 period>=2020。", "structured": st}).json()
            assert p_txt["status"] == "preview" and p_txt["plan"]["r3_summary_card"]["sample_filter"] == "period >= 2020", (st, p_txt)

        # 2) Synonym text + structured agrees, distinct single+plural blocks, bad elements/types block!
        p_syn = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={
            "goal": "沿用上次口径，只看 period >= 2020。", "structured": {"sample_filter": "period>=2020", "sample_filters": ["period >= 2020.0"]},
        }).json()
        assert p_syn["status"] == "preview" and p_syn["plan"]["r3_summary_card"]["sample_filter"] == "period >= 2020"

        p_multi = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={
            "goal": "沿用上次口径。", "structured": {"sample_filter": "period >= 2020", "sample_filters": ["invest >= 2"]},
        }).json()
        assert p_multi["status"] == "block" and not p_multi.get("expected")

        for bad_st in ({"sample_filters": [""]}, {"sample_filters": [123]}, {"sample_filter": 123}, {"sample_filter": "period >= 2020 and invest > 1"}):
            p_bad = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "沿用上次口径。", "structured": bad_st}).json()
            assert p_bad["status"] == "block" and not p_bad.get("expected"), (bad_st, p_bad)

        # 3) TWFE unsupported row filter MUST STILL block even when sample_filters=[] is passed!
        p_tw_flt = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={
            "goal": "分析已授权面板中数字化转型对 TFP_LP 的关系，双向固定效应，只看 year >= 2020。",
            "structured": {"sample_filters": [], "sample_filter": None},
        }).json()
        assert p_tw_flt["status"] == "block" and not p_tw_flt.get("expected"), p_tw_flt

        # 4) Unified CN/EN version refs on view_only & compare_only (zero round growth!)
        for bad_goal in ("仅查看版本99原报告。", "仅查看版本 99 原报告。", "仅查看 V99 原报告。", "仅比较版本 1 和版本 99。"):
            pv_b = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": bad_goal}).json()
            assert pv_b["status"] == "clarify" and not pv_b.get("target_round_id") and not pv_b.get("left_round_id") and not pv_b.get("expected"), (bad_goal, pv_b)

        p_cn_v1 = c.post(f"/api/v1/r4/projects/{pid}/preview", headers=h, json={"goal": "仅查看版本 1 原报告。"}).json()
        assert p_cn_v1["status"] == "view_only" and p_cn_v1["target_round_id"] == r1_id and not p_cn_v1.get("expected")

        assert len(c.get(f"/api/v1/r4/projects/{pid}", headers=h).json()["rounds"]) == 1
