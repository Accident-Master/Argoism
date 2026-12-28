"""Targeted R1b regression suite: spec-program binding, proof status truthiness, and Skill install order."""
from contextlib import contextmanager
import json
from pathlib import Path
import time
import pytest
from fastapi.testclient import TestClient

from argoism.api import create_app
from argoism.core import digest, now, sha
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from argoism import research_assets as assets, research_panel as panel

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "extensions"


@contextmanager
def _init_space(tmp_path, name="inst"):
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
    return client.post(path, headers={**headers, "Idempotency-Key": key or digest(body) + str(now())}, json=body)


def _wait_run(client, headers, run_id, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        d = client.get(f"/api/v1/research-v3/{run_id}", headers=headers).json()
        if d["state"]["phase"] != "active":
            return d
        time.sleep(0.2)
    raise AssertionError(f"Run {run_id} timed out")


def test_r1b_1_spec_and_program_binding(tmp_path):
    with _init_space(tmp_path, "r1b1") as (inst, app, client, headers, owner_id):
        assert _post(client, headers, "/api/v1/research-v3", {"action": "install"}).status_code == 200
        batch_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]
        idx = client.get("/api/v1/research-v3", headers=headers).json()
        twfe_id = idx["methods"][0]["id"]

        sen_design = dict(
            sample="两变量非缺失且横坐标不等的所有无序对",
            estimator="Sen slope",
            outcome="TFP_LP",
            assumptions="仅描述，不作独立同分布推断",
        )
        sen_prog = (
            "import csv, itertools, json, statistics\n"
            "with open('../input.csv', encoding='utf8') as f:\n"
            "    rows=[(float(z['ln数字化转型']),float(z['TFP_LP'])) for z in csv.DictReader(f) if z['TFP_LP'] and z['ln数字化转型']]\n"
            "v=[(d-b)/(c-a) for (a,b),(c,d) in itertools.combinations(rows,2) if c!=a]\n"
            "print(json.dumps(dict(pairs=len(v), slope=statistics.median(v))))\n"
        )
        req1 = dict(batch=batch_id, method=twfe_id, skill=None, mode="explore",
                    goal="探索 Sen 斜率 (TFP_LP)", project="SPEC-01", seconds=30, attempts=2,
                    lean=False, tools=["Python"], design=sen_design, programs={"Python": sen_prog})
        p1 = client.post("/api/v1/research-v3/preview", headers=headers, json=req1)
        assert p1.status_code == 200, p1.text
        assert p1.json()["plan"]["method_binding"] == "inspiration_only"
        run1 = _post(client, headers, "/api/v1/research-v3",
                     {"action": "approve", "request": req1, "expected": p1.json()["expected"]}).json()["id"]
        d1 = _wait_run(client, headers, run1)
        assert d1["state"]["phase"] == "complete"
        res1 = d1["results"]["Python"]["payload"]
        assert res1["pairs"] == 35778 and abs(res1["slope"] - (-0.18976561652107407)) < 1e-12

        att1 = d1["attempts"][0]["id"]
        cand_id = _post(client, headers, "/api/v1/research-v3", {
            "action": "method", "attempt": att1,
            "method": dict(
                name="Sen · 成对斜率中位数", origin="agent", author="tester", source=att1, location=run1,
                license="A0", estimand="Sen 成对斜率中位数", assumptions=sen_design["assumptions"],
                theory="非参数稳健位置估计", literature="Sen (1968)", reason="复用验证",
                counterexample="横坐标零变异不可估计", diagnostics=[], proof=None,
            )
        }).json()["id"]
        rev_id = _post(client, headers, "/api/v1/research-v3",
                       {"action": "review", "id": cand_id, "note": "核对来源与复用"}).json()["id"]

        # 1. Exact same specification -> reused, identical program sha & outputs
        req_same = dict(batch=batch_id, method=rev_id, skill=None, mode="explore",
                        goal="同规格复用 Sen", project="SPEC-01", seconds=30, attempts=2,
                        lean=False, tools=["Python"], design=sen_design)
        p_same = client.post("/api/v1/research-v3/preview", headers=headers, json=req_same)
        assert p_same.status_code == 200, p_same.text
        assert p_same.json()["plan"]["method_binding"] == "reused"
        assert p_same.json()["plan"]["program_digests"]["Python"] == sha(sen_prog.encode())
        run_same = _post(client, headers, "/api/v1/research-v3",
                         {"action": "approve", "request": req_same, "expected": p_same.json()["expected"]}).json()["id"]
        d_same = _wait_run(client, headers, run_same)
        assert d_same["state"]["phase"] == "complete"
        assert d_same["results"]["Python"]["program"] == sha(sen_prog.encode())
        assert d_same["results"]["Python"]["payload"]["pairs"] == 35778
        assert abs(d_same["results"]["Python"]["payload"]["slope"] - (-0.18976561652107407)) < 1e-12

        runs_before_reject = len(client.get("/api/v1/research-v3", headers=headers).json()["runs"])

        # 2. Mismatches MUST NOT be marked reused and MUST be rejected without creating runs
        bad_requests = [
            dict(req_same, design=dict(sen_design, outcome="size")),
            dict(req_same, design=dict(sen_design, outcome="size"), programs={"Python": sen_prog}),
            dict(req_same, design=dict(sen_design, outcome="size"), binding="reused"),
            dict(req_same, design=dict(sen_design, sample="year >= 2019")),
            dict(req_same, design=dict(sen_design, sample="year >= 2019"), programs={"Python": sen_prog}),
            dict(req_same, design=dict(sen_design, assumptions="假设改变")),
            dict(req_same, tools=["Stata"]),
            dict(req_same, binding="reused", programs={"Python": "import json; print(json.dumps({'pairs':1,'slope':0}))"}),
            dict(req_same, parent=run_same, design=dict(sen_design, outcome="size"), programs={"Python": sen_prog}),
        ]
        for bad_req in bad_requests:
            rp = client.post("/api/v1/research-v3/preview", headers=headers, json=bad_req)
            assert rp.status_code in (409, 422), (bad_req, rp.text)
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == runs_before_reject

        # Replacing program without binding="reused" MUST become "derived", not "reused"
        alt_prog = "import json\nprint(json.dumps({'pairs': 10, 'slope': 0.0}))\n"
        p_rep = client.post("/api/v1/research-v3/preview", headers=headers,
                            json=dict(req_same, design=dict(sen_design, assumptions="新前提描述"), programs={"Python": alt_prog}))
        assert p_rep.status_code == 200, p_rep.text
        assert p_rep.json()["plan"]["method_binding"] == "derived"
        assert p_rep.json()["plan"]["assumptions"] == "新前提描述"

        # Retry on a reused run cannot silently swap source code
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            from argoism import research_flow as flow
            _, sb = flow.load(s, run_same)
            sb["phase"] = "active"
            sb["nodes"]["Python"].update(state="failed", attempt=1)
            flow.event(s, run_same, sb, "failed", "Python", "simulated")
        r_retry = _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": run_same, "node": "Python", "source": alt_prog,
            "parent": d_same["attempts"][0]["id"], "design": sen_design
        })
        assert r_retry.status_code in (409, 422), r_retry.text

        # 3. Derived new specification for outcome='size' (full years) -> real execution
        size_design = dict(sen_design, outcome="size", assumptions="仅描述 size 与转型斜率，非原方法前提")
        size_prog = (
            "import csv, itertools, json, statistics\n"
            "with open('../input.csv', encoding='utf8') as f:\n"
            "    rows=[(float(z['ln数字化转型']),float(z['size'])) for z in csv.DictReader(f) if z['size'] and z['ln数字化转型']]\n"
            "v=[(d-b)/(c-a) for (a,b),(c,d) in itertools.combinations(rows,2) if c!=a]\n"
            "print(json.dumps(dict(pairs=len(v), slope=statistics.median(v))))\n"
        )
        req_size = dict(batch=batch_id, method=rev_id, skill=None, mode="explore",
                        goal="派生规格：Sen (size 全年)", project="SPEC-01", seconds=30, attempts=2,
                        lean=False, tools=["Python"], design=size_design, programs={"Python": size_prog},
                        binding="derived", parent=run_same)
        p_size = client.post("/api/v1/research-v3/preview", headers=headers, json=req_size)
        assert p_size.status_code == 200, p_size.text
        assert p_size.json()["plan"]["method_binding"] == "derived"
        assert p_size.json()["plan"]["assumptions"] == size_design["assumptions"]
        assert p_size.json()["plan"]["program_digests"]["Python"] != sha(sen_prog.encode())
        run_size = _post(client, headers, "/api/v1/research-v3",
                         {"action": "approve", "request": req_size, "expected": p_size.json()["expected"]}).json()["id"]
        d_size = _wait_run(client, headers, run_size)
        assert d_size["state"]["phase"] == "complete"
        assert d_size["results"]["Python"]["payload"]["pairs"] == 35778
        assert abs(d_size["results"]["Python"]["payload"]["slope"] - (-0.10872370954645237)) < 1e-12
        assert "未核验" in d_size["state"]["summary"]["contract"]

        # 4. Derived new specification for TFP_LP with year >= 2019 -> real execution
        yr_design = dict(sen_design, sample="year >= 2019", assumptions="仅 2019 年及以后样本描述性探索")
        yr_prog = (
            "import csv, itertools, json, statistics\n"
            "with open('../input.csv', encoding='utf8') as f:\n"
            "    rows=[(float(z['ln数字化转型']),float(z['TFP_LP'])) for z in csv.DictReader(f) if int(z['year'])>=2019 and z['TFP_LP'] and z['ln数字化转型']]\n"
            "v=[(d-b)/(c-a) for (a,b),(c,d) in itertools.combinations(rows,2) if c!=a]\n"
            "print(json.dumps(dict(pairs=len(v), slope=statistics.median(v))))\n"
        )
        req_yr = dict(batch=batch_id, method=rev_id, skill=None, mode="explore",
                      goal="派生规格：Sen (TFP_LP year>=2019)", project="SPEC-01", seconds=30, attempts=2,
                      lean=False, tools=["Python"], design=yr_design, programs={"Python": yr_prog},
                      binding="derived", parent=run_same)
        p_yr = client.post("/api/v1/research-v3/preview", headers=headers, json=req_yr)
        assert p_yr.status_code == 200, p_yr.text
        assert p_yr.json()["plan"]["method_binding"] == "derived"
        run_yr = _post(client, headers, "/api/v1/research-v3",
                       {"action": "approve", "request": req_yr, "expected": p_yr.json()["expected"]}).json()["id"]
        d_yr = _wait_run(client, headers, run_yr)
        assert d_yr["state"]["phase"] == "complete"
        assert d_yr["results"]["Python"]["payload"]["pairs"] == 2556
        assert abs(d_yr["results"]["Python"]["payload"]["slope"] - (-0.7173811702546431)) < 1e-12


def test_r1b_2_lean_proof_status_truthiness(tmp_path, monkeypatch):
    with _init_space(tmp_path, "r1b2") as (inst, app, client, headers, owner_id):
        # 1. Fresh install MUST NOT mark builtin TWFE as verified without real binding
        assert _post(client, headers, "/api/v1/research-v3", {"action": "install"}).status_code == 200
        idx = client.get("/api/v1/research-v3", headers=headers).json()
        twfe = idx["methods"][0]["body"]
        twfe_id = idx["methods"][0]["id"]
        skill_id = idx["skills"][0]["id"]
        assert twfe["proof"] is None
        assert twfe["proof_obligation"] == "Residual.uniqueSlope"
        assert twfe["proof_status"] == "unverified"
        assert twfe["proof_binding"] is None
        assert twfe["library_theorem"]["theorem"] == "Residual.uniqueSlope"

        # 2. Manual copies without real Lean run evidence MUST be rejected or unverified
        for fake_proof in ("Example.UncheckedClaim", "Residual.uniqueSlope"):
            r_bad = _post(client, headers, "/api/v1/research-v3", {
                "action": "method",
                "method": dict(twfe, name="FakeCopy", origin="user", proof=fake_proof, proof_status="verified"),
            })
            assert r_bad.status_code in (409, 422), (fake_proof, r_bad.text)

        # Declaring proof_obligation without claiming proof returns 200 + unverified
        r_ob = _post(client, headers, "/api/v1/research-v3", {
            "action": "method",
            "method": dict(twfe, name="DeclaredObligationOnly", origin="user",
                           proof=None, proof_obligation="Residual.uniqueSlope", proof_status="verified"),
        })
        assert r_ob.status_code == 200, r_ob.text
        idx2 = client.get("/api/v1/research-v3", headers=headers).json()
        ob_rec = next(m for m in idx2["methods"] if m["id"] == r_ob.json()["id"])
        assert ob_rec["body"]["proof_status"] == "unverified"
        assert ob_rec["body"]["proof_binding"] is None

        # Historical DB record claiming verified with proof_binding=None MUST read honestly as unverified
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            corrupt = s.append(assets.METHOD, dict(
                twfe, name="LegacyUnchecked", origin="user",
                proof="Example.UncheckedClaim", proof_status="verified", proof_binding=None
            ))
        idx_corrupt = client.get("/api/v1/research-v3", headers=headers).json()
        c_view = next(m for m in idx_corrupt["methods"] if m["id"] == corrupt["id"])
        assert c_view["body"]["proof_status"] == "unverified"
        assert c_view["body"]["proof_evaluation"]["verified"] is False
        assert "缺少实际 Lean 核验绑定证据" in c_view["_scope_notice"]

        # 3. Pilot WITHOUT Lean (lean=False) -> unverified; review cannot promote
        batch_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]
        req_nolean = dict(batch=batch_id, method=twfe_id, skill=skill_id, mode="pilot",
                          goal="Pilot without Lean", project="SPEC-01", seconds=45, attempts=1,
                          lean=False, tools=["Stata", "Python"], design=panel.DESIGN)
        p_nolean = client.post("/api/v1/research-v3/preview", headers=headers, json=req_nolean).json()
        run_nolean = _post(client, headers, "/api/v1/research-v3",
                           {"action": "approve", "request": req_nolean, "expected": p_nolean["expected"]}).json()["id"]
        d_nolean = _wait_run(client, headers, run_nolean)
        assert d_nolean["state"]["phase"] == "complete"
        assert "lean" not in d_nolean["state"]["nodes"]
        py_att_nl = next(a["id"] for a in d_nolean["attempts"] if a["body"]["node"] == "Python")

        # Reject claiming proof on lean=False pilot
        r_nl_bad = _post(client, headers, "/api/v1/research-v3", {
            "action": "method", "attempt": py_att_nl,
            "method": dict(twfe, name="TWFE-NoLean-Fake", origin="agent",
                           source=py_att_nl, location=run_nolean, proof="Residual.uniqueSlope"),
        })
        assert r_nl_bad.status_code in (409, 422), r_nl_bad.text

        r_nl_ok = _post(client, headers, "/api/v1/research-v3", {
            "action": "method", "attempt": py_att_nl,
            "method": dict(twfe, name="TWFE-NoLean-Cand", origin="agent",
                           source=py_att_nl, location=run_nolean, proof=None, proof_obligation="Residual.uniqueSlope"),
        })
        assert r_nl_ok.status_code == 200, r_nl_ok.text
        nl_cand_id = r_nl_ok.json()["id"]
        # Review must NOT auto-promote proof_status
        assert _post(client, headers, "/api/v1/research-v3",
                     {"action": "review", "id": nl_cand_id, "note": "reviewed", "proof_status": "verified"}).status_code in (409, 422)
        nl_rev_id = _post(client, headers, "/api/v1/research-v3",
                          {"action": "review", "id": nl_cand_id, "note": "仅核对来源"}).json()["id"]
        idx_nl = client.get("/api/v1/research-v3", headers=headers).json()
        nl_rev = next(m for m in idx_nl["methods"] if m["id"] == nl_rev_id)
        assert nl_rev["body"]["proof_status"] == "unverified" and nl_rev["body"]["proof_binding"] is None

        # 4. Pilot WITH Lean (lean=True) on a new batch -> valid verified binding
        batch2_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]
        req_lean = dict(batch=batch2_id, method=twfe_id, skill=skill_id, mode="pilot",
                        goal="Pilot with Lean", project="SPEC-01", seconds=45, attempts=1,
                        lean=True, tools=["Stata", "Python"], design=panel.DESIGN)
        p_lean = client.post("/api/v1/research-v3/preview", headers=headers, json=req_lean).json()
        run_lean = _post(client, headers, "/api/v1/research-v3",
                         {"action": "approve", "request": req_lean, "expected": p_lean["expected"]}).json()["id"]
        d_lean = _wait_run(client, headers, run_lean, timeout=90)
        assert d_lean["state"]["phase"] == "complete"
        assert d_lean["state"]["nodes"]["lean"]["state"] == "done"
        assert "通过" in d_lean["state"]["summary"]["proof"]
        py_att_l = next(a["id"] for a in d_lean["attempts"] if a["body"]["node"] == "Python")

        r_l_ok = _post(client, headers, "/api/v1/research-v3", {
            "action": "method", "attempt": py_att_l,
            "method": dict(twfe, name="TWFE-Lean-Verified", origin="agent",
                           source=py_att_l, location=run_lean, proof="Residual.uniqueSlope"),
        })
        assert r_l_ok.status_code == 200, r_l_ok.text
        l_cand_id = r_l_ok.json()["id"]
        idx_l = client.get("/api/v1/research-v3", headers=headers).json()
        l_cand = next(m for m in idx_l["methods"] if m["id"] == l_cand_id)
        assert l_cand["body"]["proof"] == "Residual.uniqueSlope"
        assert l_cand["body"]["proof_status"] == "verified"
        assert l_cand["body"]["proof_binding"]["plan"] == run_lean
        assert l_cand["body"]["proof_binding"]["source_file"] == "argoism/Residual.lean"
        assert l_cand["body"]["proof_evaluation"]["verified"] is True

        # 5. Mismatch revision -> cannot inherit proof, becomes needs_reevaluation when proof=None
        r_mis = _post(client, headers, "/api/v1/research-v3", {
            "action": "method", "parent": l_cand_id,
            "method": dict(l_cand["body"], origin="user", assumptions="修改前提条件",
                           proof="Residual.uniqueSlope"),
        })
        assert r_mis.status_code in (409, 422), r_mis.text

        r_reeval = _post(client, headers, "/api/v1/research-v3", {
            "action": "method", "parent": l_cand_id, "fork": True,
            "method": dict(l_cand["body"], name="TWFE-ModifiedAssump", origin="user",
                           assumptions="修改前提条件", proof=None),
        })
        assert r_reeval.status_code == 200, r_reeval.text
        idx_re = client.get("/api/v1/research-v3", headers=headers).json()
        reeval_m = next(m for m in idx_re["methods"] if m["id"] == r_reeval.json()["id"])
        assert reeval_m["body"]["proof_status"] == "needs_reevaluation"
        assert reeval_m["body"]["proof_binding"] is None

        # 6. Disabling Lean addon expires the verified binding and blocks lean=True pilot preview
        h_idx = client.get("/api/v1/harness", headers=headers).json()
        lean_addon = next(p for p in h_idx["plugins"] if p["manifest"]["id"] == "economics.lean")
        assert _post(client, headers, "/api/v1/harness", {
            "action": "plugin",
            "plugin": {"id": "economics.lean", "action": "disable", "expected": lean_addon["expected"]},
        }).status_code == 200

        idx_exp = client.get("/api/v1/research-v3", headers=headers).json()
        l_exp = next(m for m in idx_exp["methods"] if m["id"] == l_cand_id)
        assert l_exp["body"]["proof_status"] == "expired"
        assert l_exp["body"]["proof_evaluation"]["verified"] is False
        d_lean_exp = client.get(f"/api/v1/research-v3/{run_lean}", headers=headers).json()
        assert "过期" in d_lean_exp["state"]["summary"]["proof"]

        batch3_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]
        assert client.post("/api/v1/research-v3/preview", headers=headers,
                           json=dict(req_lean, batch=batch3_id)).status_code in (409, 422)

        # Re-enable addon -> restored to verified; then break ARGOISM_LEAN -> expired again
        h_idx2 = client.get("/api/v1/harness", headers=headers).json()
        lean_addon2 = next(p for p in h_idx2["plugins"] if p["manifest"]["id"] == "economics.lean")
        assert _post(client, headers, "/api/v1/harness", {
            "action": "plugin",
            "plugin": {"id": "economics.lean", "action": "enable", "expected": lean_addon2["expected"]},
        }).status_code == 200
        idx_restored = client.get("/api/v1/research-v3", headers=headers).json()
        assert next(m for m in idx_restored["methods"] if m["id"] == l_cand_id)["body"]["proof_status"] == "verified"

        monkeypatch.setenv("ARGOISM_LEAN", str(tmp_path / "missing-lean.exe"))
        idx_missing_lean = client.get("/api/v1/research-v3", headers=headers).json()
        assert next(m for m in idx_missing_lean["methods"] if m["id"] == l_cand_id)["body"]["proof_status"] == "expired"


def test_r1b_3_skill_install_order_and_identity(tmp_path):
    # Reverse order: local Skill first -> Stata for Economists second
    with _init_space(tmp_path, "r1b3_rev") as (inst, app, client, headers, owner_id):
        v1_raw = json.loads((EXAMPLES / "local-panel-skill-v1.json").read_text("utf8"))
        v2_raw = json.loads((EXAMPLES / "local-panel-skill-v2.json").read_text("utf8"))

        p_v1 = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                           json={"filename": "local-panel-skill-v1.json", "content": json.dumps(v1_raw)}).json()
        assert p_v1["valid"] and p_v1["category"] == "skill"
        r_v1 = _post(client, headers, "/api/v1/research-v3", p_v1["action_payload"]["body"])
        assert r_v1.status_code == 200, r_v1.text
        v1_id = r_v1.json()["id"]

        # Installing preset Stata for Economists MUST succeed even after another local Skill is installed!
        r_inst = _post(client, headers, "/api/v1/research-v3", {"action": "install"})
        assert r_inst.status_code == 200, r_inst.text

        idx = client.get("/api/v1/research-v3", headers=headers).json()
        skill_heads = [s for s in idx["skills"] if not any(o["previous"] == s["id"] for o in idx["skills"])]
        method_heads = [m for m in idx["methods"] if not any(o["previous"] == m["id"] for o in idx["methods"])]
        assert len(skill_heads) == 2
        assert len(method_heads) == 1  # exactly one builtin TWFE

        # Duplicate install of upstream must return 409 and NOT duplicate TWFE method
        r_dup = _post(client, headers, "/api/v1/research-v3", {"action": "install"})
        assert r_dup.status_code == 409, r_dup.text
        idx_dup = client.get("/api/v1/research-v3", headers=headers).json()
        assert len([m for m in idx_dup["methods"] if not any(o["previous"] == m["id"] for o in idx_dup["methods"])]) == 1

        # Spoofing upstream URL in local Skill JSON must be rejected
        spoof = dict(v1_raw, source=assets.UPSTREAM)
        p_spoof = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                              json={"filename": "spoof.json", "content": json.dumps(spoof)}).json()
        assert p_spoof["valid"] is False

        # Updating local Skill even if display name changes MUST target the same stream by stable source/package_id
        v2_renamed = dict(v2_raw, name="A0 面板核对工作流 · 改名测试")
        p_v2 = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                           json={"filename": "local-panel-skill-v2.json", "content": json.dumps(v2_renamed)}).json()
        assert p_v2["valid"] and p_v2["update_target"]["id"] == v1_id
        assert any(c["field"] == "checks" and "zero_variance_guard" in c["summary"] for c in p_v2["update_target"]["summary"])
        r_v2 = _post(client, headers, "/api/v1/research-v3", p_v2["action_payload"]["body"])
        assert r_v2.status_code == 200, r_v2.text
        v2_id = r_v2.json()["id"]

        # Toggle & rollback local Skill independently without touching Stata for Economists
        r_tog = _post(client, headers, "/api/v1/research-v3", {"action": "toggle", "id": v2_id})
        assert r_tog.status_code == 200
        tog_id = r_tog.json()["id"]
        assert _post(client, headers, "/api/v1/research-v3", {"action": "rollback", "id": tog_id, "version": v1_id}).status_code == 200
        idx_after = client.get("/api/v1/research-v3", headers=headers).json()
        heads_after = [s for s in idx_after["skills"] if not any(o["previous"] == s["id"] for o in idx_after["skills"])]
        assert len(heads_after) == 2
        upstream_head = next(s for s in heads_after if s["body"]["source"] == assets.UPSTREAM)
        local_head = next(s for s in heads_after if s["body"]["source"] == v1_raw["source"])
        assert upstream_head["body"]["enabled"] is True and local_head["body"]["version"] == "1.0"

    # Standard order: Stata for Economists first -> local Skill second
    with _init_space(tmp_path, "r1b3_std") as (inst, app, client, headers, owner_id):
        assert _post(client, headers, "/api/v1/research-v3", {"action": "install"}).status_code == 200
        p_v1 = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                           json={"filename": "local-panel-skill-v1.json",
                                 "content": (EXAMPLES / "local-panel-skill-v1.json").read_text("utf8")}).json()
        assert _post(client, headers, "/api/v1/research-v3", p_v1["action_payload"]["body"]).status_code == 200
        idx = client.get("/api/v1/research-v3", headers=headers).json()
        heads_std = [s for s in idx["skills"] if not any(o["previous"] == s["id"] for o in idx["skills"])]
        assert len(heads_std) == 2
