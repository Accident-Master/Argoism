"""Targeted R1 verification suite: R1-1..R1-5 contracts, real rule consumption, standalone runtime & preview."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import pytest
from fastapi.testclient import TestClient

from argoism.api import create_app
from argoism.core import Ledger, Problem, digest, now, sha
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from argoism import (
    harness_assets as h_assets,
    research_assets as assets,
    research_flow as flow,
    research_panel as panel,
    research_runtime as rt,
    research_v3 as v3,
)
from sdk.research import runtime_package


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "extensions"
SDK_DIR = Path(__file__).resolve().parents[1] / "sdk"


@contextmanager
def _init_space(tmp_path):
    inst = tmp_path / "inst"
    app = create_app(inst)
    with TestClient(app) as client:
        r = client.post("/api/v1/spaces/init", headers={"Idempotency-Key": "init-1"}, json={"space_name": "A0-Test"})
        assert r.status_code == 200, r.text
        owner_id = r.json()["owner_id"]
        owner_token = (inst / "owner.token").read_text("ascii").strip()
        headers = {"Authorization": f"Bearer {owner_token}"}
        yield inst, app, client, headers, owner_id


def _post(client, headers, path, body, key=None):
    return client.post(path, headers={**headers, "Idempotency-Key": key or digest(body) + str(now())}, json=body)


def test_r1_1_sen_method_semantic_isolation_and_reuse(tmp_path):
    with _init_space(tmp_path) as (inst, app, client, headers, owner_id):
        ledger = app.state.ledger
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            twfe_rec = assets.modify(s, {"action": "install"})
            skill_rec = s.heads(assets.SKILL)[0]
            raw = panel.synthetic().encode()
            batch = s.append(assets.INPUT, dict(dataset_id="d1", snapshot_id="s1", manifest_hash=digest({"m": 1}),
                                                expires=now(3600), columns=panel.FIELDS, scope="import.synthetic"))
            sen_design = dict(sample="两变量非缺失且横坐标不等的所有无序对", estimator="Sen slope",
                              outcome="TFP_LP", assumptions="仅描述，不作独立同分布推断")
            sen_prog = "import json\nprint(json.dumps({'pairs': 35778, 'slope': -0.18976561652107407}))\n"
            plan_body = dict(protocol=3, pilot=False, goal="探索 Sen 斜率", batch=batch["id"],
                             spec=dict(binding=batch["body"], environment={}), input=sha(raw),
                             design=sen_design, method=twfe_rec["id"], method_binding="inspiration_only",
                             assumptions=sen_design["assumptions"], skill=skill_rec["id"], checks=[],
                             skill_rules=[], tools={"Python": rt.DEFAULTS["Python"]}, programs={"Python": sen_prog},
                             code=flow.code(), capability="program.explore.v1", principal=None,
                             limits=dict(seconds=30, attempts=2, verification=0, proofSeconds=0),
                             proof=None, synthetic=True, columns=panel.FIELDS, destination="local",
                             min_clusters=30, external=False, parent=None, seen=[])
            plan_id = s.append(assets.PLAN, plan_body)["id"]
            s.append(assets.STATE, dict(phase="complete", principal=None, nodes={}, attempts=[], events=[], expires=now(3600)),
                     plan_id, None)
            attempt = s.append(assets.ATTEMPT, dict(
                plan=plan_id, node="Python",
                job=dict(id="job1", source=sen_prog, author="delegate-1"),
                result=dict(success=True, program=sha(sen_prog.encode()), receipt=digest({"pairs": 35778}),
                            payload=dict(pairs=35778, slope=-0.18976561652107407))
            ))

            base_sen = dict(
                name="Sen · 成对斜率中位数", origin="agent", author="本机受托客户端",
                source=attempt["id"], location=plan_id, license="本地合成探索",
                estimand="两变量成对斜率中位数", assumptions=sen_design["assumptions"],
                theory="非参数稳健斜率位置估计", literature="Sen (1968) 方法注记",
                reason="跨研究复用", counterexample="横坐标零变异时不可估计",
                diagnostics=[], proof=None
            )
            for bad in (
                dict(proof="Residual.uniqueSlope"),
                dict(theory=twfe_rec["body"]["theory"]),
                dict(literature=twfe_rec["body"]["literature"]),
                dict(diagnostics=["within_ss", "cluster"]),
                dict(assumptions=twfe_rec["body"]["assumptions"]),
            ):
                with pytest.raises(Problem):
                    assets.modify(s, dict(action="method", attempt=attempt["id"], method=dict(base_sen, **bad)))

            saved = assets.modify(s, dict(action="method", attempt=attempt["id"], method=base_sen))
            sb = saved["body"]
            assert sb["proof"] is None and sb["proof_status"] == "none"
            assert sb["diagnostics"] == []
            assert sb["design"] == sen_design
            assert sb["inspiration"]["method_id"] == twfe_rec["id"]

            rev = assets.modify(s, dict(action="review", id=saved["id"], note="仅核对来源与复用",
                                        review_scope="仅来源与可复用程序，不含 Lean 证明"))
            assert rev["body"]["status"] == "reviewed"
            assert rev["body"]["proof"] is None
            assert "不含 Lean 证明" in rev["body"]["review_scope"]

            with pytest.raises(Problem):
                assets.modify(s, dict(action="method", parent=twfe_rec["id"],
                                      method=dict(twfe_rec["body"], origin="user", assumptions="放宽独立性",
                                                  proof="Residual.uniqueSlope")))

            legacy = s.append(assets.METHOD, dict(base_sen, origin="agent", proof="Residual.uniqueSlope"))
            ann_legacy = assets.annotate_method(legacy, current=False)
            assert ann_legacy["_read_only"] is True
            assert "历史误配提示" in ann_legacy["_scope_notice"]

            iso = flow.conclusion(plan_body, {"Python": {"payload": {"pairs": 0}}})
            assert "隔离" in iso["contract"] and not iso["accepted"]

            # Real execution of Sen on zero-variation X input fails cleanly without claiming success
            zero_x_lines = [panel.FIELDS]
            for line in panel.synthetic().splitlines()[1:]:
                cols = line.split(",")
                cols[3] = "1.0"
                zero_x_lines.append(cols)
            zero_raw = "\n".join(",".join(r) for r in zero_x_lines).encode()
            sen_real_prog = (
                "import csv, itertools, json, statistics\n"
                "with open('../input.csv', encoding='utf8') as f:\n"
                "    rows=[(float(z['ln数字化转型']),float(z['TFP_LP'])) for z in csv.DictReader(f) if z['TFP_LP'] and z['ln数字化转型']]\n"
                "v=[(d-b)/(c-a) for (a,b),(c,d) in itertools.combinations(rows,2) if c!=a]\n"
                "print(json.dumps(dict(pairs=len(v), slope=statistics.median(v))))\n"
            )
            m_py = rt.DEFAULTS["Python"]
            z_job = dict(id="j-zero", seconds=15, pilot=False, manifest=m_py,
                         environment=rt.environment(ledger, m_py), input=sha(zero_raw), source=sen_real_prog)
            z_res = rt.execute(ledger, z_job, zero_raw, lambda: "running")
            assert z_res["success"] is False and "StatisticsError" in z_res.get("diagnosis", "")


def test_r1_2_skill_rule_consumption_and_local_versions(tmp_path):
    with _init_space(tmp_path) as (inst, app, client, headers, owner_id):
        up = assets.upstream()
        rule_ids = [r["id"] for r in up["rules"]]
        assert "log-verification-protocol:no-log-no-claim" in rule_ids

        plan_pilot = dict(pilot=True, design=panel.DESIGN, tools={"Stata": rt.DEFAULTS["Stata"], "Python": rt.DEFAULTS["Python"]},
                          skill_rules=up["rules"], proof=None)
        good_table = ("complete 259\nround 1\nround 1\nround 1\nround 1\nround 1\nround 1\n"
                      "model 253 36 17 35 16 fe code\nyears 2013 2014 2015 2016 2017 2018 2019 2020\n"
                      + "\n".join(f"{k} 0.1 0.05 0.05 0.002 0.198" for k in [panel.X, *panel.C]) + "\n")
        good_sample = "code,year\n" + "\n".join(f"{(i % 36) + 1},{2013 + (i // 36)}" for i in range(253))
        stata_payload = panel.stata_report(good_table, good_sample)
        py_payload = dict(stata_payload, diagnostic="ok")
        good_log = (
            ". xtreg TFP_LP ln数字化转型 size, fe vce(cluster code)\n"
            "                                  (Std. err. adjusted for 36 clusters in code)\n"
            "ln数字化转型 |   .1000000   .0500000     2.00   0.050     .0020000    .1980000\n"
            "ARGOISM_TWFE_COMPLETE\n"
        )
        good_res = {"Stata": dict(log=good_log, table=good_table, sample=good_sample, payload=stata_payload),
                    "Python": dict(payload=py_payload)}
        c_good = flow.conclusion(plan_pilot, good_res)
        assert c_good["skill_verification"]["status"] == "verified"
        assert c_good["skill_verification"]["evidence"]["matched_log_line"] == 3
        assert c_good["replication"] == "一致" and "direction" in c_good

        bad_res = {"Stata": dict(log="", table=good_table, sample=good_sample, payload=stata_payload),
                   "Python": dict(payload=py_payload)}
        c_bad = flow.conclusion(plan_pilot, bad_res)
        assert c_bad["skill_verification"]["status"] == "unverified"
        assert "No log, no claim" in c_bad["skill_verification"]["reason"]
        assert "未核验" in c_bad["contract"] and "direction" not in c_bad and not c_bad["accepted"]

        plan_sen = dict(pilot=False, design=dict(estimator="Sen slope", outcome="TFP_LP"),
                        tools={"Python": rt.DEFAULTS["Python"]}, skill_rules=up["rules"], proof=None)
        c_sen = flow.conclusion(plan_sen, {"Python": dict(payload=dict(pairs=10, slope=0.1))})
        assert c_sen["skill_verification"]["applicable"] is False
        assert c_sen["skill_verification"]["status"] == "not_applicable"


def test_r1_3_standalone_runtime_provider_and_security(tmp_path):
    node_exe = shutil.which("node") or os.path.join(os.path.dirname(os.environ.get("NODE_PATH", "")), "..", "node.exe")
    if not node_exe or not Path(node_exe).is_file():
        cand = Path(__file__).resolve().parents[3] / "ArgoHydrogen-R1-Tools" / "node.exe"
        if cand.is_file():
            node_exe = str(cand)
    assert node_exe and Path(node_exe).is_file()

    for bad_exe in (r"C:\Windows\System32\cmd.exe", r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"):
        m_bad = runtime_package("BadShell", "1.0", "Shell", dependencies=["sh"], program_filename="a.txt",
                                args=["{program}"], executable=bad_exe)
        with pytest.raises(Problem):
            rt.validate(m_bad)

    m_node = runtime_package(
        "NodeJSWorker", "1.0", "NodeJS",
        dependencies=["Node.js 24"], program_filename="analysis.mjs",
        args=["--no-warnings", "--preserve-symlinks-main", "{program}"],
        probe_args=["--version"], probe_pattern=r"^v\d+\.",
        executable=str(Path(node_exe).resolve()), output_mode="stdout_json",
        description="Node.js 独立计算运行时"
    )
    rt.validate(m_node)
    ledger = Ledger(tmp_path / "rt-inst")
    ledger.migrate()
    probe = rt.probe(ledger, m_node)
    assert probe["status"] == "ready" and probe["engine"] == "NodeJS"

    env = rt.environment(ledger, m_node)
    raw = panel.synthetic().encode()
    js_src = (
        "import fs from 'node:fs';\n"
        "const lines = fs.readFileSync('../input.csv','utf8').trim().split(/\\r?\\n/).slice(1);\n"
        "const codes = new Set(lines.map(l => l.split(',')[0]));\n"
        "console.log(JSON.stringify({firms: codes.size, rows: lines.length}));\n"
    )
    job = dict(id="j-node", seconds=15, pilot=False, manifest=m_node, environment=env,
               input=sha(raw), source=js_src)
    res = rt.execute(ledger, job, raw, lambda: "running")
    assert res["success"] is True, res
    assert res["payload"] == {"firms": 39, "rows": 270}
    assert res["receipt"]


def test_r1_4_budget_exhaustion_distinct_from_close(tmp_path):
    with _init_space(tmp_path) as (inst, app, client, headers, owner_id):
        ledger = app.state.ledger
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            batch = s.append(assets.INPUT, dict(dataset_id="d1", snapshot_id="s1", manifest_hash="h",
                                                expires=now(3600), columns=panel.FIELDS, scope="import.synthetic"))
            plan_body = dict(protocol=3, pilot=False, goal="预算耗尽测试", batch=batch["id"],
                             spec=dict(binding=batch["body"], environment={}), input="x",
                             design=dict(sample="s", estimator="e", outcome="TFP_LP", assumptions="a"),
                             method=None, skill=None, checks=[], skill_rules=[],
                             tools={"Python": rt.DEFAULTS["Python"]}, programs={}, code=flow.code(),
                             capability="program.explore.v1", principal=None,
                             limits=dict(seconds=10, attempts=1, verification=0, proofSeconds=0),
                             proof=None, synthetic=True, columns=panel.FIELDS, destination="local",
                             min_clusters=30, external=False, parent=None, seen=[])
            run_id = flow.approve(s, plan_body)
            p, b = flow.load(s, run_id)
            att = s.append(assets.ATTEMPT, dict(plan=run_id, node="Python", job=dict(id="j1"), result=dict(success=False, diagnosis="err")))
            b["nodes"]["Python"].update(state="failed", attempt=1, latest=att["id"], error="err")
            b.update(phase="failed", budget_exhausted=True, terminal_reason="attempts_budget_exhausted")
            flow.event(s, run_id, b, "failed", "Python", "err")

            with pytest.raises(Problem) as exc_info:
                flow.change(s, dict(action="submit", run=run_id, node="Python", source="print(1)",
                                    design=plan_body["design"], parent=att["id"]))
            assert exc_info.value.code == "ATTEMPT_BUDGET_EXHAUSTED"
            assert "预算已用尽" in str(exc_info.value)


def test_r1_5_extension_preview_install_update_rollback_and_sdk2(tmp_path):
    with _init_space(tmp_path) as (inst, app, client, headers, owner_id):
        pr = client.post("/api/v1/research-v3/probe", headers=headers, json={})
        assert pr.status_code == 200, pr.text
        builtins = pr.json()["builtins"]
        assert builtins["Stata"]["status"] == "ready"
        assert builtins["Python"]["status"] == "ready"
        assert builtins["Lean"]["status"] == "ready"

        for fname, cat in (
            ("invalid-hooks-skill.json", "rejected"),
            ("invalid-plugin-perms.json", "invalid"),
            ("unsupported-skill.md", "unsupported"),
        ):
            resp = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                               json={"filename": fname, "content": (EXAMPLES / fname).read_text("utf8")})
            assert resp.status_code == 200
            data = resp.json()
            assert data["valid"] is False and data["category"] == cat, (fname, data)

        s1 = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                         json={"filename": "local-panel-skill-v1.json",
                               "content": (EXAMPLES / "local-panel-skill-v1.json").read_text("utf8")}).json()
        assert s1["valid"] and s1["category"] == "skill" and s1["update_target"] is None
        r_s1 = _post(client, headers, "/api/v1/research-v3", s1["action_payload"]["body"]).json()

        s2 = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                         json={"filename": "local-panel-skill-v2.json",
                               "content": (EXAMPLES / "local-panel-skill-v2.json").read_text("utf8")}).json()
        assert s2["valid"] and s2["update_target"]["id"] == r_s1["id"]
        assert "zero_variance_guard" in s2["update_target"]["diff"]
        r_s2 = _post(client, headers, "/api/v1/research-v3", s2["action_payload"]["body"]).json()

        rb = _post(client, headers, "/api/v1/research-v3",
                   {"action": "rollback", "id": r_s2["id"], "version": r_s1["id"]})
        assert rb.status_code == 200

        p1 = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                         json={"filename": "python-summary-plugin-v1.json",
                               "content": (EXAMPLES / "python-summary-plugin-v1.json").read_text("utf8")}).json()
        assert p1["valid"] and p1["category"] == "compute" and p1["sdk"] == "SDK 3"
        r_p1 = _post(client, headers, "/api/v1/research-v3", p1["action_payload"]["body"]).json()

        p2 = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                         json={"filename": "python-summary-plugin-v2.json",
                               "content": (EXAMPLES / "python-summary-plugin-v2.json").read_text("utf8")}).json()
        assert p2["valid"] and p2["update_target"]["id"] == r_p1["id"]
        r_p2 = _post(client, headers, "/api/v1/research-v3", p2["action_payload"]["body"]).json()
        assert _post(client, headers, "/api/v1/research-v3",
                     {"action": "rollback", "id": r_p2["id"], "version": r_p1["id"]}).status_code == 200

        m_med = client.post("/api/v1/research-v3/extensions/preview", headers=headers,
                            json={"filename": "median.argo.json",
                                  "content": (SDK_DIR / "median.argo.json").read_text("utf8")}).json()
        assert m_med["valid"] and m_med["sdk"] == "SDK 2"
        assert _post(client, headers, "/api/v1/harness", m_med["action_payload"]["body"]).status_code == 200
        h_index = client.get("/api/v1/harness", headers=headers).json()
        assert any(p["manifest"]["id"] == "lab.median" and p["enabled"] for p in h_index["plugins"])

        # SDK 2 compatibility execution check via /harness
        import time
        h_req = {"goal": "只统计中位数，不做偏好识别", "mode": "managed", "template": "policy", "plugin": "lab.median"}
        h_prev = client.post("/api/v1/harness/preview", headers=headers, json=h_req)
        assert h_prev.status_code == 200, h_prev.text
        h_app = _post(client, headers, "/api/v1/harness",
                      {"action": "approve", "request": h_req, "expected": h_prev.json()["expected"]})
        assert h_app.status_code == 200, h_app.text
        run_h = h_app.json()["id"]
        for _ in range(60):
            h_detail = client.get(f"/api/v1/harness/{run_h}", headers=headers).json()
            if h_detail["state"]["phase"] == "complete":
                break
            time.sleep(0.15)
        assert h_detail["state"]["phase"] == "complete"
        assert h_detail["results"]["metrics"]["values"] == ["2", "3/2", "3/2"]
