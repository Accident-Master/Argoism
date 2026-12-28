"""R4 unit & domain tests: pure-Python PDF, inert text, DeepSeek offline contract, comparability, memory & reverse lookup."""
import base64
import csv
import io
import itertools
import json
import statistics
import urllib.error

import pytest

from argoism import r4_compare, r4_contracts as rc, r4_deepseek, r4_pdf, research_panel as panel
from argoism.core import digest
from tests.test_r2_a0_asset_flow import _create_compute_session, _upload_csv_dataset
from tests.test_r2_a0_blockers import _init_space, _post
from tests.test_r2_stage2_twfe import STANDARD_UNITS, _install_upstream
from pathlib import Path

FIX = Path(__file__).resolve().parent / "fixtures" / "r4"


def _independent_sen(csv_bytes):
    rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
    pts = [(float(r["invest"]), float(r["output_idx"])) for r in rows if r["invest"] and r["output_idx"]]
    slopes = [(v - y) / (u - x) for (x, y), (u, v) in itertools.combinations(pts, 2) if x != u]
    tied = len(pts) * (len(pts) - 1) // 2 - len(slopes)
    return len(pts), tied, len(slopes), statistics.median(slopes)


def test_r4_pdf_multipage_search_inert_and_scanned_limits():
    """R4-T09: Real multi-page PDF built from fictional-paper.txt, page 2 hit, inert flag, scanned/JS warnings."""
    paper_txt = (FIX / "fictional-paper.txt").read_text("utf-8")
    pdf_bytes = r4_pdf.build_pdf_from_delimited_text(paper_txt, title="Fictional Note F-01")
    assert pdf_bytes.startswith(b"%PDF-1.4")

    ext = r4_pdf.extract_document_pages(pdf_bytes, "application/pdf")
    assert ext["page_count"] == 2
    assert ext["limitations"] == []
    assert ext["has_inert_instructions"] is True
    hits = r4_pdf.search_pages(ext["pages"], "median pairwise slopes")
    assert hits and hits[0]["page"] == 2 and hits[0]["inert_source_only"] is True
    p1_hits = r4_pdf.search_pages(ext["pages"], "index units")
    assert p1_hits and p1_hits[0]["page"] == 1

    # Scanned image-only page + embedded JS marker must NEVER execute & must report honest limitations!
    fake_scanned = (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R /OpenAction << /S /JavaScript /JS (app.alert(1)) >> >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /Resources << /XObject << /Im1 4 0 R >> >> >>\nendobj\n"
        b"4 0 obj\n<< /Type /XObject /Subtype /Image >>\nendobj\n%%EOF\n"
    )
    sc = r4_pdf.extract_document_pages(fake_scanned, "application/pdf")
    assert sc["page_count"] == 1 and sc["pages"][0]["status"] == "scanned_no_text"
    assert "page_1_scanned_no_text" in sc["limitations"]
    assert "pdf_javascript_ignored" in sc["security_flags"]
    assert "pdf_open_action_ignored" in sc["security_flags"]


def test_r4_deepseek_offline_contract_matrix(monkeypatch):
    """R4-T13: DeepSeek adapter stays disabled by default even with env key, and handles all error contracts."""
    menu = dict(rc.REVIEW_MENU)
    brief = {"method_kind": "sen", "has_parent": True, "ref_count": 2}
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-fake-never-sent")
    monkeypatch.delenv("ARGOISM_R4_REMOTE_LLM", raising=False)

    # 1) Default disabled even when DEEPSEEK_API_KEY exists!
    called = []
    r_dis = r4_deepseek.select_constrained_action(brief, menu, transport=lambda *a: called.append(a))
    assert r_dis["ok"] is False and r_dis["status"] == "remote_disabled" and called == []
    assert r_dis["pricing_verified"] is False

    # 2) Opt-in with no key -> not_configured
    monkeypatch.setenv("ARGOISM_R4_REMOTE_LLM", "1")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    r_nokey = r4_deepseek.select_constrained_action(brief, menu, allow_remote=True, transport=lambda *a: called.append(a))
    assert r_nokey["ok"] is False and r_nokey["status"] == "not_configured" and called == []

    # 3) Timeout
    def _timeout(*_a):
        raise TimeoutError("boom")
    assert r4_deepseek.select_constrained_action(brief, menu, allow_remote=True, api_key="k", transport=_timeout)["status"] == "timeout"

    # 4) Usage missing
    r_nou = r4_deepseek.select_constrained_action(
        brief, menu, allow_remote=True, api_key="k",
        transport=lambda *a: (200, {"choices": [{"message": {"content": '{"tool":"verify_cross_round_consistency"}'}}]}),
    )
    assert r_nou["status"] == "usage_missing"

    # 5) Invalid action outside menu
    r_bad = r4_deepseek.select_constrained_action(
        brief, menu, allow_remote=True, api_key="k",
        transport=lambda *a: (200, {"model": "sim", "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                                    "choices": [{"message": {"content": '{"tool":"delete_everything"}'}}]}),
    )
    assert r_bad["status"] == "invalid_action"

    # 6) Budget exceeded
    r_bud = r4_deepseek.select_constrained_action(
        brief, menu, allow_remote=True, api_key="k", max_cost_usd=0.000001,
        rate_table={"prompt_per_1m": 100.0, "completion_per_1m": 100.0},
        transport=lambda *a: (200, {"model": "sim", "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
                                    "choices": [{"message": {"content": '{"tool":"verify_cross_round_consistency"}'}}]}),
    )
    assert r_bud["status"] == "budget_exceeded"

    # 7) Simulated success (offline only, secret never echoed!)
    r_ok = r4_deepseek.select_constrained_action(
        {**brief, "token": "SECRET_DROP"}, menu, allow_remote=True, api_key="SECRET_KEY",
        transport=lambda url, hdr, body, to: (
            assert_no_secret(body),
            (200, {"model": "sim-model", "usage": {"prompt_tokens": 20, "completion_tokens": 6},
                   "choices": [{"message": {"content": '{"tool":"verify_cross_round_consistency"}'}}]}),
        )[1],
    )
    assert r_ok["ok"] is True and r_ok["selected_tool"] == "verify_cross_round_consistency"
    assert r_ok["pricing_verified"] is False and r_ok["billed_usd"] is None and r_ok["receipt_hash"]


def assert_no_secret(body_bytes):
    assert b"SECRET_DROP" not in body_bytes and b"SECRET_KEY" not in body_bytes


def test_r4_comparability_xy_swap_units_sample_and_negative_array():
    """R4-T06, R4-T07, R4-T16: Strict comparability gates + altered/negative synthetic Sen enumeration."""
    base_l = dict(
        round_id="r1", method_kind="sen", method_version="1.0", exposure="invest", outcome="output_idx",
        exposure_unit="index", outcome_unit="index", fixed_effects="无固定效应", cluster="无",
        sample_filter="", key_filters=[], main_status="verified", reportable=True,
        estimate_value=2.375, estimate_key="sen_slope", sample={"valid_obs": 21, "pairs": 197},
    )
    base_r = dict(base_l, round_id="r2", estimate_value=3.375)

    # Identical raw keys + MISSING final estimation sample evidence -> honestly downgraded to limited_comparable!
    td_same = r4_compare.summarize_table_diff(
        (FIX / "sen-v1.csv").read_bytes(), (FIX / "sen-v2-expected.csv").read_bytes(),
        ["firm", "period"], ["invest", "output_idx"],
    )
    assert td_same["same_raw_keys"] is True and td_same["changed_value_counts"]["output_idx"] == 21
    assert td_same["scope"] == "raw_authorized_table" and "不代表最终估计样本" in td_same["label"]
    c_no_ev = r4_compare.compute_comparison(base_l, base_r, table_diff=td_same)
    assert c_no_ev["status"] == "limited_comparable" and c_no_ev["sample_evidence_verified"] is False

    # Identical VERIFIED final estimation sample keys (even if CSV row order is permuted!) -> directly_comparable!
    from argoism.core import digest as _dig
    keys_a = [["F1", 2019], ["F1", 2020], ["F2", 2019]]
    keys_b = [["F2", 2019], ["F1", 2019], ["F1", 2020]]
    esd_perm = r4_compare.summarize_estimation_sample_diff(
        dict(available=True, source="r2_verified_sen_valid_keys", key_fields=["firm", "period"], key_types=["string", "integer"], keys=keys_a, sample_sha256=_dig(keys_a)),
        dict(available=True, source="r2_verified_sen_valid_keys", key_fields=["firm", "period"], key_types=["string", "integer"], keys=keys_b, sample_sha256=_dig(keys_b)),
    )
    assert esd_perm["available"] is True and esd_perm["same_sample_keys"] is True and esd_perm["intersection_n"] == 3
    c_ok = r4_compare.compute_comparison(base_l, base_r, table_diff=td_same, estimation_sample_diff=esd_perm)
    assert c_ok["status"] == "directly_comparable" and c_ok["delta"] == 1.0 and c_ok["mechanism_explanation"] is None
    assert c_ok["sample_evidence_verified"] is True

    # TWFE with identical N=3/G=2 but DIFFERENT effective estimation keys -> MUST be limited_comparable, NOT directly_comparable!
    tw_l = dict(base_l, method_kind="twfe", exposure="ln数字化转型", outcome="TFP_LP", estimate_key="core.b", sample={"N": 3, "G": 2})
    tw_r = dict(tw_l, round_id="r2", estimate_value=0.25)
    tk_l = [[1, 2019], [1, 2020], [2, 2019]]
    tk_r = [[1, 2019], [1, 2020], [3, 2019]]
    esd_tw = r4_compare.summarize_estimation_sample_diff(
        dict(available=True, source="r2_verified_twfe_dual_engine_keys", key_fields=["code", "year"], key_types=["integer", "integer"], keys=tk_l, sample_sha256=_dig(tk_l)),
        dict(available=True, source="r2_verified_twfe_dual_engine_keys", key_fields=["code", "year"], key_types=["integer", "integer"], keys=tk_r, sample_sha256=_dig(tk_r)),
    )
    assert esd_tw["same_sample_keys"] is False and esd_tw["intersection_n"] == 2 and esd_tw["only_left_n"] == 1 and esd_tw["only_right_n"] == 1
    c_tw = r4_compare.compute_comparison(tw_l, tw_r, estimation_sample_diff=esd_tw)
    assert c_tw["status"] == "limited_comparable" and c_tw["sample_changed"] is True

    # Key type mismatch (int 1 vs str "1") MUST NOT falsely merge as identical!
    esd_kt = r4_compare.summarize_estimation_sample_diff(
        dict(available=True, source="s", key_fields=["firm", "period"], key_types=["integer", "integer"], keys=[[1, 2019]], sample_sha256=_dig([[1, 2019]])),
        dict(available=True, source="s", key_fields=["firm", "period"], key_types=["string", "integer"], keys=[["1", 2019]], sample_sha256=_dig([["1", 2019]])),
    )
    assert esd_kt["same_sample_keys"] is False and esd_kt["summary_code"] == "key_type_mismatch"

    # Raw key values must NEVER leak into estimation_sample_diff!
    assert "F1" not in str(esd_perm) and "2019" not in str(esd_tw)

    # R4-T06: Swapped X and Y -> not_comparable, delta=None!
    swapped = dict(base_r, exposure="output_idx", outcome="invest")
    c_swap = r4_compare.compute_comparison(base_l, swapped)
    assert c_swap["status"] == "not_comparable" and c_swap["delta"] is None

    # R4-T07: Unit mismatch -> not_comparable, delta=None!
    unit_chg = dict(base_r, outcome_unit="pct")
    c_unit = r4_compare.compute_comparison(base_l, unit_chg)
    assert c_unit["status"] == "not_comparable" and c_unit["delta"] is None

    # R4-T07: Sample filter / count changed -> limited_comparable, sample_changed=True!
    flt_chg = dict(base_r, sample_filter="period >= 2020", sample={"valid_obs": 14, "pairs": 90})
    c_flt = r4_compare.compute_comparison(base_l, flt_chg)
    assert c_flt["status"] == "limited_comparable" and c_flt["sample_changed"] is True

    # R4-T16: Negative relationship synthetic CSV verified by independent enumeration (no hardcoded constants!)
    neg_csv = "firm,period,invest,output_idx\nF1,2019,1,10\nF2,2019,2,8.5\nF3,2020,3,7\nF4,2020,5,4\n".encode("utf-8")
    n, tied, eff, slope = _independent_sen(neg_csv)
    assert n == 4 and tied == 0 and eff == 6 and slope == -1.5
    c_neg = r4_compare.compute_comparison(base_l, dict(base_r, estimate_value=slope, sample={"valid_obs": n, "pairs": eff}))
    assert c_neg["status"] == "limited_comparable" and c_neg["delta"] == -3.875


def test_r4_projects_isolation_memory_governance_and_reverse_lookup(tmp_path):
    """R4-T08, R4-T09, R4-T10: Same-named projects isolated, memory deactivation, candidate cannot auto-promote."""
    with _init_space(tmp_path, "r4-iso") as (_inst, _app, c, h, own):
        _install_upstream(c, h)
        ds = _upload_csv_dataset(c, h, "面板", "sen.csv", (FIX / "sen-v1.csv").read_bytes(), ["firm", "period"],
                                 columns_meta={"invest": {"unit": "index"}, "output_idx": {"unit": "index"}})
        _create_compute_session(c, h, own, ds["dataset_id"], ds["snapshot_id"], ["firm", "period", "invest", "output_idx"], [])

        p1 = _post(c, h, "/api/v1/r4/projects", {"title": "同名课题", "question": "课题一"}).json()["id"]
        p2 = _post(c, h, "/api/v1/r4/projects", {"title": "同名课题", "question": "课题二"}).json()["id"]
        assert p1 != p2

        # Upload inert-instruction PDF & theory to p1 ONLY
        pdf_b = r4_pdf.build_pdf_from_delimited_text((FIX / "fictional-paper.txt").read_text("utf-8"))
        ref = _post(c, h, f"/api/v1/r4/projects/{p1}/sources", {
            "role": "literature", "title": "Note F-01", "mime": "application/pdf",
            "content_b64": base64.b64encode(pdf_b).decode("ascii"), "page": 2,
        }).json()
        assert ref["reference"]["inert_source_only"] is True

        # Candidate memory cannot auto-promote to verified_fact without verified_source_ref_id!
        mem = _post(c, h, f"/api/v1/r4/projects/{p1}/memories", {
            "memory_type": "candidate_explanation", "proposition": "可能由趋势导致", "source_ref_id": ref["id"],
        }).json()
        bad_prom = _post(c, h, f"/api/v1/r4/projects/{p1}/memories/{mem['id']}/revise", {
            "memory_type": "verified_fact", "expected_version": 1,
        })
        assert bad_prom.status_code == 422

        # Deactivate memory keeps old version auditable & drops it from active retrieval
        _post(c, h, f"/api/v1/r4/projects/{p1}/memories/{mem['id']}/deactivate", {"reason": "已修正"})
        ctx1 = c.post(f"/api/v1/r4/projects/{p1}/retrieve", headers=h, json={"query": "slope"}).json()
        assert ctx1["selected_memories"] == []
        assert any(r["reason"] == "inactive_memory" for r in ctx1["rejected"])

        # Same-named project p2 MUST have zero references or memories from p1!
        ctx2 = c.post(f"/api/v1/r4/projects/{p2}/retrieve", headers=h, json={"query": "slope"}).json()
        assert ctx2["selected_references"] == [] and ctx2["selected_memories"] == []

        # Preview -> revise PDF -> approve MUST return 409 stale plan with 0 rounds!
        req = {"goal": "只描述 invest 与 output_idx 的关系，使用 Sen 斜率。"}
        pv = c.post(f"/api/v1/r4/projects/{p1}/preview", headers=h, json=req).json()
        assert pv["status"] == "preview"
        _post(c, h, f"/api/v1/r4/projects/{p1}/sources/{ref['id']}/revise", {
            "expected_version": 1, "manual_excerpt": "更新后的手工摘录",
        })
        assert _post(c, h, f"/api/v1/r4/projects/{p1}/approve", {"request": req, "expected": pv["expected"]}).status_code == 409
        assert c.get(f"/api/v1/r4/projects/{p1}", headers=h).json()["rounds"] == []

        # Method card revision preserves history & refuses false Lean proof claim
        mnotes = c.get(f"/api/v1/r4/projects/{p1}", headers=h).json()["method_notes"]
        sen_mn = next(m for m in mnotes if m["method_kind"] == "sen")
        rev_mn = _post(c, h, f"/api/v1/r4/projects/{p1}/methods/{sen_mn['id']}/revise", {
            "expected_version": 1, "purpose": "修订后的用途说明", "lean_status": "已证明",
        }).json()
        assert rev_mn["version"] == 2 and rev_mn["method_note"]["lean_status"] == "未证明"
