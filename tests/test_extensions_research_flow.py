"""Unit and API tests for declarative checks, controlled A0 flow, upgrade preview, and provenance."""
from contextlib import contextmanager
import json
from pathlib import Path
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from argoism.api import create_app
from argoism.core import digest, now
from argoism import research_checks as checks_mod
from sdk.research import credential

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "extensions"


@contextmanager
def _init_space(tmp_path, name="ext"):
    inst = tmp_path / name
    app = create_app(inst)
    with TestClient(app) as client:
        r = client.post("/api/v1/spaces/init", headers={"Idempotency-Key": f"init-{name}"}, json={"space_name": f"A0-{name}"})
        assert r.status_code == 200, r.text
        owner_token = (inst / "owner.token").read_text("ascii").strip()
        headers = {"Authorization": f"Bearer {owner_token}"}
        yield inst, app, client, headers


def _post(client, headers, path, body, key=None):
    return client.post(path, headers={**headers, "Idempotency-Key": key or uuid.uuid4().hex}, json=body)


def _wait_run(client, headers, run_id, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        d = client.get(f"/api/v1/research-v3/{run_id}", headers=headers).json()
        if d["state"]["phase"] != "active":
            return d
        time.sleep(0.15)
    raise AssertionError(f"Run {run_id} timed out")


# --- Unit tests on small hand-computable CSV fixtures ---

def test_unit_single_sample_selector_multi_col_missing_not_double_counted():
    csv_text = (
        "code,year,y,x,z\n"
        "1,2020,10,1,5\n"
        "1,2021,,,\n"        # all 3 missing -> counts once for dropped_missing_rows!
        "2,2020,20,2,6\n"
        "2,2021,25,,7\n"     # x missing -> counts once
        "3,2020,30,3,8\n"
        "3,2018,40,4,9\n"    # filtered out by year >= 2020
    )
    sample = checks_mod.select_valid_sample(
        csv_text, outcome="y", exposure="x", controls=["z"], sample_filter="year >= 2020"
    )
    assert sample["ok"] is True
    assert sample["raw_rows"] == 6
    assert sample["filtered_rows"] == 5
    assert sample["dropped_missing_rows"] == 2
    assert sample["valid_obs"] == 3
    assert sample["filtered_rows"] == sample["valid_obs"] + sample["dropped_missing_rows"]
    assert sample["per_column_missing"] == {"y": 1, "x": 2, "z": 1}

    ms = checks_mod.check_missing_summary(sample)
    zv = checks_mod.check_zero_variance_guard(sample)
    assert ms["status"] == "passed" and ms["metrics"]["dropped_missing_rows"] == 2
    assert zv["status"] == "passed" and zv["metrics"]["distinct_exposure"] == 3


def test_unit_zero_obs_and_zero_variance_boundaries():
    # All missing -> 0 valid obs must FAIL missing_summary and zero_variance_guard
    all_missing = "code,year,y,x\n1,2020,,1\n2,2020,2,\n"
    s0 = checks_mod.select_valid_sample(all_missing, outcome="y", exposure="x")
    assert s0["filtered_rows"] == 2 and s0["valid_obs"] == 0
    ms0 = checks_mod.check_missing_summary(s0)
    zv0 = checks_mod.check_zero_variance_guard(s0)
    assert ms0["status"] == "failed" and ms0["code"] == "zero_obs"
    assert zv0["status"] == "failed" and zv0["code"] == "zero_obs" and zv0["slope_blocked"] is True

    # Multiple valid obs but constant x -> exact zero_variance (never low-variance)
    const_x = "code,year,y,x\n1,2020,10,5.0\n2,2020,20,5\n3,2020,30,5.00\n"
    sz = checks_mod.select_valid_sample(const_x, outcome="y", exposure="x")
    assert sz["valid_obs"] == 3
    ms_z = checks_mod.check_missing_summary(sz)
    zv_z = checks_mod.check_zero_variance_guard(sz)
    assert ms_z["status"] == "passed"
    assert zv_z["status"] == "failed" and zv_z["code"] == "zero_variance"
    assert zv_z["slope_blocked"] is True and zv_z["metrics"]["distinct_exposure"] == 1
    assert zv_z["metrics"]["variance"] == 0.0 and zv_z.get("remediation")

    # 1 valid obs -> insufficient_obs
    one_obs = "code,year,y,x\n1,2020,10,5.0\n"
    s1 = checks_mod.select_valid_sample(one_obs, outcome="y", exposure="x")
    zv1 = checks_mod.check_zero_variance_guard(s1)
    assert zv1["status"] == "failed" and zv1["code"] == "insufficient_obs" and zv1["slope_blocked"] is True


def test_unit_arbitrary_script_and_unknown_rules_never_claim_passed():
    csv_text = "code,year,y,x\n1,2020,10,1\n2,2020,20,2\n"
    ctrl_src = checks_mod.controlled_a0_program(outcome="y", exposure="x")
    base_plan = dict(
        pilot=False,
        skill="sk-1",
        checks=["log", "missing_summary", "zero_variance_guard"],
        skill_rules=[{"id": "example:panel-missing-check"}, {"id": "example:zero-variance-guard"}],
        tools={"Python": {}},
        design=dict(outcome="y", exposure="x", estimator="Sen slope", sample="全部", assumptions="探索"),
        check_binding=dict(mode="controlled_a0", outcome="y", exposure="x"),
        programs={"Python": ctrl_src.replace("\n", "\r\n")},  # CRLF controlled script still covered
    )
    samp = checks_mod.select_valid_sample(csv_text, outcome="y", exposure="x")
    ok_payload = dict(
        template=checks_mod.CONTROLLED_TEMPLATE_ID, estimator_id="sen_slope", estimator_version="1.0",
        outcome="y", exposure="x", key_fields=["code", "year"], input_columns_received=["code", "year", "y", "x"],
        raw_rows=2, filtered_rows=2, valid_obs=2, dropped_missing_rows=0, per_column_missing={"y": 0, "x": 0},
        distinct_exposure=2, total_combinations=1, equal_x_pairs=0, pairs=1, slope=10.0, diagnostic="ok",
        valid_keys=samp["valid_keys"], sample_sha256=samp["sample_sha256"],
    )
    ok_res = {"Python": {"success": True, "exit": 0, "log": "AR3_PY_SUMMARY {}", "payload": ok_payload, "receipt": digest(ok_payload)}}

    # 1. Valid controlled A0 template with complete receipt -> executed, passed & numerically re-verified
    dc_ok = checks_mod.evaluate_declarative_checks(base_plan, ok_res, raw_csv=csv_text)
    assert dc_ok["guidance_status"] == "提供指导"
    assert dc_ok["binding_status"] == "已绑定"
    assert dc_ok["execution_status"] == "检查已执行"
    assert dc_ok["pass_status"] == "检查通过"
    assert dc_ok["execution_verification"]["sample_digest_matched"] is True
    assert dc_ok["execution_verification"]["numeric_verified"] is True

    # Missing sample_sha256 with recomputed receipt MUST NOT claim passed or sample matched
    bad_payload = {k: v for k, v in ok_payload.items() if k != "sample_sha256"}
    bad_res = {"Python": {"success": True, "exit": 0, "log": "AR3_PY_SUMMARY {}", "payload": bad_payload, "receipt": digest(bad_payload)}}
    dc_missing = checks_mod.evaluate_declarative_checks(base_plan, bad_res, raw_csv=csv_text)
    assert dc_missing["slope_blocked"] is True and dc_missing["receipt_incomplete"] is True
    assert dc_missing["execution_verification"]["sample_digest_matched"] is False
    assert dc_missing["pass_status"] != "检查通过"

    # 2. Arbitrary user script -> MUST NOT claim passed even if parameters bound
    dc_free = checks_mod.evaluate_declarative_checks(
        dict(base_plan, programs={"Python": "import json; print(json.dumps({'pairs':1,'slope':1.5}))"}),
        ok_res, raw_csv=csv_text,
    )
    assert dc_free["guidance_status"] == "提供指导"
    assert dc_free["binding_status"] == "已绑定"
    assert dc_free["execution_status"] == "检查未执行或不支持"
    assert "仅人工核对" in dc_free["pass_status"] and "检查通过" not in dc_free["pass_status"]

    # 3. Unknown check or unknown rule -> MUST NOT claim passed
    dc_unk = checks_mod.evaluate_declarative_checks(
        dict(base_plan, checks=["missing_summary", "unknown_fancy_check"]),
        ok_res, raw_csv=csv_text,
    )
    assert dc_unk["execution_status"] == "检查未执行或不支持"
    assert "仅人工核对" in dc_unk["pass_status"]

    dc_unk_rule = checks_mod.evaluate_declarative_checks(
        dict(base_plan, skill_rules=[{"id": "custom:unregistered-rule"}]),
        ok_res, raw_csv=csv_text,
    )
    assert dc_unk_rule["execution_status"] == "检查未执行或不支持"


# --- Full API end-to-end integration tests ---

def test_extension_lifecycle_checks_provenance_and_rollback(tmp_path):
    v1_pack = json.loads((EXAMPLES / "local-panel-skill-v1.json").read_text("utf-8"))
    v2_pack = json.loads((EXAMPLES / "local-panel-skill-v2.json").read_text("utf-8"))

    with _init_space(tmp_path, "ext-e2e") as (inst, app, client, headers):
        # 1. Preview & install v1.0 Skill
        pv1 = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                          json={"filename": "local-panel-skill-v1.json", "content": json.dumps(v1_pack)}).json()
        assert pv1["valid"] is True and pv1["action_payload"]["body"]["expected"] == "__new__"
        sk_v1_id = _post(client, headers, "/api/v1/research-v3", pv1["action_payload"]["body"]).json()["id"]

        # Stale re-confirm with __new__ expected MUST reject 409
        r_dup = _post(client, headers, "/api/v1/research-v3", pv1["action_payload"]["body"])
        assert r_dup.status_code == 409

        # 2. Import synthetic SPEC-01 panel & request controlled A0 template
        batch_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]
        tpl = _post(client, headers, "/api/v1/research-v3/template", {
            "batch": batch_id, "outcome": "TFP_LP", "exposure": "ln数字化转型", "skill": sk_v1_id,
        }).json()
        req1 = dict(
            batch=batch_id, method=None, skill=sk_v1_id, mode="explore",
            goal="V1.0 受控探索 · 缺失检查", project="SPEC-01", seconds=30, attempts=1,
            lean=False, tools=["Python"], design=tpl["design"],
            programs={"Python": tpl["program"]}, check_binding=tpl["check_binding"],
        )
        pr1 = client.post("/api/v1/research-v3/preview", headers=headers, json=req1).json()
        run1_id = _post(client, headers, "/api/v1/research-v3",
                        {"action": "approve", "request": req1, "expected": pr1["expected"]}).json()["id"]
        d1 = _wait_run(client, headers, run1_id)
        dc1 = d1["state"]["summary"]["declarative_checks"]
        assert dc1["guidance_status"] == "提供指导"
        assert dc1["binding_status"] == "已绑定"
        assert dc1["execution_status"] == "检查已执行"
        assert dc1["pass_status"] == "检查通过"
        ms1 = next(x for x in dc1["results"] if x["check"] == "missing_summary")
        assert ms1["status"] == "passed"
        assert ms1["metrics"]["filtered_rows"] == 270 and ms1["metrics"]["dropped_missing_rows"] == 2 and ms1["metrics"]["valid_obs"] == 268
        assert any(e["verb"] == "checks_evaluated" for e in d1["events"])

        # 3. Preview v1.1 update: structured diff + exact bound impact count, cancel changes nothing
        pv2 = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                          json={"filename": "local-panel-skill-v2.json", "content": json.dumps(v2_pack)}).json()
        assert pv2["valid"] is True
        ut = pv2["update_target"]
        assert ut["structured_diff"]["checks_added"] == ["zero_variance_guard"]
        assert [r["id"] for r in ut["structured_diff"]["rules_added"]] == ["example:zero-variance-guard"]
        assert ut["impact"]["known"] is True and ut["impact"]["total_runs"] == 1
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["skills"]) == 1  # preview wrote nothing

        sk_v2_id = _post(client, headers, "/api/v1/research-v3", pv2["action_payload"]["body"]).json()["id"]
        # Re-submitting stale pv2 (expected=sk_v1_id) MUST fail 409!
        assert _post(client, headers, "/api/v1/research-v3", pv2["action_payload"]["body"]).status_code == 409

        # Verify custom CSV upload to /research-v3/import is rejected with zero DB writes
        assert _post(client, headers, "/api/v1/research-v3/import", {"csv": "code,year,y,x\n1,2020,1,2\n"}).status_code == 409

        # 4. Run 2 on v1.1 against standard A0 panel using exposure="year", sample_filter="year == 2019" (33 obs, zero variance)
        tpl_z = _post(client, headers, "/api/v1/research-v3/template", {
            "batch": batch_id, "outcome": "TFP_LP", "exposure": "year", "sample_filter": "year == 2019", "skill": sk_v2_id,
        }).json()
        tok_d, dig_d = credential()
        req2 = dict(
            batch=batch_id, method=None, skill=sk_v2_id, mode="explore",
            goal="V1.1 零变异拦截", project="SPEC-01", seconds=30, attempts=1,
            lean=False, tools=["Python"], design=tpl_z["design"], delegate=dig_d,
            programs={"Python": tpl_z["program"]}, check_binding=tpl_z["check_binding"],
        )
        pr2 = client.post("/api/v1/research-v3/preview", headers=headers, json=req2).json()
        run2_id = _post(client, headers, "/api/v1/research-v3",
                        {"action": "approve", "request": req2, "expected": pr2["expected"]}).json()["id"]
        d2 = _wait_run(client, headers, run2_id)
        dc2 = d2["state"]["summary"]["declarative_checks"]
        assert dc2["execution_status"] == "检查已执行"
        assert dc2["pass_status"] == "检查未通过（已拦截）"
        assert d2["state"]["summary"]["slope_blocked"] is True
        zv2 = next(x for x in dc2["results"] if x["check"] == "zero_variance_guard")
        assert zv2["status"] == "failed" and zv2["code"] == "zero_variance"
        assert zv2["metrics"]["valid_obs"] == 33 and zv2["metrics"]["distinct_exposure"] == 1

        # Delegate projection reflects declarative checks cleanly without raw CSV leakage
        proj = client.get(f"/api/v1/research-v3/{run2_id}", headers={"Authorization": f"Bearer {tok_d}"}).json()
        assert proj["slope_blocked"] is True
        assert proj["declarative_checks"]["pass_status"] == "检查未通过（已拦截）"
        assert "valid_rows" not in json.dumps(proj) and "valid_keys" not in json.dumps(proj)

        # 5. Project constraint not bypassed on SPEC-02 skill
        other_proj = dict(v2_pack, source="local://examples/other-proj", id="other-proj", project="SPEC-02")
        pv_other = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                               json={"filename": "other.json", "content": json.dumps(other_proj)}).json()
        other_id = _post(client, headers, "/api/v1/research-v3", pv_other["action_payload"]["body"]).json()["id"]
        assert client.post("/api/v1/research-v3/preview", headers=headers,
                           json=dict(req1, skill=other_id, project="SPEC-01")).status_code == 409

        # 6. Controlled binding with mismatched arbitrary script rejected (409); pure manual script never claims passed
        assert client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
            req1, skill=sk_v2_id, programs={"Python": "import json; print(json.dumps({'pairs': 3, 'slope': 1.25}))"}
        )).status_code == 409

        req3 = dict(
            batch=batch_id, method=None, skill=sk_v2_id, mode="explore",
            goal="用户自由脚本（未覆盖）", project="SPEC-01", seconds=30, attempts=1,
            lean=False, tools=["Python"], design=tpl["design"],
            programs={"Python": "import json; print(json.dumps({'pairs': 3, 'slope': 1.25}))"},
        )
        pr3 = client.post("/api/v1/research-v3/preview", headers=headers, json=req3).json()
        run3_id = _post(client, headers, "/api/v1/research-v3",
                        {"action": "approve", "request": req3, "expected": pr3["expected"]}).json()["id"]
        d3 = _wait_run(client, headers, run3_id)
        dc3 = d3["state"]["summary"]["declarative_checks"]
        assert dc3["execution_status"] == "检查未执行或不支持"
        assert "仅人工核对" in dc3["pass_status"] and "检查通过" not in dc3["pass_status"]

        # 7. Rollback v1.1 -> v1.0 & toggle disable: historical 1.0 & 1.1 runs stay immutable & exact provenance preserved
        rb_id = _post(client, headers, "/api/v1/research-v3",
                      {"action": "rollback", "id": sk_v2_id, "version": sk_v1_id}).json()["id"]
        dis_id = _post(client, headers, "/api/v1/research-v3", {"action": "toggle", "id": rb_id}).json()["id"]
        assert _post(client, headers, "/api/v1/research-v3", {"action": "toggle", "id": rb_id}).status_code == 409  # stale head

        # Active disabled skill rejects new study creation (never swaps silently)
        assert client.post("/api/v1/research-v3/preview", headers=headers,
                           json=dict(req1, skill=dis_id)).status_code == 409

        # Reading historical run 1 & run 2 retains exact frozen version & checks
        h1 = client.get(f"/api/v1/research-v3/{run1_id}", headers=headers).json()
        h2 = client.get(f"/api/v1/research-v3/{run2_id}", headers=headers).json()
        assert h1["skill_record"]["body"]["version"] == "1.0"
        assert h2["skill_record"]["body"]["version"] == "1.1"
        idx = client.get("/api/v1/research-v3", headers=headers).json()
        by_id = {r["id"]: r for r in idx["runs"]}
        assert by_id[run1_id]["skill"] == sk_v1_id and by_id[run1_id]["skill_pkg_version"] == "1.0"
        assert by_id[run2_id]["skill"] == sk_v2_id and by_id[run2_id]["skill_pkg_version"] == "1.1"
