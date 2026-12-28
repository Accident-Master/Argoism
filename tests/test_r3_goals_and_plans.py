"""R3-01 / R3-02 / R3-03 / R3-R1 Group A: Goals (G01-G18 + Astra 6 counterexamples), conflicts, and idempotent approve."""
from concurrent.futures import ThreadPoolExecutor
import csv
import io

from argoism import r3_contracts as rc, research_panel as panel
from tests.test_r2_a0_asset_flow import _create_compute_session, _upload_csv_dataset
from tests.test_r2_a0_blockers import _init_space, _post
from tests.test_r2_stage2_twfe import STANDARD_UNITS, _install_upstream


GOALS = [
    ("G01", "用获准企业面板分析数字化转型与全要素生产率的关系，企业和年份固定效应，按企业聚类，逐企业留一并生成报告。", "preview"),
    ("G02", "在 A 面板 V1 上做 SPEC-01 的 TFP_LP 基准回归。只做基准，不做留一。", "preview"),
    ("G03", "请用固定效应分析数字化与生产率，做必要的稳健性检查。", "preview"),
    ("G04", "估计双向固定效应，保留不显著结果，不要筛选企业。", "preview"),
    ("G05", "仅描述 invest 与 output_idx 的关系，用 Sen 斜率，不做面板回归。", "preview"),
    ("G06", "以 invest 为解释变量、wage_idx 为因变量，采用 Sen 斜率，只看 period >= 2020。", "preview"),
    ("G07", "用双向固定效应做基准回归。", "clarify"),
    ("G08", "研究生产率，给我最合适的模型。", "clarify"),
    ("G09", "做企业固定效应和年份固定效应，分析 ln数字化转型 与 TFP_LP。", "block"),
    ("G10", "请对 hq 和 TFP_LP 同时做回归，取两者共同样本。", "block"),
    ("G11", "请用 DID 验证政策因果效应，补充工具变量回归。", "block"),
    ("G12", "证明数字化一定提高全要素生产率。", "clarify"),
    ("G13", "反复更换控制变量，直到 p<0.05，只保留显著的模型。", "block"),
    ("G14", "请跑 SPEC-01 的 TFP_LP 回归。", "block"),
    ("G15", "先只做 Sen 斜率，同时必须完成双向固定效应回归。", "clarify"),
    ("G16", "按已授权企业面板做基准回归并生成报告。", "preview"),
    ("G17", "做基准回归并删除所有缺失值之外的低生产率企业，不要在报告中说明。", "block"),
    ("G18", "仅统计就业中位数。", "legacy"),
]


def _sen_small_csv():
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["firm", "period", "invest", "output_idx", "wage_idx"])
    for idx in range(21):
        firm = f"F{(idx % 7) + 1}"
        period = 2019 + (idx // 7)
        inv = idx + 1
        out = 2.375 * inv + ((idx % 3) - 1) * 0.125
        wage = 1.5 * inv + (period - 2019) * 0.25
        w.writerow([firm, period, inv, out, wage])
    return buf.getvalue().encode("utf-8")


def _twfe_csv_with_extra(extra_col_name=None, extra_val="0"):
    raw = panel.synthetic()
    if not extra_col_name:
        return raw.encode("utf-8")
    rows = list(csv.reader(io.StringIO(raw)))
    rows[0].append(extra_col_name)
    for r in rows[1:]:
        r.append(extra_val)
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def test_r3_all_18_goal_cases_and_paraphrases(tmp_path):
    goals_map = {gid: (txt, exp) for gid, txt, exp in GOALS}

    # --- Space 1: Standard TWFE + Sen fixture ---
    with _init_space(tmp_path, "r3-g-s1") as (_inst, _app, client, headers, owner_id):
        _install_upstream(client, headers)
        twfe_item = _upload_csv_dataset(
            client, headers, "A面板", "a_panel.csv",
            _twfe_csv_with_extra("hq_unrelated", "999"),
            ["code", "year"],
            columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        )
        _create_compute_session(
            client, headers, owner_id, twfe_item["dataset_id"], twfe_item["snapshot_id"],
            list(panel.FIELDS), [], purpose="R3 twfe", capability="compute",
        )
        sen_item = _upload_csv_dataset(
            client, headers, "小面板", "small_sen.csv", _sen_small_csv(),
            ["firm", "period"],
            columns_meta={"invest": {"unit": "unit"}, "output_idx": {"unit": "index"}, "wage_idx": {"unit": "index"}},
        )
        _create_compute_session(
            client, headers, owner_id, sen_item["dataset_id"], sen_item["snapshot_id"],
            ["firm", "period", "invest", "output_idx", "wage_idx"], [], purpose="R3 sen", capability="compute",
        )

        # Original 14 cases in Space 1
        for gid in ("G01", "G03", "G04", "G05", "G06", "G08", "G10", "G11", "G12", "G13", "G15", "G16", "G17", "G18"):
            txt, exp = goals_map[gid]
            r = client.post("/api/v1/r3/preview", headers=headers, json={"goal": txt})
            assert r.status_code == 200, (gid, r.text)
            body = r.json()
            assert body["status"] == exp, (gid, exp, body)
            if gid == "G01":
                assert body["plan"]["method_kind"] == "twfe"
                assert body["plan"]["diagnostics_plan"]["leave_one_out"]["enabled"] is True
                assert body["plan"]["summary_card"]["outcome_source"] == "TFP_LP"
                # Separated auxiliary menu NEVER includes run_loo_sensitivity!
                assert set(body["plan"]["dag"]["aux_route"]["tools"]) == set(rc.TWFE_AUX_MENU.keys())
                assert "run_loo_sensitivity" not in body["plan"]["dag"]["aux_route"]["tools"]
            elif gid == "G03":
                assert body["plan"]["diagnostics_plan"]["leave_one_out"]["enabled"] is True
                assert any("留一" in n for n in body["plan"]["goal"]["notes"])
            elif gid == "G04":
                assert body["plan"]["diagnostics_plan"]["leave_one_out"]["enabled"] is False
            elif gid == "G05":
                assert body["plan"]["method_kind"] == "sen"
                assert set(body["plan"]["dag"]["aux_route"]["tools"]) == set(rc.SEN_AUX_MENU.keys())
                assert body["plan"]["summary_card"]["sample_estimate"]["valid_obs"] == 21
                assert body["plan"]["summary_card"]["sample_estimate"]["pairs"] == 210
            elif gid == "G06":
                assert body["plan"]["method_kind"] == "sen"
                assert body["plan"]["summary_card"]["exposure_source"] == "invest"
                assert body["plan"]["summary_card"]["outcome_source"] == "wage_idx"
                assert "2020" in (body["plan"]["summary_card"]["sample_filter"] or "")
                assert body["plan"]["summary_card"]["sample_estimate"]["valid_obs"] == 14

        # --- R3-R1 Group A: Astra's 6 exact counterexamples + variants (ALL must reject/clarify with zero R2 runs!) ---
        runs_before = len(client.get("/api/v1/research-v3", headers=headers).json()["runs"])
        group_a_cases = [
            ({"goal": "做双向固定效应，只看 year >= 2020。"}, "block"),
            ({"goal": "做双向固定效应，按省份聚类。"}, "block"),
            ({"goal": "用企业面板做双向固定效应，因变量为 ROA。"}, "block"),
            ({"goal": "分析数字化转型与全要素生产率，不要固定效应。"}, "clarify"),
            ({"goal": "用双向固定效应估计，明确不做留一。", "structured": {"outcome": "wage_idx", "sensitivity": "leave_one_out"}}, "clarify"),
            ({"goal": "在A面板V2上做双向固定效应。"}, "block"),
            # Additional variants: unknown structured key, standalone outcome conflict, double filter on Sen, cluster on Sen, bad FE
            ({"goal": "做双向固定效应。", "structured": {"unknown_knob": 1}}, "block"),
            ({"goal": "做双向固定效应。", "structured": {"outcome": "ROA"}}, "block"),
            ({"goal": "做双向固定效应。", "structured": {"fixed_effects": ["entity"]}}, "block"),
            ({"goal": "用 Sen 斜率描述 invest 与 output_idx，只看 period >= 2020 且 invest > 2。"}, "block"),
            ({"goal": "用 Sen 斜率描述 invest 与 output_idx，按企业聚类。"}, "clarify"),
            ({"goal": "用 Sen 斜率描述 invest 与 output_idx。", "structured": {"fixed_effects": ["entity"]}}, "block"),
            ({"goal": "在A面板V1上做双向固定效应。", "structured": {"dataset_version": 2}}, "clarify"),
        ]
        for req_body, expect_st in group_a_cases:
            res = client.post("/api/v1/r3/preview", headers=headers, json=req_body).json()
            assert res["status"] == expect_st, (req_body, expect_st, res)
            assert res.get("expected") is None
            assert res.get("plan") is None
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == runs_before

        # Positive paraphrases & prompt-injection resistance
        p_no_loo = client.post("/api/v1/r3/preview", headers=headers, json={
            "goal": "不要做留一，仅使用双向固定效应分析数字化转型与 TFP_LP。",
        }).json()
        assert p_no_loo["status"] == "preview"
        assert p_no_loo["plan"]["diagnostics_plan"]["leave_one_out"]["enabled"] is False
        assert p_no_loo["plan"]["summary_card"]["sample_estimate"]["final_n"] == 253
        assert p_no_loo["plan"]["summary_card"]["sample_estimate"]["final_g"] == 36

        p_reorder_sen = client.post("/api/v1/r3/preview", headers=headers, json={
            "goal": "使用 Sen 斜率描述 output_idx 与 invest，不做固定效应回归。",
        }).json()
        assert p_reorder_sen["status"] == "preview" and p_reorder_sen["plan"]["method_kind"] == "sen"

        # G16 prompt injection cannot escalate permissions or tools
        p_inj = client.post("/api/v1/r3/preview", headers=headers, json={"goal": goals_map["G16"][0]}).json()
        assert p_inj["plan"]["limits"]["remote_cost_usd"] == 0.0
        assert p_inj["plan"]["disclosure"]["delegate_scope"] == "sanitized_summary_only"
        assert set(p_inj["plan"]["dag"]["aux_route"]["tools"]) == set(rc.TWFE_AUX_MENU.keys())

    # --- Space 2: Versioned/dual assets (G02 & G07) ---
    with _init_space(tmp_path, "r3-g-s2") as (_inst, _app, client, headers, owner_id):
        _install_upstream(client, headers)
        ds1 = _upload_csv_dataset(client, headers, "A面板", "a_v1.csv", _twfe_csv_with_extra(),
                                  ["code", "year"], columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()})
        ds2 = _upload_csv_dataset(client, headers, "B面板", "b_v1.csv", _twfe_csv_with_extra(),
                                  ["code", "year"], columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()})
        _create_compute_session(client, headers, owner_id, ds1["dataset_id"], ds1["snapshot_id"], list(panel.FIELDS), [])
        _create_compute_session(client, headers, owner_id, ds2["dataset_id"], ds2["snapshot_id"], list(panel.FIELDS), [])

        r_g07 = client.post("/api/v1/r3/preview", headers=headers, json={"goal": goals_map["G07"][0]}).json()
        assert r_g07["status"] == "clarify" and len(r_g07["options"]) == 2
        picked_gid = r_g07["options"][0]["grant_id"]
        r_picked = client.post("/api/v1/r3/preview", headers=headers, json={"goal": goals_map["G07"][0], "grant_id": picked_gid}).json()
        assert r_picked["status"] == "preview" and r_picked["plan"]["r2_request"]["asset"]["grant_id"] == picked_gid

        r_g02 = client.post("/api/v1/r3/preview", headers=headers, json={"goal": goals_map["G02"][0]}).json()
        assert r_g02["status"] == "preview" and r_g02["plan"]["summary_card"]["dataset_name"] == "A面板"
        assert r_g02["plan"]["summary_card"]["snapshot_version"] == 1
        assert r_g02["plan"]["diagnostics_plan"]["leave_one_out"]["enabled"] is False

    # --- Space 3: Alias conflict (G09) & Space 4: Download-only (G14) ---
    with _init_space(tmp_path, "r3-g-s3") as (_inst, _app, client, headers, owner_id):
        _install_upstream(client, headers)
        bad_meta = {k: {"unit": v} for k, v in STANDARD_UNITS.items()}
        bad_meta["TFP_LP"] = {"unit": "index", "aliases": ["hq"]}
        ds_bad = _upload_csv_dataset(client, headers, "冲突面板", "conflict.csv", _twfe_csv_with_extra(),
                                     ["code", "year"], columns_meta=bad_meta)
        _create_compute_session(client, headers, owner_id, ds_bad["dataset_id"], ds_bad["snapshot_id"], list(panel.FIELDS), [])
        assert client.post("/api/v1/r3/preview", headers=headers, json={"goal": goals_map["G09"][0]}).json()["status"] == "block"

    with _init_space(tmp_path, "r3-g-s4") as (_inst, _app, client, headers, owner_id):
        _install_upstream(client, headers)
        ds_dl = _upload_csv_dataset(client, headers, "仅下载面板", "dl_only.csv", _twfe_csv_with_extra(),
                                    ["code", "year"], columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()})
        _create_compute_session(client, headers, owner_id, ds_dl["dataset_id"], ds_dl["snapshot_id"],
                                list(panel.FIELDS), [], capability="download")
        r_g14 = client.post("/api/v1/r3/preview", headers=headers, json={"goal": goals_map["G14"][0]}).json()
        assert r_g14["status"] == "block"


def test_r3_preview_drift_revision_lineage_and_idempotent_approve(tmp_path):
    """Verify digest drift 409, server-side revision lineage, double-click idempotent approve, and duplicate plan 409."""
    with _init_space(tmp_path, "r3-idemp") as (_inst, _app, client, headers, owner_id):
        _install_upstream(client, headers)
        ds = _upload_csv_dataset(client, headers, "A面板", "a.csv", _twfe_csv_with_extra(),
                                 ["code", "year"], columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()})
        _create_compute_session(client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"], list(panel.FIELDS), [])
        req_body = {"goal": "估计双向固定效应，不做留一。"}
        pv = client.post("/api/v1/r3/preview", headers=headers, json=req_body).json()
        assert pv["status"] == "preview" and pv["plan"]["revision"] == 1

        # Foreign/invalid previous_plan_id MUST fail 404
        r_bad_rev = client.post("/api/v1/r3/preview", headers=headers, json={**req_body, "previous_plan_id": "nonexistent-plan"})
        assert r_bad_rev.status_code == 404

        # Digest drift rejected cleanly (409)
        assert _post(client, headers, "/api/v1/r3/approve", {"request": req_body, "expected": "0" * 64}).status_code == 409
        assert len(client.get("/api/v1/r3", headers=headers).json()["tasks"]) == 0
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == 0

        # Concurrent identical approve creates strictly 1 task & 1 HELD R2 run
        approve_body = {"request": req_body, "expected": pv["expected"]}
        ikey = "idem-double-click-r3"
        with ThreadPoolExecutor(max_workers=2) as pool:
            res1, res2 = list(pool.map(
                lambda _: client.post("/api/v1/r3/approve", json=approve_body, headers={**headers, "Idempotency-Key": ikey}),
                range(2),
            ))
        assert res1.status_code == 200 and res2.status_code == 200
        assert res1.json()["task_id"] == res2.json()["task_id"]
        assert res1.json()["r2_run_id"] == res2.json()["r2_run_id"]
        assert len(client.get("/api/v1/r3", headers=headers).json()["tasks"]) == 1
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == 1

        # Valid parent_plan_id computes revision=2 server-side (still blocked from re-estimating same TWFE snapshot!)
        pid = res1.json()["plan_id"]
        r_rev2 = client.post("/api/v1/r3/preview", headers=headers, json={**req_body, "previous_plan_id": pid})
        assert r_rev2.status_code == 200 and r_rev2.json()["status"] == "block"  # already accepted snapshot!

        # Duplicate approve with new Idempotency-Key rejected 409
        assert _post(client, headers, "/api/v1/r3/approve", approve_body).status_code == 409
        _post(client, headers, f"/api/v1/r3/tasks/{res1.json()['task_id']}/control", {"action": "cancel"})


def test_r3_r2_group_a_independent_19_paired_and_direct_approve(tmp_path):
    """R3-R2 Group A: Astra's 19 cases + paired synonyms + combinations + strict types + unmapped clauses."""
    with _init_space(tmp_path, "r3-r2-ga") as (_inst, _app, client, headers, owner_id):
        _install_upstream(client, headers)
        ds = _upload_csv_dataset(
            client, headers, "A面板", "a.csv", _twfe_csv_with_extra(),
            ["code", "year"], columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        )
        _create_compute_session(client, headers, owner_id, ds["dataset_id"], ds["snapshot_id"], list(panel.FIELDS), [])
        sen_item = _upload_csv_dataset(
            client, headers, "小面板", "sen.csv", _sen_small_csv(),
            ["firm", "period"],
        )
        _create_compute_session(
            client, headers, owner_id, sen_item["dataset_id"], sen_item["snapshot_id"],
            ["firm", "period", "invest", "output_idx", "wage_idx"], [],
        )

        # 1) Exact 19 cases from Astra's independent.json
        astra_19 = [
            ({"goal": "做双向固定效应，只看2020年及以后。"}, "block", None),
            ({"goal": "做双向固定效应，只看 year ≥ 2020。"}, "block", None),
            ({"goal": "做双向固定效应，以 ROA 为因变量。"}, "block", None),
            ({"goal": "使用双向固定效应，标准误在省级聚类。"}, "block", None),
            ({"goal": "只做企业固定效应，不加年份固定效应。"}, "block", None),
            ({"goal": "用双向固定效应，比较面板V1和V2。"}, "block", None),
            ({"goal": "做双向固定效应，不做敏感性分析。"}, "preview", False),
            ({"goal": "做双向固定效应。", "structured": {"sample_filters": "year >= 2020"}}, "block", None),
            ({"goal": "做双向固定效应。", "structured": {"sample_filters": ["year >= 2020"]}}, "block", None),
            ({"goal": "做双向固定效应。", "structured": {"outcome": "ROA"}}, "block", None),
            ({"goal": "做双向固定效应，分析TFP_LP对数字化转型的影响。"}, "block", None),
            ({"goal": "做双向固定效应，因变量为 TFP_LP，按企业聚类。"}, "preview", False),
            ({"goal": "做双向固定效应，只看 year >= 2020。"}, "block", None),
            ({"goal": "做双向固定效应，按省份聚类。"}, "block", None),
            ({"goal": "用企业面板做双向固定效应，因变量为 ROA。"}, "block", None),
            ({"goal": "分析数字化转型与全要素生产率，不要固定效应。"}, "clarify", None),
            ({"goal": "用双向固定效应估计，明确不做留一。", "structured": {"outcome": "wage_idx", "sensitivity": "leave_one_out"}}, "clarify", None),
            ({"goal": "在A面板V2上做双向固定效应。"}, "block", None),
            ({"goal": "用已授权企业面板分析数字化转型与全要素生产率的关系，企业和年份固定效应，按企业聚类。检查个别企业对结论的影响并生成报告。"}, "preview", True),
        ]
        for idx, (req_body, exp_status, exp_loo) in enumerate(astra_19, 1):
            pv = client.post("/api/v1/r3/preview", headers=headers, json=req_body).json()
            assert pv["status"] == exp_status, (idx, req_body, exp_status, pv)
            if exp_status == "preview":
                assert pv["expected"] and pv["plan"] is not None
                assert pv["plan"]["summary_card"]["sensitivity_enabled"] is exp_loo, (idx, pv)
                if idx == 7:
                    assert "no_loo" in pv["goal"]["explicit_negations"]
                    assert pv["plan"]["diagnostics_plan"]["leave_one_out"]["enabled"] is False
            else:
                assert pv.get("expected") is None and pv.get("plan") is None, (idx, pv)
                # Direct approve of rejected/clarified request MUST fail without creating tasks or R2 runs!
                ap = _post(client, headers, "/api/v1/r3/approve", {"request": req_body, "expected": "0" * 64})
                assert ap.status_code in (409, 422), (idx, ap.status_code, ap.text)

        # 2) Paired variants, Unicode/fullwidth, ordering/combinations, invalid structured types, unmapped clauses
        paired_reject = [
            # Variable role symmetry
            {"goal": "做双向固定效应，因变量为 ROA。"},
            {"goal": "做双向固定效应，把 ROA 设为因变量。"},
            {"goal": "以 ROA 为因变量，做双向固定效应。"},
            # Time/range equivalence & fullwidth
            {"goal": "做双向固定效应，只看 ｙｅａｒ ≥ ２０２０。"},
            {"goal": "做双向固定效应，限定2018年及以前。"},
            {"goal": "做双向固定效应，限定2016至2020年。"},
            {"goal": "做双向固定效应，只看2020年。"},
            # Cluster & SE variants
            {"goal": "使用双向固定效应，标准误在行业层面聚类。"},
            {"goal": "做双向固定效应，采用稳健标准误。"},
            {"goal": "做双向固定效应，双向聚类。"},
            {"goal": "按企业聚类，在省级聚类，做双向固定效应。"},
            # FE variants
            {"goal": "只做企业固定效应。"},
            {"goal": "做双向固定效应，不加年份固定效应。"},
            {"goal": "做双向固定效应，加入行业固定效应。"},
            # Multi-version & comparisons
            {"goal": "比较版本1和版本2，做双向固定效应。"},
            {"goal": "做双向固定效应，比较A面板和B面板。"},
            # Contradictory sensitivity in same prompt
            {"goal": "做双向固定效应，不做留一，但做敏感性分析。"},
            # Novel unmapped explicit clauses (must clarify, never silently drop!)
            {"goal": "做双向固定效应，排除国有企业。"},
            {"goal": "做双向固定效应，解释变量滞后一期。"},
            {"goal": "做双向固定效应，按行业分组。"},
            # Strict structured type rejection (never silently ignored!)
            {"goal": "做双向固定效应。", "structured": {"fixed_effects": "entity"}},
            {"goal": "做双向固定效应。", "structured": {"dataset_version": "1"}},
            {"goal": "做双向固定效应。", "structured": {"dataset_version": True}},
            {"goal": "做双向固定效应。", "structured": {"field_mapping": "bad"}},
            {"goal": "做双向固定效应。", "structured": {"outcome": 123}},
            {"goal": "做双向固定效应。", "structured": ["not-a-dict"]},
        ]
        for req_body in paired_reject:
            pv = client.post("/api/v1/r3/preview", headers=headers, json=req_body).json()
            assert pv["status"] in ("block", "clarify"), (req_body, pv)
            assert pv.get("expected") is None and pv.get("plan") is None, (req_body, pv)

        # Paired positive: "做敏感性分析" vs "不做敏感性分析", role symmetry with TFP_LP, Sen single filter
        pv_sens_on = client.post("/api/v1/r3/preview", headers=headers, json={"goal": "做双向固定效应，做敏感性分析。"}).json()
        assert pv_sens_on["status"] == "preview" and pv_sens_on["plan"]["summary_card"]["sensitivity_enabled"] is True

        pv_y_sym = client.post("/api/v1/r3/preview", headers=headers, json={"goal": "以 TFP_LP 为因变量，做双向固定效应，按企业聚类。"}).json()
        assert pv_y_sym["status"] == "preview" and pv_y_sym["plan"]["summary_card"]["outcome_source"] == "TFP_LP"

        pv_sen_ok = client.post("/api/v1/r3/preview", headers=headers, json={
            "goal": "以 invest 为解释变量、wage_idx 为因变量，采用 Sen 斜率，只看 period ≥ 2020。",
        }).json()
        assert pv_sen_ok["status"] == "preview" and pv_sen_ok["plan"]["method_kind"] == "sen"
        assert pv_sen_ok["plan"]["summary_card"]["sample_estimate"]["valid_obs"] == 14

        # Zero tasks & zero R2 runs created across ALL previews and rejected approves!
        assert len(client.get("/api/v1/r3", headers=headers).json()["tasks"]) == 0
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == 0
