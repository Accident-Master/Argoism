"""R2 Stage 2 verification: asset_twfe.v1 real dual-engine execution, portability, quarantine, and governance."""
import copy
import csv
import io
import json
import math
import time
import uuid

import pytest

from argoism import research_asset_twfe as twfe
from argoism import research_panel as panel
from argoism import research_runtime as rt
from argoism.core import digest, now
from argoism.mixed_records import Records
from argoism.research_assets import ATTEMPT, PLAN, STATE
from argoism.study_service import actor_for
from sdk.research import credential
from tests.test_r2_a0_asset_flow import _create_compute_session, _upload_csv_dataset
from tests.test_r2_a0_blockers import _init_space, _post, _wait_run


STANDARD_UNITS = {
    "TFP_LP": "index",
    "ln数字化转型": "log_index",
    "size": "log_asset",
    "lage": "log_age",
    "cflow": "ratio",
    "qycs": "ratio",
    "dual": "binary",
    "employ": "log_count",
    "bods": "log_count",
    "idr": "ratio",
    "MARKET": "score",
}


def _install_upstream(client, headers):
    r = _post(client, headers, "/api/v1/research-v3", {"action": "install"})
    assert r.status_code == 200, r.text
    idx = client.get("/api/v1/research-v3", headers=headers).json()
    method_rec = next(m for m in idx["methods"] if m["body"].get("status") == "registered")
    skill_rec = next(sk for sk in idx["skills"] if sk["body"].get("pinned") and sk["body"].get("enabled"))
    return method_rec, skill_rec


def _portable_csv_bytes():
    """Second distinct synthetic dataset: renamed & reordered cols, string keys ('001','1','A02'), extra aux_hidden & yr=2010."""
    cols = [
        "c_idr", "c_dual", "c_market", "aux_hidden", "y_tfp", "c_employ",
        "firm_id", "c_size", "c_lage", "c_cflow", "yr", "x_dig", "c_bods", "c_qycs",
    ]
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    # Include '001', '1', 'A02' explicitly plus F03..F39 (40 firms total) across 2014..2021
    firms = ["001", "1", "A02"] + [f"F{i:02d}" for i in range(3, 40)]
    years = list(range(2014, 2022))

    def _row(idx, firm, yr, drop_x=False, extra_val=0.0):
        t = yr - 2014
        a = ((idx * 17 + 5) % 23 - 11) / 10.0
        b = ((yr - 2017) * 0.04) + ((yr % 3) - 1) * 0.03
        x_val = "" if drop_x else round(0.45 + 0.14 * math.sin(idx * 0.9 + t * 0.7) + 0.06 * t, 6)
        size = round(20.1 + 0.05 * idx + 0.07 * t + 0.03 * math.cos(idx + t), 6)
        lage = round(1.8 + 0.02 * (idx % 13) + 0.04 * t + 0.035 * math.sin(idx * 1.3 - t * 0.9), 6)
        cflow = round(0.06 + 0.015 * math.sin(idx + t * 1.1), 6)
        qycs = round(0.11 + 0.02 * math.cos(idx * 0.7 - t), 6)
        dual = (idx + yr) % 4 == 0
        employ = round(5.8 + 0.04 * (idx % 19) + 0.03 * math.sin(t + idx), 6)
        bods = round(2.05 + 0.02 * ((idx + t) % 5), 6)
        idr = round(0.32 + 0.03 * ((idx * 3 + t) % 7) / 7.0, 6)
        market = round(5.5 + 0.25 * math.sin(t * 0.8 + idx * 0.3) + 0.08 * t, 6)
        eps = 0.09 * math.sin(idx * 1.7 + t * 2.1) + 0.05 * math.cos(idx * 0.5 - t * 1.4) + extra_val
        x_eff = 0.0 if drop_x else float(x_val)
        y_val = round(
            6.2 + a + b + 0.31 * x_eff + 0.18 * size - 0.12 * lage + 0.45 * cflow
            - 0.22 * qycs + 0.05 * int(dual) + 0.07 * employ + 0.04 * bods
            + 0.15 * idr + 0.03 * market + eps,
            6,
        )
        return dict(
            firm_id=firm, yr=yr, y_tfp=y_val, x_dig=x_val,
            c_size=size, c_lage=lage, c_cflow=cflow, c_qycs=qycs,
            c_dual=1 if dual else 0, c_employ=employ, c_bods=bods,
            c_idr=idr, c_market=market, aux_hidden=f"SECRET-{firm}-{yr}",
        )

    for idx, firm in enumerate(firms):
        for yr in years:
            # Drop a few x cells on later firms to exercise missing drop without hurting '001'/'1'/'A02'
            drop_x = (idx in (12, 21, 31) and yr == 2016)
            # Omit firm 38 for all years except 2021 -> entity singleton drop!
            if idx == 38 and yr != 2021:
                continue
            # Omit firm 39 for all years except 2014 -> entity singleton drop!
            if idx == 39 and yr != 2014:
                continue
            writer.writerow(_row(idx, firm, yr, drop_x=drop_x))
        # Out-of-range year rows that MUST be excluded by grant filter [2014, 2021]
        if idx < 5:
            writer.writerow(_row(idx, firm, 2010, extra_val=50.0))

    mapping = {
        "entity": "firm_id",
        "time": "yr",
        "outcome": "y_tfp",
        "ln数字化转型": "x_dig",
        "size": "c_size",
        "lage": "c_lage",
        "cflow": "c_cflow",
        "qycs": "c_qycs",
        "dual": "c_dual",
        "employ": "c_employ",
        "bods": "c_bods",
        "idr": "c_idr",
        "MARKET": "c_market",
    }
    meta = {
        v: {"unit": "id" if k in ("entity", "time") else "unit"}
        for k, v in mapping.items()
    }
    meta["aux_hidden"] = {"unit": "restricted"}
    return buf.getvalue().encode("utf-8"), mapping, meta, cols


def _build_asset_twfe_request(asset_ref, method_id, skill_id, mapping, goal="TWFE 资产估计"):
    return {
        "asset": asset_ref,
        "method": method_id,
        "skill": skill_id,
        "mode": "asset_twfe",
        "goal": goal,
        "project": "SPEC-01",
        "seconds": 45,
        "attempts": 1,
        "lean": False,
        "tools": ["Stata", "Python"],
        "destination": "local",
        "field_mapping": mapping,
    }


def _format_stata_table_and_keys(pl, entity_map):
    """Render spec-compliant canonical Stata report.txt + keys.csv matching a TWFE payload."""
    lines = [f"complete {pl['complete']}"]
    for r in pl.get("rounds") or []:
        lines.append(f"round {r}")
    diag = pl.get("diagnostic") or "ok"
    lines.append(f"diagnostic {diag}")
    if diag == "ok":
        lines.append(
            f"model {pl['N']} {pl['G']} {pl['rank']} {pl['df']} {pl['stata_df_m']} "
            f"{pl['stata_model']} {pl['stata_clustvar']}"
        )
        lines.append("years " + " ".join(str(y) for y in pl["years"]))
        for c_col in twfe.X_COLS:
            role = twfe.CANON_TO_ROLE[c_col]
            vals = pl["estimates"][role]
            toks = ["." if v is None else repr(float(v)) for v in vals]
            lines.append(c_col + " " + " ".join(toks))
    by_raw = {(e["type"], e["raw"]): int(e["id"]) for e in entity_map}
    k_lines = ["_argo_id,_argo_year"]
    for ent, yr in pl.get("keys") or []:
        et = "integer" if isinstance(ent, int) and not isinstance(ent, bool) else "string"
        k_lines.append(f"{by_raw[(et, ent)]},{yr}")
    return "\n".join(lines) + "\n", "\n".join(k_lines) + "\n"


def _make_baseline_pair():
    """Create a valid self-consistent (plan, results, sv) pair for fast quarantine unit checks."""
    mapping = {r: r for r in twfe.REQUIRED_ROLES}
    entity_map = [{"id": i, "raw": f"{i:03d}", "type": "string"} for i in range(1, 33)]
    keys = [[f"{i:03d}", yr] for i in range(1, 33) for yr in range(2015, 2020)]
    keys_sorted = sorted(keys, key=lambda pair: (str(pair[0]), int(pair[1])))
    sample_sha = digest(keys_sorted)
    years = [2015, 2016, 2017, 2018, 2019]
    n_obs = len(keys_sorted)
    g_cnt = 32
    expected_rank = len(panel.C) + len(years)
    est = {
        role: [0.05 + idx * 0.01, 0.02, 0.12, 0.0108 + idx * 0.01, 0.0892 + idx * 0.01]
        for idx, role in enumerate(twfe.MODEL_ROLES)
    }
    st_pl = dict(
        diagnostic="ok", N=n_obs, G=g_cnt, df=g_cnt - 1, rank=expected_rank,
        years=years, base=2015, fe=["code", "year"], cluster="code",
        complete=n_obs + 2, rounds=[2], omitted=[],
        keys=keys_sorted, sample_sha256=sample_sha, estimates=copy.deepcopy(est),
        stata_df_m=expected_rank - 1, stata_model="fe", stata_clustvar="_argo_id",
    )
    py_pl = dict(
        diagnostic="ok", N=n_obs, G=g_cnt, df=g_cnt - 1, rank=expected_rank,
        years=years, base=2015, fe=["code", "year"], cluster="code",
        complete=n_obs + 2, rounds=[2], omitted=[],
        keys=keys_sorted, sample_sha256=sample_sha, estimates=copy.deepcopy(est),
    )
    st_table, st_keys_csv = _format_stata_table_and_keys(st_pl, entity_map)
    plan = dict(
        capability=twfe.CAPABILITY,
        min_clusters=30,
        canonical_input_sha256="in-sha",
        program_digests={"Stata": "st-prog", "Python": "py-prog"},
        spec={"environment": {"Stata": "st-env", "Python": "py-env"}},
        asset_twfe={"field_mapping": mapping, "entity_map": entity_map},
    )
    results = {
        "Stata": dict(
            success=True, exit=0, payload=st_pl, receipt=digest(st_pl),
            input="in-sha", program="st-prog", environment="st-env",
            version="18.0", log="xtreg y x, fe vce(cluster _argo_id)\n", table=st_table, sample=st_keys_csv,
        ),
        "Python": dict(
            success=True, exit=0, payload=py_pl, receipt=digest(py_pl),
            input="in-sha", program="py-prog", environment="py-env",
        ),
    }
    sv = dict(status="verified", rule_id="no-log-no-claim", source_file="SKILL.md", source_sha256="abc123")
    return plan, results, sv


def _reroll_receipt(res):
    res["receipt"] = digest(res["payload"])
    return res


def test_s2_positive_1_standard_real_dual_engine(tmp_path):
    with _init_space(tmp_path, "s2-pos1") as (inst, app, client, headers, owner_id):
        method_rec, skill_rec = _install_upstream(client, headers)
        raw_bytes = panel.synthetic()
        item = _upload_csv_dataset(
            client, headers, "标准合成企业面板", "std_panel.csv", raw_bytes,
            ["code", "year"], columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        )
        all_cols = list(panel.FIELDS)
        session_id, grant_id, _ = _create_compute_session(
            client, headers, owner_id, item["dataset_id"], item["snapshot_id"], all_cols, [],
            purpose="S2 Pos1 Standard TWFE", capability="compute",
        )
        asset_ref = {"session_id": session_id, "grant_id": grant_id, "snapshot_id": item["snapshot_id"]}

        # Download-only grant must be rejected (403)
        dl_sid, dl_gid, _ = _create_compute_session(
            client, headers, owner_id, item["dataset_id"], item["snapshot_id"], all_cols, [],
            purpose="Download only", capability="download",
        )
        assert _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {
            "asset": {"session_id": dl_sid, "grant_id": dl_gid, "snapshot_id": item["snapshot_id"]},
        }).status_code == 403

        # Auto-mapping template check
        tpl_r = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset_ref})
        assert tpl_r.status_code == 200, tpl_r.text
        tpl = tpl_r.json()
        assert tpl["mapping_valid"] is True
        assert tpl["already_accepted"] is False
        assert tpl["sample_estimate"]["complete"] == 259
        assert tpl["sample_estimate"]["missing_dropped"] == 11
        assert tpl["sample_estimate"]["singleton_dropped"] == 6
        assert tpl["sample_estimate"]["final_n"] == 253
        assert tpl["sample_estimate"]["final_g"] == 36

        # Preview
        req = _build_asset_twfe_request(asset_ref, method_rec["id"], skill_rec["id"], tpl["field_mapping"], goal="标准面板 TWFE")
        pv_r = client.post("/api/v1/research-v3/preview", headers=headers, json=req)
        assert pv_r.status_code == 200, pv_r.text
        pv = pv_r.json()
        assert pv["plan"]["capability"] == twfe.CAPABILITY
        assert pv["plan"]["source_kind"] == "asset"
        assert pv["plan"]["asset"]["snapshot_id"] == item["snapshot_id"]
        assert pv["plan"]["limits"]["attempts"] == 1
        assert pv["plan"]["min_clusters"] == 30

        # Stale expected digest -> 409, no run created
        stale = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": req, "expected": "stale-digest",
        })
        assert stale.status_code == 409
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == 0

        # Approve once, verify same Idempotency-Key replays exact same run
        idem_key = f"approve-{uuid.uuid4().hex}"
        ap1 = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": req, "expected": pv["expected"],
        }, key=idem_key)
        assert ap1.status_code == 200, ap1.text
        run_id = ap1.json()["id"]
        ap_replay = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": req, "expected": pv["expected"],
        }, key=idem_key)
        assert ap_replay.status_code == 200 and ap_replay.json()["id"] == run_id

        # Duplicate approval on same snapshot_id with different Idempotency-Key -> 409
        ap_dup = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": req, "expected": pv["expected"],
        })
        assert ap_dup.status_code == 409
        assert len(client.get("/api/v1/research-v3", headers=headers).json()["runs"]) == 1

        # Wait for REAL Stata 18 + Python execution
        d = _wait_run(client, headers, run_id, timeout=90)
        assert d["state"]["phase"] == "complete", json.dumps(d["state"]["summary"], ensure_ascii=False)
        tw = d["state"]["summary"]["asset_twfe"]
        sv = d["state"]["summary"]["skill_verification"]
        assert tw["match"] is True and tw["quarantined"] is False and tw["reportable"] is True
        assert tw["accepted"] is False
        assert tw["statuses"]["proof_status"] == "未运行"
        assert tw["statuses"]["acceptance_status"] == "待人工审阅"
        assert tw["statuses"]["sample_match"] is True
        assert tw["statuses"]["numeric_match"] is True
        assert sv["status"] == "verified" and sv["evidence"]["matched_log_excerpt"]
        assert tw["metadata"]["stata"]["stata_version"].startswith("18")
        assert tw["metadata"]["python"]["N"] == 253 and tw["metadata"]["python"]["G"] == 36
        assert tw["metadata"]["python"]["complete"] == 259
        assert tw["metadata"]["python"]["rounds"] == [1, 1, 1, 1, 1, 1]
        assert tw["metadata"]["python"]["years"] == list(range(2013, 2021))
        assert tw["metadata"]["python"]["base"] == 2013
        assert tw["metadata"]["python"]["df"] == 35
        assert len(tw["items"]) == 50 and all(it["matched"] for it in tw["items"])
        assert tw["core"]["b"] > 0 and tw["core"]["p"] > 0.05

        # Attempt records must NOT contain entity_map; raw evidence must tie to asset snapshot
        with app.state.ledger.connection() as sql:
            owner_s = Records(sql, actor_for(sql, owner_id))
            for att in owner_s.history(ATTEMPT):
                assert "entity_map" not in (att["body"].get("job") or {})
        assert d["results"]["Stata"]["input"] == d["plan"]["asset_twfe"]["canonical_input_sha256"]
        assert d["results"]["Python"]["input"] == d["plan"]["asset_twfe"]["canonical_input_sha256"]
        assert d["results"]["Stata"]["log"] and d["results"]["Stata"]["table"] and d["results"]["Stata"]["sample"]

        # Submit action disallowed on asset_twfe.v1
        assert _post(client, headers, "/api/v1/research-v3", {
            "action": "submit", "run": run_id, "node": "Python", "source": "print(1)",
        }).status_code in (403, 409)

        # Delegate cannot read unbound Owner run or approve
        sess_dlg = _post(client, headers, f"/api/v1/sessions/{session_id}/delegations", {
            "requested_scope": ["run"], "expires_at": now(600),
        })
        assert sess_dlg.status_code == 200
        sd_h = {"Authorization": f"Bearer {sess_dlg.json()['delegate_token']}"}
        assert client.get(f"/api/v1/research-v3/{run_id}", headers=sd_h).status_code == 403
        assert _post(client, sd_h, "/api/v1/research-v3", {"action": "approve", "request": {}, "expected": {}}).status_code == 403

        # Sanitized Delegate projection strips keys/entity_map/paths/logs
        proj = twfe.project_twfe_summary(d["state"]["summary"])
        proj_txt = json.dumps(proj, ensure_ascii=False)
        assert "entity_map" not in proj_txt and "keys" not in proj and "log" not in proj

        # Publish V2 snapshot -> V1 run remains immutable and flags is_head=False
        chg = _post(client, headers, "/api/v1/changes", {
            "kind": "patch", "dataset_id": item["dataset_id"], "base_snapshot_id": item["snapshot_id"],
            "reason": "Publish V2 value update",
            "edits": [{"key": {"code": 1, "year": 2013}, "column": "TFP_LP", "value": 9.999}],
        }).json()
        cpv = _post(client, headers, f"/api/v1/changes/{chg['candidate_id']}/preview", {}).json()
        v2_r = _post(client, headers, f"/api/v1/changes/{chg['candidate_id']}/confirm", {
            "expected_base": item["snapshot_id"], "expected_hash": cpv["bound_hash"], "reason": "Confirm V2",
        })
        assert v2_r.status_code == 200 and v2_r.json()["version"] == 2
        v1_after = client.get(f"/api/v1/research-v3/{run_id}", headers=headers).json()
        assert v1_after["dataset_status"]["frozen_version"] == 1
        assert v1_after["dataset_status"]["latest_version"] == 2
        assert v1_after["dataset_status"]["is_head"] is False
        assert v1_after["state"]["summary"]["asset_twfe"]["core"]["b"] == tw["core"]["b"]


def test_s2_positive_2_portability_string_keys_real_dual_engine(tmp_path):
    with _init_space(tmp_path, "s2-pos2") as (inst, app, client, headers, owner_id):
        method_rec, skill_rec = _install_upstream(client, headers)
        csv_bytes, mapping, meta, all_cols = _portable_csv_bytes()
        item = _upload_csv_dataset(
            client, headers, "异构字符串键企业面板", "portable_panel.csv", csv_bytes,
            ["firm_id", "yr"], columns_meta=meta,
        )
        # Grant excludes aux_hidden and filters yr to [2014, 2021] (excluding yr=2010!)
        allowed_cols = [c for c in all_cols if c != "aux_hidden"]
        session_id, grant_id, _ = _create_compute_session(
            client, headers, owner_id, item["dataset_id"], item["snapshot_id"], allowed_cols,
            [{"field": "yr", "operator": "between", "value": [2014, 2021]}],
            purpose="S2 Pos2 Portability", capability="compute",
        )
        asset_ref = {"session_id": session_id, "grant_id": grant_id, "snapshot_id": item["snapshot_id"]}

        tpl_r = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {
            "asset": asset_ref, "field_mapping": mapping,
        })
        assert tpl_r.status_code == 200, tpl_r.text
        tpl = tpl_r.json()
        assert tpl["mapping_valid"] is True
        assert tpl["sample_estimate"]["final_g"] == 38  # 40 firms minus 2 entity-singleton firms (38, 39)

        req = _build_asset_twfe_request(asset_ref, method_rec["id"], skill_rec["id"], mapping, goal="异构面板 TWFE")
        pv = client.post("/api/v1/research-v3/preview", headers=headers, json=req).json()
        ap = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": req, "expected": pv["expected"],
        })
        assert ap.status_code == 200, ap.text
        d = _wait_run(client, headers, ap.json()["id"], timeout=90)
        assert d["state"]["phase"] == "complete", json.dumps(d["state"]["summary"], ensure_ascii=False)
        tw = d["state"]["summary"]["asset_twfe"]
        assert tw["match"] is True and tw["reportable"] is True, json.dumps({k: tw.get(k) for k in ("match", "stage_failed", "headline_reason", "diagnostic", "differences")}, ensure_ascii=False)
        assert len(tw["items"]) == 50 and all(it["matched"] for it in tw["items"])
        assert tw["metadata"]["stata"]["stata_version"].startswith("18")
        # '001', '1', 'A02' must remain 3 distinct string entities in the frozen entity map & final keys!
        py_keys = d["results"]["Python"]["payload"]["keys"]
        st_keys = d["results"]["Stata"]["payload"]["keys"]
        assert py_keys == st_keys
        ent_vals = {k[0] for k in py_keys}
        assert {"001", "1", "A02"}.issubset(ent_vals)
        assert len(ent_vals) == 38
        assert min(k[1] for k in py_keys) == 2014  # yr=2010 excluded!
        assert tw["core"]["b"] != pytest.approx(0.05938154762317371, abs=1e-4)  # genuinely distinct result
        # Unauthorized column never reaches engines, results, or events
        dump_txt = json.dumps({"results": d["results"], "events": d["events"]}, ensure_ascii=False)
        assert "aux_hidden" not in dump_txt and "SECRET-" not in dump_txt


def test_s2_mapping_and_input_rejects(tmp_path):
    with _init_space(tmp_path, "s2-neg-map") as (inst, app, client, headers, owner_id):
        method_rec, skill_rec = _install_upstream(client, headers)
        csv_bytes, mapping, meta, all_cols = _portable_csv_bytes()
        item = _upload_csv_dataset(
            client, headers, "映射校验面板", "map_check.csv", csv_bytes,
            ["firm_id", "yr"], columns_meta=meta,
        )
        allowed_cols = [c for c in all_cols if c != "aux_hidden"]
        sid, gid, _ = _create_compute_session(
            client, headers, owner_id, item["dataset_id"], item["snapshot_id"], allowed_cols,
            [{"field": "yr", "operator": "between", "value": [2014, 2021]}],
            purpose="Map negative tests", capability="compute",
        )
        asset_ref = {"session_id": sid, "grant_id": gid, "snapshot_id": item["snapshot_id"]}

        # Missing role
        m_miss = {k: v for k, v in mapping.items() if k != "MARKET"}
        assert _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {
            "asset": asset_ref, "field_mapping": m_miss,
        }).json()["mapping_valid"] is False
        assert client.post("/api/v1/research-v3/preview", headers=headers, json=_build_asset_twfe_request(
            asset_ref, method_rec["id"], skill_rec["id"], m_miss,
        )).status_code == 409

        # Duplicate column mapped to two roles
        m_dup = dict(mapping, size="x_dig")
        assert _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {
            "asset": asset_ref, "field_mapping": m_dup,
        }).json()["mapping_valid"] is False

        # Unauthorized column (aux_hidden)
        m_unauth = dict(mapping, MARKET="aux_hidden")
        assert _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {
            "asset": asset_ref, "field_mapping": m_unauth,
        }).json()["mapping_valid"] is False

        # Reversed key pairing (entity -> yr, time -> firm_id)
        m_swap = dict(mapping, entity="yr", time="firm_id")
        assert _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {
            "asset": asset_ref, "field_mapping": m_swap,
        }).json()["mapping_valid"] is False

        # Extra 'soe' role rejected
        m_soe = dict(mapping, soe="c_dual")
        assert _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {
            "asset": asset_ref, "field_mapping": m_soe,
        }).json()["mapping_valid"] is False

        # Non-numeric string value in model col
        bad_str = "code,year,TFP_LP,ln数字化转型,size,lage,cflow,qycs,dual,employ,bods,idr,MARKET\n1,2020,abc,1,2,3,4,5,0,6,7,0.3,8\n".encode("utf-8")
        it_str = _upload_csv_dataset(client, headers, "坏类型面板", "bad_str.csv", bad_str, ["code", "year"])
        s2, g2, _ = _create_compute_session(client, headers, owner_id, it_str["dataset_id"], it_str["snapshot_id"], list(panel.FIELDS), [])
        r_str = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {
            "asset": {"session_id": s2, "grant_id": g2, "snapshot_id": it_str["snapshot_id"]},
        })
        assert r_str.status_code == 409 or r_str.json()["mapping_valid"] is False

        # Non-integer year value in time col
        bad_yr = "code,year,TFP_LP,ln数字化转型,size,lage,cflow,qycs,dual,employ,bods,idr,MARKET\n1,2020.5,1,1,2,3,4,5,0,6,7,0.3,8\n".encode("utf-8")
        it_yr = _upload_csv_dataset(client, headers, "坏年份面板", "bad_yr.csv", bad_yr, ["code", "year"])
        s3, g3, _ = _create_compute_session(client, headers, owner_id, it_yr["dataset_id"], it_yr["snapshot_id"], list(panel.FIELDS), [])
        r_yr = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {
            "asset": {"session_id": s3, "grant_id": g3, "snapshot_id": it_yr["snapshot_id"]},
        })
        assert r_yr.status_code == 409 or r_yr.json()["mapping_valid"] is False

        # Non-finite value (inf) rejected by build_engine_projection
        bad_inf = "code,year,TFP_LP,ln数字化转型,size,lage,cflow,qycs,dual,employ,bods,idr,MARKET\n1,2020,inf,1,2,3,4,5,0,6,7,0.3,8\n".encode("utf-8")
        with pytest.raises(Exception):
            twfe.build_engine_projection(bad_inf, {r: r for r in twfe.REQUIRED_ROLES}, ["code", "year"], ["string", "integer"])

        # Duplicate (entity, time) key rejected by build_engine_projection
        dup_csv = (
            "code,year,TFP_LP,ln数字化转型,size,lage,cflow,qycs,dual,employ,bods,idr,MARKET\n"
            "001,2020,1,1,2,3,4,5,0,6,7,0.3,8\n"
            "001,2020,2,1,2,3,4,5,0,6,7,0.3,8\n"
        ).encode("utf-8")
        with pytest.raises(Exception):
            twfe.build_engine_projection(dup_csv, {r: r for r in twfe.REQUIRED_ROLES}, ["code", "year"], ["string", "integer"])


def test_s2_comparison_quarantine_and_persisted_discrepancy(tmp_path, monkeypatch):
    # 1. Fast matrix over evaluate_comparison (zero Stata spawns)
    base_plan, base_res, base_sv = _make_baseline_pair()
    ok = twfe.evaluate_comparison(base_plan, base_res, base_sv)
    assert ok["match"] is True and ok["reportable"] is True and len(ok["items"]) == 50

    # Same-N key swap
    p, r, sv = _make_baseline_pair()
    swapped = copy.deepcopy(r["Python"]["payload"]["keys"])
    swapped[0] = ["999", swapped[0][1]]
    swapped.sort(key=lambda pair: (str(pair[0]), int(pair[1])))
    r["Python"]["payload"]["keys"] = swapped
    r["Python"]["payload"]["sample_sha256"] = digest(swapped)
    _reroll_receipt(r["Python"])
    q = twfe.evaluate_comparison(p, r, sv)
    assert q["quarantined"] is True and q["statuses"]["sample_match"] is False and q["merged_estimates"] is None

    # Wrong cluster variable
    p, r, sv = _make_baseline_pair()
    r["Stata"]["payload"]["stata_clustvar"] = "_argo_year"
    _reroll_receipt(r["Stata"])
    q = twfe.evaluate_comparison(p, r, sv)
    assert q["quarantined"] is True

    # Missing Stata log / table / keys
    for field in ("log", "table", "sample"):
        p, r, sv = _make_baseline_pair()
        r["Stata"][field] = ""
        q = twfe.evaluate_comparison(p, r, sv)
        assert q["quarantined"] is True and q["stage_failed"] == "identity"

    # Single coef out of tolerance & single SE out of tolerance
    for metric_idx in (0, 1):
        p, r, sv = _make_baseline_pair()
        r["Python"]["payload"]["estimates"]["size"][metric_idx] += 2e-5
        _reroll_receipt(r["Python"])
        q = twfe.evaluate_comparison(p, r, sv)
        assert q["quarantined"] is True and q["stage_failed"] == "numeric"
        assert q["statuses"]["numeric_match"] is False and q["merged_estimates"] is None
        assert len(q["items"]) == 50 and any(not it["matched"] for it in q["items"])

    # Omitted control / bad rank
    p, r, sv = _make_baseline_pair()
    r["Python"]["payload"]["omitted"] = ["MARKET"]
    r["Python"]["payload"]["rank"] -= 1
    _reroll_receipt(r["Python"])
    assert twfe.evaluate_comparison(p, r, sv)["quarantined"] is True

    # Empty sample, absorbed core X, insufficient clusters, unverified Skill
    p, r, sv = _make_baseline_pair()
    empty_comp = r["Stata"]["payload"]["complete"]
    for eng in ("Stata", "Python"):
        r[eng]["payload"].update(
            diagnostic="empty", N=0, G=0, df=0, rank=0, years=[], base=None,
            keys=[], sample_sha256=digest([]), rounds=[empty_comp], omitted=[], estimates={},
        )
        if eng == "Stata":
            r[eng]["payload"].update(stata_df_m=0, stata_model=None, stata_clustvar=None)
        _reroll_receipt(r[eng])
    r["Stata"]["table"], r["Stata"]["sample"] = _format_stata_table_and_keys(r["Stata"]["payload"], p["asset_twfe"]["entity_map"])
    q = twfe.evaluate_comparison(p, r, sv)
    assert q["quarantined"] is True and q["diagnostic"] == "empty"

    p, r, sv = _make_baseline_pair()
    r["Python"]["payload"]["diagnostic"] = "absorbed"
    _reroll_receipt(r["Python"])
    q = twfe.evaluate_comparison(p, r, sv)
    assert q["quarantined"] is True and q["diagnostic"] == "absorbed"

    p, r, sv = _make_baseline_pair()
    keys_25 = [[f"{i:03d}", yr] for i in range(1, 26) for yr in range(2015, 2020)]
    sha_25 = digest(keys_25)
    for eng in ("Stata", "Python"):
        r[eng]["payload"]["keys"] = keys_25
        r[eng]["payload"]["sample_sha256"] = sha_25
        r[eng]["payload"]["N"] = len(keys_25)
        r[eng]["payload"]["G"] = 25
        r[eng]["payload"]["df"] = 24
        r[eng]["payload"]["complete"] = len(keys_25) + 2
        _reroll_receipt(r[eng])
    r["Stata"]["table"], r["Stata"]["sample"] = _format_stata_table_and_keys(r["Stata"]["payload"], p["asset_twfe"]["entity_map"])
    q_g = twfe.evaluate_comparison(p, r, sv)
    assert q_g["quarantined"] is True and q_g["stage_failed"] == "clusters" and q_g["diagnostic"] == "insufficient_clusters"

    p, r, sv = _make_baseline_pair()
    sv["status"] = "unverified"
    assert twfe.evaluate_comparison(p, r, sv)["quarantined"] is True

    # 2. Persist a real discrepancy run end-to-end via rt.execute test double & reload
    real_execute = rt.execute

    def _canonical_pruned_keys(canon_bytes, entity_map):
        inv_raw = {int(e["id"]): e["raw"] for e in entity_map}
        inv_type = {int(e["id"]): e["type"] for e in entity_map}
        rows_k = []
        for rec in csv.DictReader(io.StringIO(canon_bytes.decode("utf-8"))):
            if any(str(rec[c]).strip() == "" for c in (twfe.Y_COL, *twfe.X_COLS)):
                continue
            rows_k.append((int(rec[twfe.ENTITY_COL]), int(rec[twfe.YEAR_COL])))
        while rows_k:
            ec = {}
            yc = {}
            for e_i, y_i in rows_k:
                ec[e_i] = ec.get(e_i, 0) + 1
                yc[y_i] = yc.get(y_i, 0) + 1
            kept = [(e_i, y_i) for e_i, y_i in rows_k if ec[e_i] > 1 and yc[y_i] > 1]
            if len(kept) == len(rows_k):
                break
            rows_k = kept
        decoded = [((0, inv_raw[e_i]) if inv_type[e_i] == "integer" else (1, inv_raw[e_i]), y_i, [inv_raw[e_i], y_i]) for e_i, y_i in rows_k]
        decoded.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in decoded]

    def _fake_execute(ledger, job, raw, control):
        import hashlib
        eng = job["manifest"]["engine"]
        _, pair_res, _ = _make_baseline_pair()
        base_r = pair_res[eng]
        canon_est = twfe.estimate_sample(raw)
        keys = _canonical_pruned_keys(raw, job["entity_map"])
        pl = dict(
            base_r["payload"],
            N=canon_est["final_n"], G=canon_est["final_g"], df=canon_est["final_g"] - 1,
            rank=len(panel.C) + len(canon_est["years"]), years=canon_est["years"], base=canon_est["base"],
            complete=canon_est["complete"], rounds=canon_est["rounds"],
            keys=keys, sample_sha256=digest(keys),
        )
        if eng == "Stata":
            pl["stata_df_m"] = pl["rank"] - 1
            pl["estimates"][panel.X][0] += 0.01
        script = rt.prepare(job["manifest"], job["source"])
        out = dict(
            success=True, exit=0, elapsed=0.02, diagnosis="",
            payload=pl, receipt=digest(pl),
            input=job["input"], program=hashlib.sha256(script.encode()).hexdigest(),
            environment=job["environment"],
        )
        if eng == "Stata":
            b_x, se_x, p_x, lo_x, hi_x = pl["estimates"][panel.X]
            out["version"] = "18.0"
            out["log"] = (
                "xtreg _argo_y _argo_x _argo_c1, fe vce(cluster _argo_id)\n"
                f"                            (Std. err. adjusted for {pl['G']} clusters in _argo_id)\n"
                f"     _argo_x |   {b_x:.7f}   {se_x:.7f}    1.00   0.300   {lo_x:.7f}   {hi_x:.7f}\n"
                "ARGOISM_TWFE_COMPLETE\n"
            )
            out["table"], out["sample"] = _format_stata_table_and_keys(pl, job["entity_map"])
        return out

    monkeypatch.setattr(rt, "execute", _fake_execute)
    with _init_space(tmp_path, "s2-persist-quar") as (inst, app, client, headers, owner_id):
        method_rec, skill_rec = _install_upstream(client, headers)
        item = _upload_csv_dataset(
            client, headers, "隔离落盘面板", "quar.csv", panel.synthetic(), ["code", "year"],
            columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        )
        sid, gid, _ = _create_compute_session(
            client, headers, owner_id, item["dataset_id"], item["snapshot_id"], list(panel.FIELDS), [],
        )
        asset_ref = {"session_id": sid, "grant_id": gid, "snapshot_id": item["snapshot_id"]}
        tpl = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset_ref}).json()
        req = _build_asset_twfe_request(asset_ref, method_rec["id"], skill_rec["id"], tpl["field_mapping"], goal="数值差异隔离落盘")
        pv = client.post("/api/v1/research-v3/preview", headers=headers, json=req).json()
        run_id = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": req, "expected": pv["expected"],
        }).json()["id"]
        d = _wait_run(client, headers, run_id, timeout=30)
        reloaded = client.get(f"/api/v1/research-v3/{run_id}", headers=headers).json()
        tw = reloaded["state"]["summary"]["asset_twfe"]
        assert reloaded["state"]["phase"] == "complete", json.dumps(reloaded["state"]["summary"], ensure_ascii=False)
        assert tw["match"] is False and tw["quarantined"] is True and tw["reportable"] is False
        assert tw["merged_estimates"] is None
        assert tw["stage_failed"] == "numeric", json.dumps({k: tw.get(k) for k in ("stage_failed", "headline_reason", "differences")}, ensure_ascii=False)
        # Delegate sanitized projection stays quarantined & exposes no keys/entity_map/paths
        proj = twfe.project_twfe_summary(reloaded["state"]["summary"])
        assert proj["quarantined"] is True and proj["reportable"] is False
        assert "keys" not in proj and "entity_map" not in json.dumps(proj)
    monkeypatch.setattr(rt, "execute", real_execute)


def test_s2_cancel_and_revoke_mid_run(tmp_path, monkeypatch):
    def _slow_exec(ledger, job, raw, control):
        for _ in range(100):
            if control() != "running":
                return dict(success=False, exit=-1, elapsed=0.05, diagnosis="stopped", payload=None)
            time.sleep(0.05)
        return dict(success=False, exit=-1, elapsed=5.0, diagnosis="timeout", payload=None)

    monkeypatch.setattr(rt, "execute", _slow_exec)
    with _init_space(tmp_path, "s2-stop") as (inst, app, client, headers, owner_id):
        method_rec, skill_rec = _install_upstream(client, headers)
        item = _upload_csv_dataset(
            client, headers, "中止测试面板", "stop.csv", panel.synthetic(), ["code", "year"],
            columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        )
        sid, gid, _ = _create_compute_session(
            client, headers, owner_id, item["dataset_id"], item["snapshot_id"], list(panel.FIELDS), [],
        )
        asset_ref = {"session_id": sid, "grant_id": gid, "snapshot_id": item["snapshot_id"]}
        tpl = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": asset_ref}).json()
        req = _build_asset_twfe_request(asset_ref, method_rec["id"], skill_rec["id"], tpl["field_mapping"], goal="取消测试")
        pv = client.post("/api/v1/research-v3/preview", headers=headers, json=req).json()
        rid1 = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": req, "expected": pv["expected"],
        }).json()["id"]
        assert _post(client, headers, "/api/v1/research-v3", {"action": "cancel", "run": rid1}).status_code == 200
        d1 = _wait_run(client, headers, rid1, timeout=15)
        assert d1["state"]["phase"] == "cancelled"
        assert not (d1["state"].get("summary") or {}).get("asset_twfe", {}).get("reportable")

        # Separate dataset snapshot for revoke test (duplicate acceptance forbids reusing snapshot 1)
        item2 = _upload_csv_dataset(
            client, headers, "撤销测试面板", "revoke.csv", panel.synthetic(), ["code", "year"],
            columns_meta={k: {"unit": v} for k, v in STANDARD_UNITS.items()},
        )
        s2, g2, _ = _create_compute_session(
            client, headers, owner_id, item2["dataset_id"], item2["snapshot_id"], list(panel.FIELDS), [],
        )
        ref2 = {"session_id": s2, "grant_id": g2, "snapshot_id": item2["snapshot_id"]}
        tpl2 = _post(client, headers, "/api/v1/research-v3/asset-twfe/template", {"asset": ref2}).json()
        req2 = _build_asset_twfe_request(ref2, method_rec["id"], skill_rec["id"], tpl2["field_mapping"], goal="撤销测试")
        pv2 = client.post("/api/v1/research-v3/preview", headers=headers, json=req2).json()
        rid2 = _post(client, headers, "/api/v1/research-v3", {
            "action": "approve", "request": req2, "expected": pv2["expected"],
        }).json()["id"]
        assert _post(client, headers, "/api/v1/research-v3", {"action": "revoke", "run": rid2}).status_code == 200
        d2 = _wait_run(client, headers, rid2, timeout=15)
        assert d2["state"]["phase"] == "revoked"
        assert not (d2["state"].get("summary") or {}).get("asset_twfe", {}).get("reportable")
