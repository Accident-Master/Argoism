"""Targeted R1c regression suite: unified frozen spec-program binding across preview, delayed submit & retry."""
from contextlib import contextmanager
import time
import pytest
from fastapi.testclient import TestClient

from argoism.api import create_app
from argoism.core import digest, now, sha
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from argoism import research_assets as assets, research_flow as flow
from sdk.research import credential


@contextmanager
def _init_space(tmp_path, name="r1c"):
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


def _wait_run(client, headers, run_id, *, stop_on_fail=False, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        d = client.get(f"/api/v1/research-v3/{run_id}", headers=headers).json()
        phase = d["state"]["phase"]
        node_state = (d["state"]["nodes"].get("Python") or {}).get("state")
        if phase != "active" or (stop_on_fail and node_state == "failed"):
            return d
        time.sleep(0.15)
    raise AssertionError(f"Run {run_id} timed out")


def test_r1c_unified_program_consistency_across_owner_and_delegate(tmp_path):
    with _init_space(tmp_path, "r1c-main") as (inst, app, client, headers, owner_id):
        assert _post(client, headers, "/api/v1/research-v3", {"action": "install"}).status_code == 200
        batch_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]

        sen_design = dict(
            sample="两变量非缺失且横坐标不等的所有无序对",
            estimator="Sen slope",
            outcome="TFP_LP",
            assumptions="仅描述，不作独立同分布推断",
        )
        old_tfp_prog = (
            "import csv, itertools, json, statistics\n"
            "with open('../input.csv', encoding='utf8') as f:\n"
            "    rows=[(float(z['ln数字化转型']),float(z['TFP_LP'])) for z in csv.DictReader(f) if z['TFP_LP'] and z['ln数字化转型']]\n"
            "v=[(d-b)/(c-a) for (a,b),(c,d) in itertools.combinations(rows,2) if c!=a]\n"
            "print(json.dumps(dict(pairs=len(v), slope=statistics.median(v))))\n"
        )
        correct_size_prog = old_tfp_prog.replace("TFP_LP", "size")
        correct_2019_prog = (
            "import csv, itertools, json, statistics\n"
            "with open('../input.csv', encoding='utf8') as f:\n"
            "    rows=[(float(z['ln数字化转型']),float(z['TFP_LP'])) for z in csv.DictReader(f) if int(z['year'])>=2019 and z['TFP_LP'] and z['ln数字化转型']]\n"
            "v=[(d-b)/(c-a) for (a,b),(c,d) in itertools.combinations(rows,2) if c!=a]\n"
            "print(json.dumps(dict(pairs=len(v), slope=statistics.median(v))))\n"
        )

        # Register & review Sen method (TFP_LP)
        sen_method = dict(
            name="Sen · 成对斜率中位数",
            origin="user",
            author="A0 测试",
            source="A0 synthetic",
            location="SPEC-01",
            license="A0",
            estimand="两变量成对斜率中位数",
            assumptions=sen_design["assumptions"],
            theory="非参数稳健斜率位置估计",
            literature="Sen (1968)",
            reason="验证各提交路径一致性",
            counterexample="横坐标零变异不可估计",
            design=sen_design,
            implementations={"Python": old_tfp_prog},
            diagnostics=[],
            proof=None,
        )
        m_id = _post(client, headers, "/api/v1/research-v3", {"action": "method", "method": sen_method}).json()["id"]
        rev_id = _post(client, headers, "/api/v1/research-v3", {"action": "review", "id": m_id, "note": "A0 审阅"}).json()["id"]

        # 1. Exact same-spec reuse still works cleanly
        req_same = dict(batch=batch_id, method=rev_id, skill=None, mode="explore",
                        goal="同规格复用 Sen", project="SPEC-01", seconds=30, attempts=2,
                        lean=False, tools=["Python"], design=sen_design)
        p_same = client.post("/api/v1/research-v3/preview", headers=headers, json=req_same)
        assert p_same.status_code == 200 and p_same.json()["plan"]["method_binding"] == "reused"
        r_same = _post(client, headers, "/api/v1/research-v3",
                       {"action": "approve", "request": req_same, "expected": p_same.json()["expected"]}).json()["id"]
        d_same = _wait_run(client, headers, r_same)
        assert d_same["results"]["Python"]["payload"]["pairs"] == 35778
        assert abs(d_same["results"]["Python"]["payload"]["slope"] - (-0.18976561652107407)) < 1e-12

        # 2. Direct submission of old program in preview when outcome='size' -> rejected (409)
        size_design = dict(sen_design, outcome="size")
        runs_before = len(client.get("/api/v1/research-v3", headers=headers).json()["runs"])
        r_prev_bad = client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
            req_same, design=size_design, binding="derived", programs={"Python": old_tfp_prog}
        ))
        assert r_prev_bad.status_code == 409, r_prev_bad.text
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == runs_before

        # 3. Delayed submission after approval (Owner & Delegate) -> old program rejected without budget/attempt mutation; correct succeeds
        for actor_kind in ("owner", "delegate"):
            tok, dig = credential() if actor_kind == "delegate" else (None, None)
            sub_headers = {"Authorization": f"Bearer {tok}"} if tok else headers
            req_late = dict(batch=batch_id, method=rev_id, skill=None, mode="explore",
                            goal=f"批准后补交 ({actor_kind})", project="SPEC-01", seconds=30, attempts=2,
                            lean=False, tools=["Python"], design=size_design, binding="derived",
                            programs={"Python": ""}, **({"delegate": dig} if dig else {}))
            p_late = client.post("/api/v1/research-v3/preview", headers=headers, json=req_late)
            assert p_late.status_code == 200 and p_late.json()["plan"]["method_binding"] == "derived", p_late.text
            rid = _post(client, headers, "/api/v1/research-v3",
                        {"action": "approve", "request": req_late, "expected": p_late.json()["expected"]}).json()["id"]

            # Submit old TFP_LP program (exact and trailing-newline trimmed variants) -> MUST reject!
            for bad_src in (old_tfp_prog, old_tfp_prog.strip()):
                r_bad_sub = _post(client, sub_headers, "/api/v1/research-v3", {
                    "action": "submit", "run": rid, "node": "Python",
                    "design": size_design, "parent": None, "source": bad_src,
                })
                assert r_bad_sub.status_code == 409, (actor_kind, r_bad_sub.text)
                snap = client.get(f"/api/v1/research-v3/{rid}", headers=headers).json()
                assert snap["state"]["nodes"]["Python"]["state"] == "external"
                assert snap["state"]["nodes"]["Python"]["attempt"] == 0
                assert len(snap["attempts"]) == 0

            # Now submit genuinely rewritten size program -> succeeds with exact size slope!
            r_good_sub = _post(client, sub_headers, "/api/v1/research-v3", {
                "action": "submit", "run": rid, "node": "Python",
                "design": size_design, "parent": None, "source": correct_size_prog,
            })
            assert r_good_sub.status_code == 200, r_good_sub.text
            d_done = _wait_run(client, headers, rid)
            assert d_done["state"]["phase"] == "complete"
            assert d_done["results"]["Python"]["payload"]["pairs"] == 35778
            assert abs(d_done["results"]["Python"]["payload"]["slope"] - (-0.10872370954645237)) < 1e-12
            assert "自主程序 · 未核验" in d_done["state"]["summary"]["contract"]

        # 4. Retry after failure (Owner & Delegate) -> old program rejected, failure & budget preserved; correct succeeds
        for actor_kind in ("owner", "delegate"):
            tok, dig = credential() if actor_kind == "delegate" else (None, None)
            sub_headers = {"Authorization": f"Bearer {tok}"} if tok else headers
            req_retry = dict(batch=batch_id, method=rev_id, skill=None, mode="explore",
                             goal=f"失败后重试 ({actor_kind})", project="SPEC-01", seconds=30, attempts=2,
                             lean=False, tools=["Python"], design=size_design, binding="derived",
                             programs={"Python": 'raise ValueError("A0 test")'}, **({"delegate": dig} if dig else {}))
            p_retry = client.post("/api/v1/research-v3/preview", headers=headers, json=req_retry)
            assert p_retry.status_code == 200, p_retry.text
            rid = _post(client, headers, "/api/v1/research-v3",
                        {"action": "approve", "request": req_retry, "expected": p_retry.json()["expected"]}).json()["id"]
            d_fail = _wait_run(client, headers, rid, stop_on_fail=True)
            failed_att = d_fail["state"]["nodes"]["Python"]["latest"]
            failed_err = d_fail["state"]["nodes"]["Python"]["error"]
            assert d_fail["state"]["nodes"]["Python"]["state"] == "failed"
            assert d_fail["state"]["nodes"]["Python"]["attempt"] == 1
            assert len(d_fail["attempts"]) == 1

            r_bad_retry = _post(client, sub_headers, "/api/v1/research-v3", {
                "action": "submit", "run": rid, "node": "Python",
                "design": size_design, "parent": failed_att, "source": old_tfp_prog,
            })
            assert r_bad_retry.status_code == 409, (actor_kind, r_bad_retry.text)
            snap = client.get(f"/api/v1/research-v3/{rid}", headers=headers).json()
            assert snap["state"]["nodes"]["Python"]["state"] == "failed"
            assert snap["state"]["nodes"]["Python"]["attempt"] == 1
            assert snap["state"]["nodes"]["Python"]["error"] == failed_err
            assert len(snap["attempts"]) == 1

            r_good_retry = _post(client, sub_headers, "/api/v1/research-v3", {
                "action": "submit", "run": rid, "node": "Python",
                "design": size_design, "parent": failed_att, "source": correct_size_prog,
            })
            assert r_good_retry.status_code == 200, r_good_retry.text
            d_done = _wait_run(client, headers, rid)
            assert d_done["state"]["phase"] == "complete"
            assert len(d_done["attempts"]) == 2
            assert d_done["results"]["Python"]["payload"]["pairs"] == 35778
            assert abs(d_done["results"]["Python"]["payload"]["slope"] - (-0.10872370954645237)) < 1e-12

        # 5. Sample change (year >= 2019) rejects incompatible old all-years program on delayed submit, accepts 2019+ rewrite
        yr_design = dict(sen_design, sample="year >= 2019")
        req_yr = dict(batch=batch_id, method=rev_id, skill=None, mode="explore",
                      goal="样本变更后补交", project="SPEC-01", seconds=30, attempts=2,
                      lean=False, tools=["Python"], design=yr_design, binding="derived", programs={"Python": ""})
        p_yr = client.post("/api/v1/research-v3/preview", headers=headers, json=req_yr)
        assert p_yr.status_code == 200
        rid_yr = _post(client, headers, "/api/v1/research-v3",
                       {"action": "approve", "request": req_yr, "expected": p_yr.json()["expected"]}).json()["id"]
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": rid_yr, "node": "Python",
            "design": yr_design, "parent": None, "source": old_tfp_prog,
        }).status_code == 409
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": rid_yr, "node": "Python",
            "design": yr_design, "parent": None, "source": correct_2019_prog,
        }).status_code == 200
        d_yr = _wait_run(client, headers, rid_yr)
        assert d_yr["results"]["Python"]["payload"]["pairs"] == 2556
        assert abs(d_yr["results"]["Python"]["payload"]["slope"] - (-0.7173811702546431)) < 1e-12


def test_r1c_parent_deferred_program_and_frozen_method_version(tmp_path):
    with _init_space(tmp_path, "r1c-parent") as (inst, app, client, headers, owner_id):
        batch_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]
        base_design = dict(
            sample="全部非缺失观测",
            estimator="Sen slope",
            outcome="TFP_LP",
            assumptions="描述性斜率",
        )
        old_tfp_prog = (
            "import csv, itertools, json, statistics\n"
            "with open('../input.csv', encoding='utf8') as f:\n"
            "    rows=[(float(z['ln数字化转型']),float(z['TFP_LP'])) for z in csv.DictReader(f) if z['TFP_LP'] and z['ln数字化转型']]\n"
            "v=[(d-b)/(c-a) for (a,b),(c,d) in itertools.combinations(rows,2) if c!=a]\n"
            "print(json.dumps(dict(pairs=len(v), slope=statistics.median(v))))\n"
        )
        correct_size_prog = old_tfp_prog.replace("TFP_LP", "size")

        # 1. Parent run WITHOUT preset method and WITHOUT initial program (deferred submit)
        req_parent = dict(batch=batch_id, method=None, skill=None, mode="explore",
                          goal="无预置程序父研究", project="SPEC-01", seconds=30, attempts=2,
                          lean=False, tools=["Python"], design=base_design, programs={"Python": ""})
        p_par = client.post("/api/v1/research-v3/preview", headers=headers, json=req_parent)
        assert p_par.status_code == 200
        parent_id = _post(client, headers, "/api/v1/research-v3",
                          {"action": "approve", "request": req_parent, "expected": p_par.json()["expected"]}).json()["id"]

        # Child derived from parent BEFORE parent submits its program (size outcome)
        child_design = dict(base_design, outcome="size")
        req_child = dict(batch=batch_id, method=None, skill=None, mode="explore",
                         goal="父研究补交前已批准的子研究", project="SPEC-01", seconds=30, attempts=2,
                         lean=False, tools=["Python"], design=child_design, parent=parent_id,
                         binding="derived", programs={"Python": ""})
        p_ch = client.post("/api/v1/research-v3/preview", headers=headers, json=req_child)
        assert p_ch.status_code == 200
        child_id = _post(client, headers, "/api/v1/research-v3",
                         {"action": "approve", "request": req_child, "expected": p_ch.json()["expected"]}).json()["id"]

        # Now parent receives delayed submit with TFP_LP program
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": parent_id, "node": "Python",
            "design": base_design, "parent": None, "source": old_tfp_prog,
        }).status_code == 200
        _wait_run(client, headers, parent_id)

        # Child now tries to submit parent's TFP_LP program -> MUST be rejected (409), budget/attempts untouched!
        r_child_bad = _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": child_id, "node": "Python",
            "design": child_design, "parent": None, "source": old_tfp_prog,
        })
        assert r_child_bad.status_code == 409, r_child_bad.text
        c_snap = client.get(f"/api/v1/research-v3/{child_id}", headers=headers).json()
        assert c_snap["state"]["nodes"]["Python"]["attempt"] == 0 and len(c_snap["attempts"]) == 0

        # Child submits correct size program -> succeeds with -0.10872370954645237
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": child_id, "node": "Python",
            "design": child_design, "parent": None, "source": correct_size_prog,
        }).status_code == 200
        d_child = _wait_run(client, headers, child_id)
        assert d_child["results"]["Python"]["payload"]["pairs"] == 35778
        assert abs(d_child["results"]["Python"]["payload"]["slope"] - (-0.10872370954645237)) < 1e-12

        # 2. Historical run uses frozen method reference even after method stream is revised to V2
        m_v1 = dict(
            name="Sen 版本冻结合同", origin="user", author="A0", source="A0", location="L1",
            license="A0", estimand="Sen", assumptions=base_design["assumptions"],
            theory="非参数斜率", literature="Sen (1968)", reason="V1", counterexample="零变异",
            design=base_design, implementations={"Python": old_tfp_prog}, diagnostics=[], proof=None,
        )
        v1_id = _post(client, headers, "/api/v1/research-v3", {"action": "method", "method": m_v1}).json()["id"]
        v1_rev = _post(client, headers, "/api/v1/research-v3", {"action": "review", "id": v1_id, "note": "V1"}).json()["id"]

        req_hist = dict(batch=batch_id, method=v1_rev, skill=None, mode="explore",
                        goal="锁定 V1 的派生研究", project="SPEC-01", seconds=30, attempts=2,
                        lean=False, tools=["Python"], design=child_design, binding="derived", programs={"Python": ""})
        p_hist = client.post("/api/v1/research-v3/preview", headers=headers, json=req_hist)
        hist_run_id = _post(client, headers, "/api/v1/research-v3",
                            {"action": "approve", "request": req_hist, "expected": p_hist.json()["expected"]}).json()["id"]

        # Revise method stream to V2 with a different program
        v2_id = _post(client, headers, "/api/v1/research-v3", {
            "action": "method", "parent": v1_rev,
            "method": dict(m_v1, reason="V2", implementations={"Python": "import json; print(json.dumps({'pairs':1,'slope':0}))"}),
        }).json()["id"]
        _post(client, headers, "/api/v1/research-v3", {"action": "review", "id": v2_id, "note": "V2"}).raise_for_status()

        # Submit V1's old_tfp_prog to hist_run_id -> MUST STILL BE REJECTED against frozen V1 reference!
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": hist_run_id, "node": "Python",
            "design": child_design, "parent": None, "source": old_tfp_prog,
        }).status_code == 409

        # Also check fallback when a legacy PLAN record lacks frozen_binding
        with app.state.ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            p_cur, _ = flow.load(s, hist_run_id)
            legacy_plan = dict(p_cur)
            legacy_plan.pop("frozen_binding", None)
            fb = flow._fallback_binding_for_plan(s, legacy_plan)
            assert sha(old_tfp_prog.encode()) in fb["method_impl_digests"]["Python"]


@pytest.mark.parametrize("eol", ["\r\n", "\r", "\n"])
def test_r1c_line_ending_variants_blocked_without_relaxing_reused(tmp_path, eol):
    with _init_space(tmp_path, f"r1c-eol-{repr(eol).strip(chr(39))}") as (inst, app, client, headers, owner_id):
        batch_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]
        sen_design = dict(sample="全部非缺失观测", estimator="Sen slope", outcome="TFP_LP", assumptions="描述性斜率")
        old_lf = (
            "import csv, itertools, json, statistics\n"
            "with open('../input.csv', encoding='utf8') as f:\n"
            "    rows=[(float(z['ln数字化转型']),float(z['TFP_LP'])) for z in csv.DictReader(f) if z['TFP_LP'] and z['ln数字化转型']]\n"
            "v=[(d-b)/(c-a) for (a,b),(c,d) in itertools.combinations(rows,2) if c!=a]\n"
            "print(json.dumps(dict(pairs=len(v), slope=statistics.median(v))))\n"
        )
        old_eol = old_lf.replace("\n", eol)
        size_lf = old_lf.replace("TFP_LP", "size")
        size_eol = size_lf.replace("\n", eol)
        sen_method = dict(
            name="Sen EOL 基线", origin="user", author="A0", source="A0", location="SPEC-01", license="A0",
            estimand="Sen", assumptions=sen_design["assumptions"], theory="Sen", literature="Sen (1968)",
            reason="EOL 校验", counterexample="零变异", design=sen_design, implementations={"Python": old_lf},
            diagnostics=[], proof=None,
        )
        m_id = _post(client, headers, "/api/v1/research-v3", {"action": "method", "method": sen_method}).json()["id"]
        rev_id = _post(client, headers, "/api/v1/research-v3", {"action": "review", "id": m_id, "note": "A0"}).json()["id"]

        # Reused baseline must preserve exact byte comparison (strict reused check & raw hash preserved)
        req_same = dict(batch=batch_id, method=rev_id, skill=None, mode="explore",
                        goal="精确复用", project="SPEC-01", seconds=30, attempts=2, lean=False,
                        tools=["Python"], design=sen_design)
        p_same = client.post("/api/v1/research-v3/preview", headers=headers, json=req_same)
        assert p_same.status_code == 200
        assert p_same.json()["plan"]["program_digests"]["Python"] == sha(old_lf.encode())
        r_same = _post(client, headers, "/api/v1/research-v3",
                       {"action": "approve", "request": req_same, "expected": p_same.json()["expected"]}).json()["id"]
        d_same = _wait_run(client, headers, r_same)
        assert d_same["results"]["Python"]["payload"]["pairs"] == 35778
        assert abs(d_same["results"]["Python"]["payload"]["slope"] - (-0.18976561652107407)) < 1e-12
        if eol != "\n":
            r_reused_eol = client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
                req_same, binding="reused", programs={"Python": old_eol}
            ))
            assert r_reused_eol.status_code == 409

        size_design = dict(sen_design, outcome="size")
        # 1. Preview & approve re-check reject old program under CRLF/CR/LF
        assert client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
            req_same, design=size_design, binding="derived", programs={"Python": old_eol}
        )).status_code == 409
        p_valid = client.post("/api/v1/research-v3/preview", headers=headers, json=dict(
            req_same, design=size_design, binding="derived", programs={"Python": size_eol}
        ))
        assert p_valid.status_code == 200
        assert p_valid.json()["plan"]["program_digests"]["Python"] == sha(size_eol.encode())
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "approve",
            "request": dict(req_same, design=size_design, binding="derived", programs={"Python": old_eol}),
            "expected": p_valid.json()["expected"],
        }).status_code == 409

        # 2. Owner & Delegate delayed submit + failed retry reject old_eol, accept size_eol with exact result
        for actor_kind in ("owner", "delegate"):
            tok, dig = credential() if actor_kind == "delegate" else (None, None)
            sub_headers = {"Authorization": f"Bearer {tok}"} if tok else headers
            req_late = dict(batch=batch_id, method=rev_id, skill=None, mode="explore",
                            goal=f"EOL 延后 ({actor_kind})", project="SPEC-01", seconds=30, attempts=2,
                            lean=False, tools=["Python"], design=size_design, binding="derived",
                            programs={"Python": ""}, **({"delegate": dig} if dig else {}))
            p_late = client.post("/api/v1/research-v3/preview", headers=headers, json=req_late).json()
            rid = _post(client, headers, "/api/v1/research-v3",
                        {"action": "approve", "request": req_late, "expected": p_late["expected"]}).json()["id"]
            bad1 = _post(client, sub_headers, "/api/v1/research-v3", {
                "action": "submit", "run": rid, "node": "Python", "design": size_design, "parent": None, "source": old_eol,
            })
            assert bad1.status_code == 409
            snap0 = client.get(f"/api/v1/research-v3/{rid}", headers=headers).json()
            assert snap0["state"]["phase"] == "active" and snap0["state"]["nodes"]["Python"]["attempt"] == 0 and len(snap0["attempts"]) == 0

            # Trigger controlled failure once, verify failed retry blocks old_eol without consuming remaining attempt
            fail_src = "raise RuntimeError('A0_EOL_RETRY')"
            assert _post(client, sub_headers, "/api/v1/research-v3", {
                "action": "submit", "run": rid, "node": "Python", "design": size_design, "parent": None, "source": fail_src,
            }).status_code == 200
            snap_fail = _wait_run(client, headers, rid, stop_on_fail=True)
            failed_att = snap_fail["state"]["nodes"]["Python"]["latest"]
            bad2 = _post(client, sub_headers, "/api/v1/research-v3", {
                "action": "submit", "run": rid, "node": "Python", "design": size_design, "parent": failed_att, "source": old_eol,
            })
            assert bad2.status_code == 409
            snap1 = client.get(f"/api/v1/research-v3/{rid}", headers=headers).json()
            assert snap1["state"]["nodes"]["Python"]["attempt"] == 1 and len(snap1["attempts"]) == 1

            assert _post(client, sub_headers, "/api/v1/research-v3", {
                "action": "submit", "run": rid, "node": "Python", "design": size_design, "parent": failed_att, "source": size_eol,
            }).status_code == 200
            done = _wait_run(client, headers, rid)
            assert done["state"]["phase"] == "complete"
            assert done["results"]["Python"]["payload"]["pairs"] == 35778
            assert abs(done["results"]["Python"]["payload"]["slope"] - (-0.10872370954645237)) < 1e-12

        # 3. Derived from parent run with deferred source also folds EOL on parent_source_digests
        req_par = dict(batch=batch_id, method=None, skill=None, mode="explore",
                       goal="EOL 父研究", project="SPEC-01", seconds=30, attempts=2, lean=False,
                       tools=["Python"], design=sen_design, programs={"Python": ""})
        p_par = client.post("/api/v1/research-v3/preview", headers=headers, json=req_par).json()
        par_id = _post(client, headers, "/api/v1/research-v3",
                       {"action": "approve", "request": req_par, "expected": p_par["expected"]}).json()["id"]
        req_ch = dict(req_par, goal="EOL 子研究", design=size_design, parent=par_id, binding="derived")
        p_ch = client.post("/api/v1/research-v3/preview", headers=headers, json=req_ch).json()
        ch_id = _post(client, headers, "/api/v1/research-v3",
                      {"action": "approve", "request": req_ch, "expected": p_ch["expected"]}).json()["id"]
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": par_id, "node": "Python", "design": sen_design, "parent": None, "source": old_lf,
        }).status_code == 200
        _wait_run(client, headers, par_id)
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": ch_id, "node": "Python", "design": size_design, "parent": None, "source": old_eol,
        }).status_code == 409


def test_r1c_historical_frozen_binding_folds_eol_without_reading_latest_head(tmp_path):
    with _init_space(tmp_path, "r1c-hist-eol") as (inst, app, client, headers, owner_id):
        batch_id = _post(client, headers, "/api/v1/research-v3/import", {}).json()["id"]
        base_design = dict(sample="全部观测", estimator="Sen", outcome="TFP_LP", assumptions="描述")
        v1_crlf = "import json\r\nprint(json.dumps({'v': 1}))\r\n"
        v1_lf = v1_crlf.replace("\r\n", "\n")
        assert flow._src_digests("  x=1\n") != flow._src_digests("x=1\n")

        m_v1 = dict(
            name="历史 CRLF 冻结方法", origin="user", author="A0", source="A0", location="L1",
            license="A0", estimand="Sen", assumptions=base_design["assumptions"], theory="Sen",
            literature="Sen (1968)", reason="V1", counterexample="无", design=base_design,
            implementations={"Python": v1_crlf}, diagnostics=[], proof=None,
        )
        m1_id = _post(client, headers, "/api/v1/research-v3", {"action": "method", "method": m_v1}).json()["id"]
        m1_rev = _post(client, headers, "/api/v1/research-v3", {"action": "review", "id": m1_id, "note": "V1"}).json()["id"]
        m2_id = _post(client, headers, "/api/v1/research-v3", {
            "action": "method", "parent": m1_rev,
            "method": dict(m_v1, reason="V2", implementations={"Python": "import json\nprint(json.dumps({'v': 2}))\n"}),
        }).json()["id"]
        _post(client, headers, "/api/v1/research-v3", {"action": "review", "id": m2_id, "note": "V2"}).raise_for_status()

        # Simulate pre-fix DB plan frozen against V1 where stored method_impl_digests only had raw CRLF sha
        with app.state.ledger.connection() as sql:
            s = Records(sql, actor_for(sql, owner_id))
            stale_ctx = dict(
                method_id=m1_rev,
                method_diffs=["因变量"],
                method_impl_digests={"Python": [sha(v1_crlf.encode())]},
                parent_id=None,
                parent_diffs=[],
                parent_source_digests={},
            )
            with pytest.raises(Exception) as exc_info:
                flow.validate_program_consistency(stale_ctx, "Python", v1_lf, s=s)
            assert "禁止提交" in str(exc_info.value)
