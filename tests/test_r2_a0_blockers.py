"""Regression tests for R2 Phase-1 blockers: spec contradiction, OLS rejection, strict filters, no custom /import."""
from contextlib import contextmanager
import json
from pathlib import Path
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from argoism.api import create_app
from argoism.core import digest, now
from argoism.mixed_records import Records
from argoism.research_assets import PLAN, STATE
from argoism.study_service import actor_for

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "extensions"


@contextmanager
def _init_space(tmp_path, name="b1"):
    inst = tmp_path / name
    app = create_app(inst)
    with TestClient(app) as client:
        r = client.post("/api/v1/spaces/init", headers={"Idempotency-Key": f"init-{name}"}, json={"space_name": f"A0-{name}"})
        assert r.status_code == 200, r.text
        owner_id = r.json()["owner_id"]
        owner_token = (inst / "owner.token").read_text("ascii").strip()
        headers = {"Authorization": f"Bearer {owner_token}"}
        yield inst, app, client, headers, owner_id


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


def test_phase1_blockers_closed(tmp_path):
    v2_pack = json.loads((EXAMPLES / "local-panel-skill-v2.json").read_text("utf-8"))
    with _init_space(tmp_path, "phase1-blockers") as (inst, app, client, headers, owner_id):
        pv = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                         json={"filename": "v2.json", "content": json.dumps(v2_pack)}).json()
        sk_id = _post(client, headers, "/api/v1/research-v3", pv["action_payload"]["body"]).json()["id"]
        batch_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]

        # 0. Custom CSV import on /research-v3/import MUST fail without writing any snapshot or batch
        bad_imp = _post(client, headers, "/api/v1/research-v3/import", {"csv": "code,year,y,x\n1,2020,1,2\n"})
        assert bad_imp.status_code == 409
        assert len({r["dataset_id"] for r in client.get("/api/v1/datasets", headers=headers).json()["matches"]}) == 1  # only built-in synthetic panel

        tpl_tfp = _post(client, headers, "/api/v1/research-v3/template", {
            "batch": batch_id, "outcome": "TFP_LP", "exposure": "ln数字化转型", "skill": sk_id,
        }).json()

        # 1a. Reject outcome == exposure in /template & /preview
        assert _post(client, headers, "/api/v1/research-v3/template", {
            "batch": batch_id, "outcome": "TFP_LP", "exposure": "TFP_LP",
        }).status_code == 409

        # 1b. Reject contradictory design (design.outcome='size' with old check_binding/program for TFP_LP) BEFORE run creation
        runs_before = len(client.get("/api/v1/research-v3", headers=headers).json()["runs"])
        bad_design = dict(tpl_tfp["design"], outcome="size")
        r_mismatch = client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
            batch=batch_id, method=None, skill=sk_id, mode="explore", goal="矛盾规格", project="SPEC-01",
            seconds=30, attempts=1, lean=False, tools=["Python"],
            design=bad_design, programs={"Python": tpl_tfp["program"]}, check_binding=tpl_tfp["check_binding"],
        ))
        assert r_mismatch.status_code == 409
        # Also reject if BOTH design & check_binding updated to size while program stays TFP_LP!
        tpl_size = _post(client, headers, "/api/v1/research-v3/template", {
            "batch": batch_id, "outcome": "size", "exposure": "ln数字化转型", "skill": sk_id,
        }).json()
        assert client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
            batch=batch_id, method=None, skill=sk_id, mode="explore", goal="旧程序配新口径", project="SPEC-01",
            seconds=30, attempts=1, lean=False, tools=["Python"],
            design=tpl_size["design"], programs={"Python": tpl_tfp["program"]}, check_binding=tpl_size["check_binding"],
        )).status_code == 409
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == runs_before

        # 2. Controlled template & controlled_a0 REJECT OLS / unknown estimator (Sen slope only)
        assert _post(client, headers, "/api/v1/research-v3/template", {
            "batch": batch_id, "outcome": "TFP_LP", "exposure": "ln数字化转型", "estimator": "OLS",
        }).status_code == 409
        assert client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
            batch=batch_id, method=None, skill=sk_id, mode="explore", goal="受控 OLS", project="SPEC-01",
            seconds=30, attempts=1, lean=False, tools=["Python"],
            design=dict(tpl_tfp["design"], estimator="OLS"),
            programs={"Python": tpl_tfp["program"]},
            check_binding=dict(tpl_tfp["check_binding"], estimator="OLS"),
        )).status_code == 409

        # 3. Strict single-column numeric filter: reject compound, unit-suffixed, non-finite BEFORE preview/run
        for bad_flt in (
            "year >= 2019 and year <= 2020",
            "year >= 2019 || year == 2020",
            "year >= 2019年",
            "year == nan",
            "code >= 1;",
        ):
            assert _post(client, headers, "/api/v1/research-v3/template", {
                "batch": batch_id, "outcome": "TFP_LP", "exposure": "ln数字化转型", "sample_filter": bad_flt,
            }).status_code == 409, bad_flt
            assert client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
                batch=batch_id, method=None, skill=sk_id, mode="explore", goal="坏筛选", project="SPEC-01",
                seconds=30, attempts=1, lean=False, tools=["Python"],
                design=dict(tpl_tfp["design"], sample_filter=bad_flt),
                programs={"Python": tpl_tfp["program"]},
                check_binding=tpl_tfp["check_binding"],
            )).status_code == 409, bad_flt

        # 4. Legal distinct outcomes: insufficient_obs (year == 2023 -> 1 row) vs legal empty zero_obs (year >= 2099 -> 0 rows)
        tpl_2023 = _post(client, headers, "/api/v1/research-v3/template", {
            "batch": batch_id, "outcome": "TFP_LP", "exposure": "ln数字化转型", "sample_filter": "year == 2023", "skill": sk_id,
        }).json()
        p_2023 = client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
            batch=batch_id, method=None, skill=sk_id, mode="explore", goal="2023 单条", project="SPEC-01",
            seconds=30, attempts=1, lean=False, tools=["Python"],
            design=tpl_2023["design"], programs={"Python": tpl_2023["program"]}, check_binding=tpl_2023["check_binding"],
        )).json()
        r_2023 = _post(client, headers, "/api/v1/research-v3",
                       {"action": "approve", "request": dict(batch=batch_id, method=None, skill=sk_id, mode="explore",
                                                             goal="2023 单条", project="SPEC-01", seconds=30, attempts=1,
                                                             lean=False, tools=["Python"], design=tpl_2023["design"],
                                                             programs={"Python": tpl_2023["program"]},
                                                             check_binding=tpl_2023["check_binding"]),
                        "expected": p_2023["expected"]}).json()["id"]
        d_2023 = _wait_run(client, headers, r_2023)
        assert d_2023["results"]["Python"]["payload"]["diagnostic"] == "insufficient_obs"
        assert "有效观测不足" in d_2023["state"]["summary"]["contract"]
        assert "零变异" not in d_2023["state"]["summary"]["contract"]

        tpl_empty = _post(client, headers, "/api/v1/research-v3/template", {
            "batch": batch_id, "outcome": "TFP_LP", "exposure": "ln数字化转型", "sample_filter": "year >= 2099", "skill": sk_id,
        }).json()
        req_empty = dict(batch=batch_id, method=None, skill=sk_id, mode="explore", goal="合法空样本", project="SPEC-01",
                         seconds=30, attempts=1, lean=False, tools=["Python"], design=tpl_empty["design"],
                         programs={"Python": tpl_empty["program"]}, check_binding=tpl_empty["check_binding"])
        p_empty = client.post("/api/v1/research-v3/preview", headers=headers, json=req_empty).json()
        r_empty = _post(client, headers, "/api/v1/research-v3",
                        {"action": "approve", "request": req_empty, "expected": p_empty["expected"]}).json()["id"]
        d_empty = _wait_run(client, headers, r_empty)
        assert d_empty["results"]["Python"]["payload"]["diagnostic"] == "zero_obs"
        assert "有效观测为空" in d_empty["state"]["summary"]["contract"]

        # 5. Historical mismatched record (simulating pre-fix 506a3b9 DB) reads safely with read-only alert, no DB mutation
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            legacy_p = dict(
                protocol=3, pilot=False, goal="历史遗留矛盾记录", batch=batch_id, spec={}, input="h",
                design=dict(tpl_tfp["design"], outcome="size"), design_digest="d",
                method=None, method_binding="none", frozen_binding=None, assumptions="探索",
                skill=sk_id, checks=["log", "missing_summary"], skill_rules=[], tools={"Python": {}},
                programs={"Python": tpl_tfp["program"]}, program_digests={}, code="c",
                capability="program.explore.v1", principal=None, limits=dict(seconds=30, attempts=1),
                proof=None, synthetic=True, columns=[], destination="local", min_clusters=30,
                external=False, check_binding=tpl_tfp["check_binding"],
            )
            leg_id = s.append(PLAN, legacy_p)["id"]
            s.append(STATE, dict(phase="complete", principal=None, nodes={}, attempts=[], events=[],
                                 summary=dict(contract="受控探索", declarative_checks=dict(pass_status="检查通过")),
                                 expires=now(999)), leg_id)
        d_leg = client.get(f"/api/v1/research-v3/{leg_id}", headers=headers).json()
        assert d_leg["historical_mismatch_notice"]
        assert d_leg["state"]["summary"]["declarative_checks"]["consistency_mismatch"] is True
        assert d_leg["state"]["summary"]["declarative_checks"]["pass_status"] != "检查通过"
