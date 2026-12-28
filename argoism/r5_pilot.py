"""R5-01..10: Controlled panel trial service (SPEC-01/TFP_LP-PILOT) wrapping R3 -> R2 asset_twfe.v1 + Independent Stata 18 ref."""
import hashlib
import io
import json
import logging
from pathlib import Path
import threading
import time
import uuid
import zipfile

from argoism import (
    r3_contracts as r3c,
    r3_coordinator as r3_coord,
    r3_goals,
    r4_contracts as r4c,
    r5_contracts as r5c,
    r5_preflight,
    r5_verify,
    research_asset_twfe as asset_twfe,
    research_assets as r_assets,
    research_flow,
    research_panel as panel,
)
from argoism.core import Problem, canonical, digest, now, sha
from argoism.mixed_records import Records
from argoism.storage import atomic_write
from argoism.study_service import actor_for, require

_BLOCKED_REQ_KEYS = {
    "leave_one_out": "本期大样本试验禁止启动逐企业留一诊断",
    "filter_by_significance": "禁止按统计显著性筛选模型或样本",
    "sample_filter": "禁止叠加额外样本筛选条件（须使用全体授权行）",
    "key_filters": "禁止叠加主键过滤切片（须使用全体授权行）",
    "limit": "禁止截断行数（limit 须为空）",
    "extra_columns": "禁止引入额外列（仅允许固定 13 列）",
    "programs": "禁止替换固定执行程序或传入任意代码",
}

_FORBIDDEN_GOAL_TOKENS = (
    ("hq", "hq 留作未执行，禁止在 SPEC-01/TFP_LP-PILOT 中启用或替代 TFP_LP"),
    ("soe", "soe 禁止入模"),
    ("普通ols", "禁止用普通 OLS 替代企业×年份双向固定效应 xtreg, fe"),
    ("留一", "本期大样本试验禁止启动逐企业留一诊断"),
    ("leave_one_out", "本期大样本试验禁止启动逐企业留一诊断"),
    ("显著性筛选", "禁止按统计显著性筛选模型或样本"),
    ("industry×year", "行业 × 年份固定效应列为未运行检验，禁止在本子试验中加入"),
    ("行业×年份", "行业 × 年份固定效应列为未运行检验，禁止在本子试验中加入"),
    ("行业*年份", "行业 × 年份固定效应列为未运行检验，禁止在本子试验中加入"),
    ("漏年份", "禁止省略年份固定效应"),
    ("不要年份", "禁止省略年份固定效应"),
    ("不加年份", "禁止省略年份固定效应"),
    ("滞后", "滞后一期列为未运行检验，禁止在本子试验中加入"),
    ("truncat", "禁止尾部截断或缩尾"),
    ("缩尾", "禁止尾部截断或缩尾"),
    ("winsor", "禁止尾部截断或缩尾"),
    ("插补", "禁止补值，必须按完整观测剔除缺失"),
)


def _save_run(s, run_id: str, body: dict, prev_id: str):
    return s.append(r5c.PILOT_RUN_KIND, body, stream=run_id, previous=prev_id)


def _check_frozen_digests(plan_body: dict) -> dict:
    drifts = {}
    checks = (
        ("r5_code_digest", r5c.code_digest()),
        ("r4_code_digest", r4c.code_digest()),
        ("r3_code_digest", r3c.code_digest()),
        ("r2_code_digest", research_flow.code()),
        ("ref_do_sha256", sha(r5c.ref_do_path().read_bytes())),
    )
    for k, cur in checks:
        exp = plan_body.get(k)
        if exp and exp != cur:
            drifts[k] = {"expected": exp, "actual": cur}
    return drifts


def result_valid(sql, owner_id, run, plan, *, registering=False):
    """Validate against full ledger records, not a caller's incremental event cursor."""
    tw = run.get("three_way") or {}
    if not r5_verify.matrix_valid(tw, plan.get("preflight", {})):
        return False
    events = r5c.list_events(sql, owner_id, run["id"])
    attempts = r5c.list_pilot_attempts(sql, owner_id, run["id"])
    if not r5_verify.identity_valid(tw, plan, run, events, attempts, registering=registering):
        return False
    if registering:
        return True
    expected = r5_verify.build_research_memo(run, plan, tw, include_numbers=plan["disclosure"]["owner_display"])
    return run.get("memo_md") == expected


def checked_result(sql, owner_id, run, plan):
    """Never report a positive summary from a record that contradicts its dependencies."""
    if run.get("phase") != "complete" or result_valid(sql, owner_id, run, plan):
        return run
    return dict(run, phase="quarantined", terminal_reason="inconsistent_evidence", memo_md=None,
                three_way=dict(three_way_match=False, quarantined=True, headline_reason="结果与冻结记录不一致"))


def _status_ladder(run_body: dict, plan_body: dict, *, live_display_ok: bool | None = None) -> list[dict]:
    ph = run_body.get("phase")
    tw = run_body.get("three_way") or {}
    adm_ok = (plan_body.get("batch_kind") == "synthetic_practice") or bool(plan_body.get("admission_id"))
    exec_done = (run_body.get("nodes") or {}).get("r3_execute", {}).get("state") == "done" and (
        (run_body.get("nodes") or {}).get("independent_ref", {}).get("state") == "done"
    )
    num_ok = bool(tw.get("three_way_match")) and ph in ("complete", "complete_with_warnings")
    plan_disp = bool((plan_body.get("disclosure") or {}).get("owner_display"))
    disc_ok = plan_disp and (live_display_ok is not False) and ph in ("complete", "complete_with_warnings")
    return [
        dict(key="method_registered", label="方法已登记", done=True),
        dict(key="permitted", label="已获许可", done=bool(adm_ok)),
        dict(key="imported", label="已导入快照", done=bool((plan_body.get("asset") or {}).get("snapshot_id"))),
        dict(key="frozen", label="已事前冻结", done=bool(plan_body.get("frozen_spec_digest"))),
        dict(key="executed", label="三路已执行", done=bool(exec_done)),
        dict(key="numerically_verified", label="三路数值核验", done=bool(num_ok)),
        dict(key="disclosure_authorized", label="允许汇总展示", done=bool(disc_ok)),
        dict(key="human_accepted", label="人工正式接纳", done=False),
    ]


def evaluate_owner_display(ledger, sql, owner_id: str, run_body: dict, plan_body: dict, *, allow_test_only_policy: bool = False) -> dict:
    """Dynamically check whether Owner may currently read numerical results vs retained historical evidence."""
    evidence_retained = bool(
        run_body.get("three_way") is not None
        or (run_body.get("nodes") or {}).get("memo_archive", {}).get("state") == "done"
        or bool(run_body.get("memo_md"))
    )
    plan_disp = bool((plan_body.get("disclosure") or {}).get("owner_display"))
    if plan_body.get("disclosure",{}).get("version")==2:
        grant=sql.execute("SELECT revoked_at,expires_at FROM data_grants WHERE id=?",(plan_body["asset"]["grant_id"],)).fetchone()
        if not grant or grant["revoked_at"] or min(grant["expires_at"],run_body["expires_at"])<=now():
            return dict(results_readable=False,evidence_retained=evidence_retained,disclosure_state="permit_closed",
                        code="PERMIT_CLOSED",reason="计算授权或研究期限已失效")
    if not plan_disp:
        return dict(
            results_readable=False,
            evidence_retained=evidence_retained,
            disclosure_state="owner_display_disabled",
            code="REAL_DISPLAY_DENIED",
            reason="当前冻结计划未授权本机汇总展示（allow_owner_display=false）；历史证据已保留，结果数值已阻断展示。",
        )
    if run_body.get("phase") == "revoked":
        return dict(
            results_readable=False,
            evidence_retained=evidence_retained,
            disclosure_state="run_revoked",
            code="RUN_REVOKED",
            reason="该试验已撤销；历史证据已保留，当前不允许读取数值结果或导出证据包。",
        )
    if plan_body.get("batch_kind") == "real_public_a0":
        ab = plan_body.get("asset") or {}
        try:
            s = Records(sql, actor_for(sql, owner_id))
            ds_row, snap_row, manifest = r_assets.load_snapshot(sql, s.actor, ab["snapshot_id"])
            r5c.real_admission_policy_check(
                ledger, sql, owner_id, ds_row, manifest,
                snapshot_id=ab["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
                admission_id=plan_body.get("admission_id"), required_action="owner_display",
                allow_test_only_policy=allow_test_only_policy,
            )
        except Problem as err:
            state_map = {
                "REAL_DISPLAY_DENIED": "owner_display_disabled",
                "REAL_ADMISSION_REVOKED": "admission_revoked",
                "REAL_ADMISSION_EXPIRED": "admission_expired",
                "REGRANT_REQUIRED_AFTER_RESTORE": "restore_regrant_required",
                "TEST_ADMISSION_FORBIDDEN": "test_admission_forbidden",
            }
            return dict(
                results_readable=False,
                evidence_retained=evidence_retained,
                disclosure_state=state_map.get(err.code, "admission_blocked"),
                code=err.code,
                reason=str(err),
            )
    return dict(
        results_readable=True,
        evidence_retained=evidence_retained,
        disclosure_state="authorized",
        code=None,
        reason="",
    )


def project_run_list_item(ledger, sql, owner_id: str, run_body: dict, plan_body: dict, *, allow_test_only_policy: bool = False) -> dict:
    """Return safe run summary item without leaking N/G/match/headline when owner display is denied."""
    disp = evaluate_owner_display(ledger, sql, owner_id, run_body, plan_body, allow_test_only_policy=allow_test_only_policy)
    if disp["results_readable"]:
        run_body = checked_result(sql, owner_id, run_body, plan_body)
    base = {
        k: run_body.get(k) for k in (
            "id", "pilot_id", "project_id", "child_id", "batch_kind", "evidence_origin",
            "admission_id", "phase", "paused", "terminal_reason", "created_at", "updated_at",
            "expires_at", "accepted", "budget_used",
        )
    }
    readable = bool(disp["results_readable"])
    tw = run_body.get("three_way") or {}
    base.update(
        results_readable=readable,
        evidence_retained=bool(disp["evidence_retained"]),
        disclosure_state=disp["disclosure_state"],
        disclosure_reason=disp["reason"],
        three_way_match=tw.get("three_way_match") if readable else None,
        headline_reason=tw.get("headline_reason") if readable else None,
        N=(tw.get("sample") or {}).get("N") if readable else None,
        G=(tw.get("sample") or {}).get("G") if readable else None,
    )
    return base


def project_run_detail(
    ledger, sql, owner_id: str, run_body: dict, plan_body: dict,
    events: list, attempts: list, dlgs: list, *, after: int = 0, allow_test_only_policy: bool = False,
) -> dict:
    """Return Owner run detail while dynamically enforcing owner_display, revoke, expiry, and post-restore gates."""
    disp = evaluate_owner_display(ledger, sql, owner_id, run_body, plan_body, allow_test_only_policy=allow_test_only_policy)
    readable = bool(disp["results_readable"])
    if readable:
        run_body = checked_result(sql, owner_id, run_body, plan_body)
    ladder = _status_ladder(run_body, plan_body, live_display_ok=readable)
    if readable:
        safe_run = dict(run_body, status_ladder=ladder)
        safe_events = events
    else:
        safe_run = dict(run_body)
        safe_run["three_way"] = None
        safe_run["memo_md"] = None
        if isinstance(safe_run.get("ref_meta"), dict):
            safe_run["ref_meta"] = {
                k: safe_run["ref_meta"].get(k) for k in ("success", "exit", "version", "elapsed", "receipt", "source_origin")
            }
        safe_run["nodes"] = {
            nk: (
                dict(nv, output={ok: ov for ok, ov in (nv.get("output") or {}).items() if ok in ("r3_phase", "main_status", "three_way_match", "accepted", "receipt", "version", "view_hash")})
                if isinstance(nv, dict) else nv
            )
            for nk, nv in (safe_run.get("nodes") or {}).items()
        }
        safe_run["status_ladder"] = ladder
        safe_events = []
        for ev in events:
            ev_c = {k: v for k, v in ev.items() if k != "payload"}
            if ev_c.get("verb") in ("verified", "quarantined"):
                ev_c["note"] = "[已脱敏：当前许可不允许展示结果数值]"
            safe_events.append(ev_c)
    return dict(
        id=run_body["id"],
        run=safe_run,
        plan=plan_body,
        events=safe_events,
        attempts=attempts,
        last_seq=events[-1]["seq"] if events else after,
        delegates=dlgs,
        drifts=_check_frozen_digests(plan_body),
        status_ladder=ladder,
        disclosure_status=disp,
    )


def _block(reason: str, *, code: str = "PILOT_BLOCKED", stage: str = "policy", detail=None, pending=None):
    return dict(
        schema="r5_pilot_preview.v1",
        status="block",
        code=code,
        stage_blocked=stage,
        reason=reason,
        detail=detail or {},
        pending_confirmations=pending or [],
        plan=None,
        expected=None,
    )


def _validate_locked_spec_request(body: dict):
    """Enforce R5-T06 locked SPEC-01/TFP_LP-PILOT contract strictly on server side."""
    if not isinstance(body, dict):
        return "请求体必须为对象"
    for k, msg in _BLOCKED_REQ_KEYS.items():
        if body.get(k):
            return msg
    if body.get("destination", "local") != "local":
        return "仅允许本机 (local) 目的地执行"
    if body.get("attempts", 1) != 1:
        return "固定试验仅允许 1 次受控尝试预算"
    if body.get("tools") is not None and list(body.get("tools")) != ["Stata", "Python"]:
        return "固定双引擎分支必须为 ['Stata', 'Python']"
    if body.get("estimator") is not None and str(body["estimator"]).strip().lower() not in ("xtreg fe", "twfe", "xtreg"):
        return f"禁止替换估计器：{body['estimator']}（固定为 xtreg, fe vce(cluster code)）"
    if body.get("fe") is not None and list(body["fe"]) != ["code", "year"]:
        return "固定效应必须同时包含企业 code 与年份 year（禁止漏年份或更换）"
    if body.get("cluster") is not None and str(body["cluster"]).strip() != "code":
        return "聚类维度必须为企业 code（禁止错聚类）"
    if body.get("outcome") is not None and str(body["outcome"]).strip() != "TFP_LP":
        return f"因变量必须固定为 TFP_LP（拒绝替换为 {body['outcome']}）"
    if body.get("exposure") is not None and str(body["exposure"]).strip() != panel.X:
        return f"核心解释变量必须固定为 {panel.X}"
    if body.get("controls") is not None and list(body["controls"]) != list(panel.C):
        return "控制变量列表及顺序必须严格匹配冻结 9 项"
    if body.get("columns") is not None and list(body["columns"]) != r5c.ALLOWED_13:
        return "授权投影列必须恰好为冻结 13 列"
    if body.get("field_mapping") is not None:
        fm = body["field_mapping"]
        if not isinstance(fm, dict):
            return "field_mapping 必须为对象"
        for val in fm.values():
            low = str(val or "").strip().lower()
            if low in r5c.FORBIDDEN_MODEL_TOKENS:
                return f"字段映射包含禁用列：{val}"
    goal = str(body.get("goal") or "").strip().lower()
    for tok, msg in _FORBIDDEN_GOAL_TOKENS:
        if tok in goal:
            return msg
    if body.get("dataset_path") or body.get("file_path") or body.get("do_file"):
        return "禁止传入本机文件路径或外部程序（仅接受已授权快照 ID）"
    return None


def _init_nodes() -> dict:
    return {
        "preflight_recheck": dict(state="waiting", role="rule", label="准入与快照复核", deps=[], attempts=0, start=None, end=None, output=None, safe_error=""),
        "r3_execute": dict(state="waiting", role="r3_engine", label="R3→R2 双引擎估计", deps=["preflight_recheck"], attempts=0, start=None, end=None, output=None, safe_error=""),
        "independent_ref": dict(state="waiting", role="reference", label="独立 Stata 18 参考", deps=["r3_execute"], attempts=0, start=None, end=None, output=None, safe_error=""),
        "three_way_verify": dict(state="waiting", role="rule", label="三路 50 项核验", deps=["r3_execute", "independent_ref"], attempts=0, start=None, end=None, output=None, safe_error=""),
        "memo_archive": dict(state="waiting", role="archive", label="备忘录与证据封存", deps=["three_way_verify"], attempts=0, start=None, end=None, output=None, safe_error=""),
    }


def _build_dag_def() -> dict:
    return {
        k: {fk: v[fk] for fk in ("role", "label", "deps")}
        for k, v in _init_nodes().items()
    }


def _find_existing_by_business_key(s, unique_key: str):
    for h in s.heads(r5c.PILOT_RUN_KIND):
        if h["body"].get("unique_business_key") == unique_key:
            return h["body"]
    return None


def preview_pilot(ledger, s, project_id: str, body: dict, *, allow_test_only_policy: bool = False) -> dict:
    """Read-only server-side preflight + R3 preview for SPEC-01/TFP_LP-PILOT (ZERO estimation, ZERO side effects)."""
    require(s.actor.kind == "owner", "仅研究空间所有者可预演面板研究试验", 403)
    proj = s.latest(r4c.PROJECT_KIND, project_id)
    require(proj is not None, "未找到研究项目", 404)

    lock_err = _validate_locked_spec_request(body)
    if lock_err:
        return _block(lock_err, code="METHOD_LOCKED", stage="method_lock")

    batch_kind = str(body.get("batch_kind") or "synthetic_practice").strip()
    if batch_kind not in ("synthetic_practice", "real_public_a0"):
        return _block(f"不支持的批次类型：{batch_kind}", code="INVALID_BATCH_KIND", stage="policy")

    admission_id = str(body.get("admission_id") or "").strip() or None
    adm_body = None
    if batch_kind == "real_public_a0" and not admission_id:
        return _block(
            "真实公开 A0 路径默认关闭。请先在本机完成来源与使用权核实、创建定向准入记录，再提交预演。",
            code="REAL_ADMISSION_REQUIRED",
            stage="admission",
            pending=[
                "Owner 本机核实数据来源、许可依据与公开非敏感 A0 范围",
                "核对 D02 文件 SHA-256、编码、字典与键无损性",
                "创建绑定当前实例与快照的 r5_admission_v1 准入批次",
            ],
        )

    grant_id = str(body.get("grant_id") or "").strip() or None
    snapshot_id = str(body.get("snapshot_id") or "").strip() or None
    sources = r_assets.list_authorized_sources(
        ledger, s, r5_admission_id=admission_id, allow_test_only_policy=allow_test_only_policy
    )
    if grant_id:
        picked = [x for x in sources if x["grant_id"] == grant_id]
    elif snapshot_id:
        picked = [x for x in sources if x["snapshot_id"] == snapshot_id and x.get("eligible")]
    else:
        picked = [x for x in sources if x.get("eligible") and (
            (batch_kind == "synthetic_practice" and x.get("synthetic") is True)
            or (batch_kind == "real_public_a0" and x.get("synthetic") is False)
        )]
    if not picked:
        return _block(
            "未找到匹配当前批次且具备本机 compute 权限与 13 列投影的快照授权（download 授权不可替代 compute）。",
            code="GRANT_REQUIRED",
            stage="grant",
        )
    if len(picked) > 1:
        return _block(
            f"检测到 {len(picked)} 个符合条件的快照授权，请明确指定 grant_id（不会自动代选）。",
            code="AMBIGUOUS_SOURCE",
            stage="grant",
            detail={"candidates": [{k: x.get(k) for k in ("grant_id", "snapshot_id", "dataset_name", "version", "synthetic")} for x in picked]},
        )
    src = picked[0]
    if not src.get("eligible"):
        return _block(src.get("ineligible_reason") or "所选快照授权不可用", code="GRANT_INELIGIBLE", stage="grant")
    if src.get("key_filters") or src.get("limit") is not None:
        return _block("本子试验仅允许全体授权行，禁止使用带 key_filters 或 limit 的授权切片", code="SLICE_FORBIDDEN", stage="scope")
    if list(src.get("allowed_columns") or []) != r5c.ALLOWED_13:
        return _block("所选授权列集合必须严格等于冻结 13 列（区分大小写及顺序）", code="COLUMNS_MISMATCH", stage="scope")

    asset_ref = dict(session_id=src["session_id"], grant_id=src["grant_id"], snapshot_id=src["snapshot_id"])
    try:
        mat = r_assets.materialize_asset_grant(
            ledger, s, s.actor, asset_ref,
            r5_admission_id=admission_id,
            allow_test_only_policy=allow_test_only_policy,
        )
    except Problem as err:
        return _block(str(err), code=err.code, stage="admission")

    is_syn = bool(mat["synthetic"])
    if batch_kind == "synthetic_practice" and not is_syn:
        return _block("真实数据快照不得登记为 synthetic_practice 练习批次", code="BATCH_KIND_MISMATCH", stage="policy")
    if batch_kind == "real_public_a0" and is_syn:
        return _block("虚构练习数据不得冒充 real_public_a0 真实批次", code="BATCH_KIND_MISMATCH", stage="policy")

    if batch_kind == "real_public_a0":
        adm_rec = s.latest(r5c.ADMISSION_KIND, admission_id)
        if not adm_rec:
            return _block("未找到定向准入记录", code="REAL_ADMISSION_MISSING", stage="admission")
        adm_body = adm_rec["body"]
        if adm_body.get("policy_test_only") and not allow_test_only_policy:
            return _block("测试策略准入记录不得用于生产请求", code="TEST_ADMISSION_FORBIDDEN", stage="admission")

    # Separate 4 identity layers strictly: NEVER compare raw 51-col file SHA-256 against 13-col projection bytes!
    source_file_sha256 = mat.get("source_file_sha256")
    source_bytes = mat.get("source_file_bytes")
    source_columns = mat.get("source_columns_count")
    projection_sha256 = mat.get("projection_sha256") or mat["view_hash"]
    projection_bytes = mat.get("projection_bytes") if mat.get("projection_bytes") is not None else len(mat["payload_bytes"])
    proj_cols = list(mat.get("allowed_columns") or [])
    if proj_cols != r5c.ALLOWED_13:
        return _block("授权投影列集合必须严格等于冻结 13 列（区分大小写及顺序）", code="COLUMNS_MISMATCH", stage="scope")
    if sha(mat["payload_bytes"]) != projection_sha256:
        return _block("授权投影字节摘要与投影视图摘要不一致", code="PROJECTION_DRIFT", stage="preflight")
    if batch_kind == "real_public_a0" and source_file_sha256 != (adm_body or {}).get("file_sha256"):
        return _block(
            "不可变源文件 SHA-256 与定向准入记录不一致（检测到原件漂移）",
            code="REAL_FILE_DRIFT",
            stage="admission",
            detail={"source_file_sha256": source_file_sha256, "admission_file_sha256": (adm_body or {}).get("file_sha256")},
        )

    # Run lossless CSV & key preflight on authorized 13-column projection bytes against projection_sha256 (ZERO estimation!)
    pf = r5_preflight.inspect_csv_bytes(mat["payload_bytes"], expected_sha256=projection_sha256)
    if not pf["ok"]:
        return _block(
            "数据预检未通过：" + "；".join(pf["issues"][:3]),
            code="PREFLIGHT_FAILED",
            stage="preflight",
            detail={"issues": pf["issues"], "warnings": pf["warnings"], "error_samples": pf.get("error_samples", [])},
        )
    if mat.get("count") is not None and pf.get("rows") != mat["count"]:
        return _block(
            f"授权投影行数漂移（预检 {pf.get('rows')} != 授权视图 {mat.get('count')}）",
            code="PROJECTION_ROW_DRIFT",
            stage="preflight",
        )
    if (pf.get("G") or 0) < 30:
        return _block(
            f"有效企业簇数不足（预检 G = {pf.get('G')} < 30 门槛）",
            code="INSUFFICIENT_CLUSTERS",
            stage="preflight",
            detail={"N": pf.get("N"), "G": pf.get("G")},
        )

    issue = r5_preflight.fixed_design_issue(mat["payload_bytes"])
    if issue:
        return _block(issue, code="DESIGN_DEFICIENT", stage="preflight")
    # Check exact R3 preview (sole coordinator -> R2 asset_twfe.v1)
    engine_seconds = body.get("engine_seconds")
    engine_seconds = r5c.DEFAULT_PILOT_ENGINE_SECONDS if engine_seconds is None else engine_seconds
    require(isinstance(engine_seconds, int) and not isinstance(engine_seconds, bool) and 10 <= engine_seconds <= 120,
            "单引擎预算须为 10 至 120 之间的整数秒", 422)
    try:
        allow_delegate_summary = r5c.strict_bool(body.get("allow_delegate_summary"), "allow_delegate_summary", default=False)
        req_owner_disp = r5c.strict_bool(body.get("allow_owner_display"), "allow_owner_display") if body.get("allow_owner_display") is not None else None
    except Problem as b_err:
        return _block(str(b_err), code=b_err.code, stage="disclosure")
    if batch_kind == "real_public_a0":
        adm_disp = bool((adm_body or {}).get("allow_owner_display"))
        if req_owner_disp is True and not adm_disp:
            return _block(
                "定向准入未授予本机汇总展示权限（allow_owner_display=false），研究计划不得擅自开启展示。",
                code="REAL_DISPLAY_DENIED",
                stage="disclosure",
            )
        owner_display = adm_disp if req_owner_disp is None else (req_owner_disp and adm_disp)
    else:
        owner_display = True if req_owner_disp is None else req_owner_disp
    if batch_kind == "real_public_a0" and allow_delegate_summary and not (adm_body or {}).get("allow_delegate_summary"):
        return _block(
            "定向准入未勾选受托汇总披露许可，无法开启 Agent 汇总读取（仍可仅读取受限状态）。",
            code="DISCLOSURE_NOT_AUTHORIZED",
            stage="disclosure",
        )

    r3_req = dict(
        goal=str(body.get("goal") or "使用双向固定效应估计 ln数字化转型 与 TFP_LP 的条件关联（SPEC-01/TFP_LP-PILOT）。").strip(),
        grant_id=src["grant_id"],
        aux_mode="builtin",
        field_mapping=body.get("field_mapping"),
    )
    r3_pv = r3_goals.build_plan_preview(
        ledger, s, r3_req,
        r5_admission_id=admission_id,
        allow_test_only_policy=allow_test_only_policy,
        engine_seconds_override=engine_seconds,
    )
    if r3_pv["status"] != "preview":
        return _block(
            r3_pv.get("reason") or r3_pv.get("question") or "底层 R3 预演未通过",
            code="R3_PREVIEW_BLOCKED",
            stage="r3_preview",
            detail=r3_pv.get("detail"),
        )

    existing_pilots = [
        x for x in r5c.list_pilots(s, project_id)
        if x.get("batch_kind") == batch_kind and x.get("child_id") == r5c.CHILD_ID
    ]
    existing_pilot_id = existing_pilots[0]["id"] if existing_pilots else None
    exp_candidates = [mat["grant_expires_at"]]
    if adm_body and adm_body.get("expires_at"):
        exp_candidates.append(adm_body["expires_at"])
    expires_at = min(exp_candidates)

    ref_sha = sha(r5c.ref_do_path().read_bytes())
    execution_trigger = str(body.get("execution_trigger") or "owner_immediate").strip()
    require(execution_trigger in ("owner_immediate", "delegate_mcp"), "execution_trigger 须为 owner_immediate 或 delegate_mcp", 422)
    purpose = str(body.get("purpose") or f"{r5c.CHILD_ID} ({batch_kind})").strip()[:160]

    # Separate business digest (without timestamps/expires) for duplicate suppression across retries/renames!
    materials=r5c.strict_bool(body.get("allow_materials"),"allow_materials",default=False)
    export=r5c.strict_bool(body.get("allow_export"),"allow_export",default=False)
    if (materials and not owner_display) or (export and not materials):
        return _block("请核对展示、材料与导出权限",stage="disclosure")
    frozen_spec_digest = r5_verify.frozen_digest(
        batch_kind, mat["evidence_origin"], mat, source_file_sha256, projection_sha256, ref_sha,
        dict(materials=materials, export=export, owner_display=owner_display, delegate_summary=allow_delegate_summary),
    )
    uniq_key = r5c.pilot_unique_key(
        snapshot_id=mat["snapshot_id"],
        frozen_spec_digest=frozen_spec_digest,
        purpose=purpose,
        batch_kind=batch_kind,
        admission_id=admission_id,
    )
    existing = _find_existing_by_business_key(s, uniq_key)

    pf_plan = dict(
        pf,
        source_file_sha256=source_file_sha256,
        source_bytes=source_bytes,
        source_columns=source_columns,
        projection_sha256=projection_sha256,
        projection_bytes=projection_bytes,
        projection_columns=len(proj_cols),
    )

    plan_body = dict(
        schema="r5_pilot_plan.v2", verification_version=2,
        project_id=project_id,
        child_id=r5c.CHILD_ID,
        parent_plan_label=r5c.PARENT_PLAN_LABEL,
        parent_ledger_sha256=r5c.PARENT_LEDGER_SHA256,
        parent_card_id="CAND-01",
        hq_status="未执行",
        soe_status="不入模",
        batch_kind=batch_kind,
        evidence_origin=mat["evidence_origin"],
        policy_test_only=bool((adm_body or {}).get("policy_test_only")),
        admission_id=admission_id,
        source_verification=(adm_body or {}).get("source_verification"),
        purpose=purpose,
        execution_trigger=execution_trigger,
        identities=dict(
            source=dict(
                sha256=source_file_sha256,
                bytes=source_bytes,
                columns=source_columns,
                rows=pf.get("rows"),
            ),
            snapshot=dict(
                dataset_id=mat["dataset"]["id"],
                dataset_name=mat["dataset"]["name"],
                snapshot_id=mat["snapshot_id"],
                snapshot_version=mat["manifest"].version,
                manifest_hash=mat["manifest_hash"],
                dictionary_hash=mat["dictionary_hash"],
            ),
            projection=dict(
                sha256=projection_sha256,
                bytes=projection_bytes,
                columns=list(proj_cols),
                columns_count=len(proj_cols),
                rows=pf.get("rows"),
            ),
        ),
        asset=dict(
            session_id=mat["session_id"],
            grant_id=mat["grant_id"],
            snapshot_id=mat["snapshot_id"],
            dataset_id=mat["dataset"]["id"],
            dataset_name=mat["dataset"]["name"],
            snapshot_version=mat["manifest"].version,
            manifest_hash=mat["manifest_hash"],
            dictionary_hash=mat["dictionary_hash"],
            view_hash=projection_sha256,
            file_sha256=source_file_sha256,
            source_bytes=source_bytes,
            source_columns=source_columns,
            projection_sha256=projection_sha256,
            projection_bytes=projection_bytes,
            projection_columns=len(proj_cols),
            grant_expires_at=mat["grant_expires_at"],
        ),
        allowed_columns=list(r5c.ALLOWED_13),
        preflight=pf_plan,
        estimator_contract=dict(
            outcome="TFP_LP",
            exposure=panel.X,
            controls=list(panel.C),
            fe=["code", "year"],
            cluster="code",
            vcov="CR1 = G/(G-1) * (N-1)/(N-K)",
            df="G-1",
            base="first retained year",
            alternative="two-sided",
            expected_direction="+",
            atol=r5_verify.ATOL,
            rtol=r5_verify.RTOL,
            min_clusters=30,
        ),
        budget=dict(
            stata_main_max=1,
            python_check_max=1,
            stata_ref_max=1,
            loo_enabled=False,
            engine_seconds=engine_seconds,
            remote_cost_usd=0.0,
            expires_at=expires_at,
        ),
        disclosure=dict(
            version=2,materials=materials,export=export,
            owner_display=owner_display,
            delegate_summary=allow_delegate_summary,
            external_llm=False,
            destination="local",
        ),
        r5_code_digest=r5c.code_digest(),
        r4_code_digest=r4c.code_digest(),
        r3_code_digest=r3c.code_digest(),
        r2_code_digest=research_flow.code(),
        ref_do_sha256=ref_sha,
        r3_request=r3_req,
        r3_expected=r3_pv["expected"],
        frozen_spec_digest=frozen_spec_digest,
        unique_business_key=uniq_key,
        dag=_build_dag_def(),
    )
    return dict(
        schema="r5_pilot_preview.v1",
        status="preview",
        plan=plan_body,
        expected=digest(plan_body),
        existing_run_id=existing["id"] if existing else None,
        existing_phase=existing["phase"] if existing else None,
        warnings=pf.get("warnings") or [],
    )


def approve_pilot(ledger, s, project_id: str, body: dict, *, allow_test_only_policy: bool = False) -> dict:
    """Single atomic approval creating one immutable pilot plan, unique R3->R2 binding, and optional delegate wait."""
    require(s.actor.kind == "owner", "仅研究空间所有者可批准面板研究试验", 403)
    req = (body or {}).get("request")
    expected = (body or {}).get("expected")
    require(isinstance(req, dict) and isinstance(expected, str), "缺少批准参数或冻结摘要", 422)

    # Check already-approved identical business plan BEFORE re-running R3/R2 preview
    # (R2 enforces once-per-snapshot, so replays with a new Idempotency-Key must deduplicate cleanly here!).
    req_del_sum = r5c.strict_bool(req.get("allow_delegate_summary"), "allow_delegate_summary", default=False)
    req_own_disp = r5c.strict_bool(req.get("allow_owner_display"), "allow_owner_display") if req.get("allow_owner_display") is not None else None
    for ph in s.heads(r5c.PILOT_PLAN_KIND):
        pb = ph["body"]
        if pb.get("project_id") == project_id and pb.get("expected") == expected and pb.get("run_id"):
            ex_run = s.latest(r5c.PILOT_RUN_KIND, pb["run_id"])
            if ex_run and (
                str(req.get("batch_kind") or "synthetic_practice") == pb.get("batch_kind")
                and str(req.get("execution_trigger") or "owner_immediate") == pb.get("execution_trigger")
                and req.get("allow_export",False)==pb["disclosure"].get("export",False)
                and req.get("allow_materials",False)==pb["disclosure"].get("materials",False)
                and req_del_sum == bool((pb.get("disclosure") or {}).get("delegate_summary"))
                and (req_own_disp is None or req_own_disp == bool((pb.get("disclosure") or {}).get("owner_display")))
                and (not req.get("grant_id") or req.get("grant_id") == (pb.get("asset") or {}).get("grant_id"))
                and (not req.get("admission_id") or req.get("admission_id") == pb.get("admission_id"))
            ):
                eb = ex_run["body"]
                return dict(
                    pilot_run_id=eb["id"],
                    plan_id=eb["plan_id"],
                    r3_task_id=eb.get("r3_task_id"),
                    r2_run_id=eb.get("r2_run_id"),
                    phase=eb["phase"],
                    deduplicated=True,
                )

    pv = preview_pilot(ledger, s, project_id, req, allow_test_only_policy=allow_test_only_policy)
    if pv["status"] != "preview":
        raise Problem(403 if pv.get("stage_blocked") in ("admission", "grant", "disclosure") else 422,
                      pv.get("code") or "PILOT_BLOCKED", pv["reason"])
    require(pv["expected"] == expected, "研究计划、数据、准入或代码摘要已变化，请重新预演", 409)

    plan_body = pv["plan"]
    # Business-key deduplication: prevent bypass by renaming, changing idempotency keys, or switching clients!
    existing = _find_existing_by_business_key(s, plan_body["unique_business_key"])
    if existing:
        return dict(
            pilot_run_id=existing["id"],
            plan_id=existing["plan_id"],
            r3_task_id=existing.get("r3_task_id"),
            r2_run_id=existing.get("r2_run_id"),
            phase=existing["phase"],
            deduplicated=True,
        )

    run_id = str(uuid.uuid4())
    plan_id = str(uuid.uuid4())
    pilot_rec = r5c.register_pilot(s, project_id, batch_kind=plan_body["batch_kind"])
    r3_res = r3_coord.approve_plan(
        ledger, s, {"request": plan_body["r3_request"], "expected": plan_body["r3_expected"]},
        r5_admission_id=plan_body.get("admission_id"),
        r5_pilot_run_id=run_id,
        allow_test_only_policy=allow_test_only_policy,
        engine_seconds_override=plan_body["budget"]["engine_seconds"],
    )
    r3_task_id = r3_res["task_id"]
    r2_run_id = r3_res["r2_run_id"]
    # Immediately pause R3 so R5 owns the exact single release point!
    r3_coord.control_task(s, r3_task_id, "pause", "等待 R5 准入与启动信号后单次放行", ledger=ledger)

    ts = now()
    eff_expires_at = min(plan_body["budget"]["expires_at"], now(r5c.MAX_PILOT_SECONDS))
    stored_plan = dict(
        plan_body,
        id=plan_id,
        pilot_id=pilot_rec["id"],
        run_id=run_id,
        r3_task_id=r3_task_id,
        r2_run_id=r2_run_id,
        approved_at=ts,
        effective_expires_at=eff_expires_at,
        expected=expected,
    )
    s.append(r5c.PILOT_PLAN_KIND, stored_plan, stream=plan_id)

    initial_phase = "awaiting_delegate" if plan_body["execution_trigger"] == "delegate_mcp" else "active"
    run_body = dict(
        schema="r5_pilot_run.v1",
        id=run_id,
        pilot_id=pilot_rec["id"],
        project_id=project_id,
        plan_id=plan_id,
        child_id=r5c.CHILD_ID,
        batch_kind=plan_body["batch_kind"],
        evidence_origin=plan_body["evidence_origin"],
        admission_id=plan_body.get("admission_id"),
        unique_business_key=plan_body["unique_business_key"],
        r3_task_id=r3_task_id,
        r2_run_id=r2_run_id,
        phase=initial_phase,
        paused=False,
        terminal_reason=None,
        delegate_trigger=None,
        nodes=_init_nodes(),
        budget_used=dict(stata_main=0, python_check=0, stata_ref=0),
        expires_at=eff_expires_at,
        three_way=None,
        memo_md=None,
        ref_meta=None,
        status_ladder=[],
        accepted=False,
        created_at=ts,
        updated_at=ts,
    )
    run_body["status_ladder"] = _status_ladder(run_body, stored_plan)
    s.append(r5c.PILOT_RUN_KIND, run_body, stream=run_id)
    r5c.append_event(
        s, run_id, "approved", "preflight_recheck",
        f"一次批准 {r5c.CHILD_ID}（{plan_body['evidence_origin']} · {'等待受托触发' if initial_phase == 'awaiting_delegate' else '自动启动'}）",
        payload={"r3_task_id": r3_task_id, "r2_run_id": r2_run_id, "frozen_spec_digest": plan_body["frozen_spec_digest"]},
    )
    return dict(
        pilot_run_id=run_id,
        plan_id=plan_id,
        r3_task_id=r3_task_id,
        r2_run_id=r2_run_id,
        phase=initial_phase,
        deduplicated=False,
    )


def trigger_delegate_execute(ledger, s, run_id: str, delegate_id: str, idempotency_key: str, *, allow_test_only_policy: bool = False) -> dict:
    """Idempotent single execution trigger issued by a restricted R5 MCP delegate."""
    rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
    require(rec is not None, "未找到面板研究试验运行", 404)
    rb = dict(rec["body"])
    plan_body = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]
    if rb.get("expires_at", "") <= now():
        raise Problem(403, "PILOT_EXPIRED", "该试验许可已过期")
    if rb["phase"] in ("revoked", "cancelled", "expired", "stopped_drift"):
        raise Problem(403, "PILOT_STOPPED", f"该试验已终止（{rb['phase']}）")
    # Unified server-side execution gate: blocks on revision lock, handoff, pause_requested,
    # pending/deferred question, or queued/running/failed/unverified precheck.
    from argoism import live_collab as _lcol
    _lcol.check_execution_gate(s, rb, plan_body, context="execute")
    # Re-check live admission & restore freshness before starting
    if plan_body.get("batch_kind") == "real_public_a0":
        ab = plan_body["asset"]
        ds_row, snap_row, manifest = r_assets.load_snapshot(s.sql, s.actor, ab["snapshot_id"])
        r5c.real_admission_policy_check(
            ledger, s.sql, s.owner, ds_row, manifest,
            snapshot_id=ab["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
            admission_id=plan_body.get("admission_id"), required_action="compute",
            allow_test_only_policy=allow_test_only_policy,
        )
    trig = rb.get("delegate_trigger")
    if trig is not None:
        if trig["delegate_id"] == delegate_id and trig["idempotency_key"] == idempotency_key:
            return dict(status="accepted_replay", pilot_run_id=run_id, phase=rb["phase"],
                        receipt_id=trig.get("receipt_id"), deduplicated=True)
        return dict(status="already_triggered", pilot_run_id=run_id, phase=rb["phase"],
                    receipt_id=trig.get("receipt_id"), deduplicated=True)
    if rb["phase"] != "awaiting_delegate":
        return dict(status="already_running_or_done", pilot_run_id=run_id, phase=rb["phase"], deduplicated=True)
    check_start(ledger, s, rb, plan_body, allow_test_only_policy=allow_test_only_policy)
    receipt_id = str(uuid.uuid4())
    rb["delegate_trigger"] = dict(
        delegate_id=delegate_id,
        idempotency_key=idempotency_key,
        receipt_id=receipt_id,
        at=now(),
    )
    rb["phase"] = "active"
    rb["updated_at"] = now()
    _save_run(s, run_id, rb, rec["id"])
    r5c.append_event(
        s, run_id, "delegate_triggered", "preflight_recheck",
        f"受托客户端触发已批准执行（{delegate_id[:8]} · receipt {receipt_id[:8]}）",
        payload={"delegate_id": delegate_id, "idempotency_key": idempotency_key, "receipt_id": receipt_id},
    )
    return dict(status="triggered", pilot_run_id=run_id, phase="active", receipt_id=receipt_id, deduplicated=False)


def control_pilot(s, run_id: str, action: str, note: str = "", *, ledger=None):
    require(s.actor.kind == "owner", "仅研究空间所有者可执行试验控制", 403)
    rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
    require(rec is not None, "未找到面板研究试验运行", 404)
    rb = dict(rec["body"])
    r3_tid = rb.get("r3_task_id")

    if action == "pause":
        require(rb["phase"] in ("active", "awaiting_delegate"), "仅进行中试验可暂停")
        if r3_tid:
            child = s.latest(r3c.TASK_KIND, r3_tid)
            require(child is not None, "受控子任务缺失", 409)
            if child["body"]["phase"] == "active":
                r3_coord.control_task(s, r3_tid, "pause", note or "R5 暂停", ledger=ledger)
        rb["paused"] = True
        rb["updated_at"] = now()
        _save_run(s, run_id, rb, rec["id"])
        r5c.append_event(s, run_id, "pause", "preflight_recheck", note or "已暂停试验（不重置预算与期限）")
        return rb

    if action == "resume":
        require(rb["phase"] in ("active", "awaiting_delegate"), "仅进行中试验可恢复")
        require(rb.get("expires_at", "") > now(), "试验许可已过期，无法恢复", 403)
        from argoism import live_collab as _lcol
        plan_rec = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])
        plan_body = plan_rec["body"] if plan_rec else None
        _lcol.check_execution_gate(s, rb, plan_body, context="resume")
        check_start(ledger, s, rb, plan_body)
        if r3_tid and (rb.get("nodes") or {}).get("preflight_recheck", {}).get("state") == "done":
            child = s.latest(r3c.TASK_KIND, r3_tid)
            require(child is not None, "受控子任务缺失", 409)
            if child["body"]["phase"] == "active":
                r3_coord.control_task(s, r3_tid, "resume", note or "R5 恢复", ledger=ledger)
        rb["paused"] = False
        rb["updated_at"] = now()
        _save_run(s, run_id, rb, rec["id"])
        r5c.append_event(s, run_id, "resume", "preflight_recheck", note or "已恢复试验推进")
        return rb

    if action in ("cancel", "revoke"):
        if rb["phase"] in r5c.TERMINAL_PHASES and rb["phase"] != "needs_reconcile":
            return rb
        target = "cancelled" if action == "cancel" else "revoked"
        if r3_tid:
            try:
                r3_coord.control_task(s, r3_tid, action, note or f"R5 {target}", ledger=ledger)
            except Problem:
                pass
        # Revoke all active R5 delegates bound to this run when owner revokes!
        if action == "revoke":
            for dh in s.heads(r5c.PILOT_DELEGATE_KIND):
                if dh["body"].get("pilot_run_id") == run_id and not dh["body"].get("revoked_at"):
                    r5c.revoke_r5_delegate(s, run_id, dh["body"]["id"])
        rb["phase"] = target
        rb["paused"] = False
        rb["terminal_reason"] = f"owner_{action}"
        rb["updated_at"] = now()
        plan_b = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]
        rb["status_ladder"] = _status_ladder(rb, plan_b)
        _save_run(s, run_id, rb, rec["id"])
        r5c.append_event(s, run_id, action, "memo_archive", note or f"负责人已{target}（后续步骤及受托读取已阻断，已存证据封存）")
        return rb

    if action == "reconcile":
        if rb["phase"] != "needs_reconcile":
            rb["_reconcile"] = dict(status="noop", reconciled=False, unresolved_attempts=[])
            return rb
        atts = r5c.list_pilot_attempts(s.sql, s.owner, run_id)
        pending = [a for a in atts if a["state"] in ("unknown", "reserved")]
        unresolved = []
        collected = 0
        for a in pending:
            if a.get("receipt_hash") and a.get("receipt_payload"):
                r5c.finish_pilot_attempt(s, a["id"], state="succeeded")
                collected += 1
            else:
                unresolved.append(dict(id=a["id"], node=a["node"], tool=a["tool"], state=a["state"]))
        if unresolved:
            msg = f"检测到 {len(unresolved)} 个未知尝试无已核验回执，保持待对账状态（禁止盲目重跑）"
            r5c.append_event(s, run_id, "reconcile_unresolved", "independent_ref", msg)
            rb["_reconcile"] = dict(status="unresolved", reconciled=False, unresolved_attempts=unresolved, message=msg)
            return rb
        rb["phase"] = "active"
        rb["terminal_reason"] = None
        rb["updated_at"] = now()
        _save_run(s, run_id, rb, rec["id"])
        r5c.append_event(s, run_id, "reconcile_collected", "independent_ref", f"仅收集 {collected} 个已核验回执，未重跑")
        rb["_reconcile"] = dict(status="collected", reconciled=True, collected_count=collected, unresolved_attempts=[])
        return rb

    raise Problem(422, "INVALID_ACTION", f"不支持的控制动作：{action}")


def _restricted_evidence_dir(ledger, run_id: str) -> Path:
    d = Path(ledger.root).resolve() / "r5_evidence" / run_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _recover_inflight(ledger, who: str, run_id: str) -> bool:
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, who))
        stuck = [a for a in r5c.list_pilot_attempts(sql, who, run_id) if a["state"] == "reserved"]
        if not stuck:
            return False
        for a in stuck:
            r5c.finish_pilot_attempt(s, a["id"], state="unknown", error="进程中断时独立参考状态未知，禁止盲目重跑，待人工对账")
        rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
        if rec and rec["body"]["phase"] == "active":
            rb = dict(rec["body"], phase="needs_reconcile", terminal_reason="inflight_attempt_unknown", updated_at=now())
            rb["nodes"]["independent_ref"].update(state="failed", safe_error="中断时状态未知，待对账")
            _save_run(s, run_id, rb, rec["id"])
            r5c.append_event(s, run_id, "needs_reconcile", "independent_ref", f"检测到 {len(stuck)} 个中断未知尝试，等待对账（未重发）")
        return True


def check_start(ledger, s, rb, plan, *, allow_test_only_policy=False):
    from .intent63 import locked
    require(not locked(s),"全局已暂停",409)
    require(rb.get("expires_at", "") > now(), "试验许可已过期", 403)
    asset = plan.get("asset") or {}
    require(all(asset.get(k) for k in ("session_id","grant_id","snapshot_id")), "缺少有效计算授权", 403)
    require(not _check_frozen_digests(plan), "冻结依赖已改变", 409)
    for k, node in (("stata_main","r3_execute"), ("python_check","r3_execute"), ("stata_ref","independent_ref")):
        used = rb["budget_used"][k]
        require(0 <= used <= 1 and not (used and rb["nodes"][node]["state"] == "waiting"), "执行预算已耗尽", 409)
    require(rb.get("r3_task_id") and rb.get("r2_run_id"), "缺少关联 R3/R2 任务，请重新预演", 409)
    mat = _recheck_live_permission(ledger, s, plan, allow_test_only_policy=allow_test_only_policy)
    if rb["nodes"]["preflight_recheck"]["state"] == "waiting":
        issue = r5_preflight.fixed_design_issue(mat["payload_bytes"])
        require(not issue, issue or "模型不可估计", 409)
    return mat


def _recheck_live_permission(ledger, s, plan_body: dict, *, allow_test_only_policy: bool = False):
    ab = plan_body["asset"]
    mat = r_assets.materialize_asset_grant(
        ledger, s, s.actor,
        {"session_id": ab["session_id"], "grant_id": ab["grant_id"], "snapshot_id": ab["snapshot_id"]},
        r5_admission_id=plan_body.get("admission_id"),
        allow_test_only_policy=allow_test_only_policy,
    )
    require(list(mat.get("allowed_columns") or []) == r5c.ALLOWED_13, "授权投影列顺序或集合漂移，已阻断继续执行", 409)
    require(mat["manifest_hash"] == ab["manifest_hash"], "快照清单摘要漂移，已阻断继续执行", 409)
    require(mat["dictionary_hash"] == ab["dictionary_hash"], "数据字典摘要漂移，已阻断继续执行", 409)
    if ab.get("file_sha256"):
        require(mat.get("source_file_sha256") == ab["file_sha256"], "源文件摘要漂移，已阻断继续执行", 409)
    require(mat["view_hash"] == ab["view_hash"] and sha(mat["payload_bytes"]) == ab["view_hash"],
            "授权投影摘要漂移，已阻断继续执行", 409)
    ids = plan_body.get("identities") or {}
    for kind, key, value in (("source","source_file_sha256",mat["source_file_sha256"]),
                             ("projection","projection_sha256",mat["view_hash"])):
        require(ab.get(key, value) == value and ids.get(kind, {}).get("sha256", value) == value,
                "冻结身份摘要不一致", 409)
    return mat


def step_pilot(ledger, who: str, run_id: str, stop: threading.Event, *, allow_test_only_policy: bool = False):
    from .intent63 import locked
    with ledger.connection() as sql:
        s = Records(sql, actor_for(sql, who))
        rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
        if locked(s) or not rec or rec["body"]["phase"] != "active":
            return
        rb = dict(rec["body"])
        plan_body = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]

    # 1) Expiry check
    if rb.get("expires_at", "") <= now():
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
            if rec and rec["body"]["phase"] == "active":
                if rec["body"].get("r3_task_id"):
                    try:
                        r3_coord.control_task(s, rec["body"]["r3_task_id"], "cancel", "R5 许可过期", ledger=ledger)
                    except Problem:
                        pass
                rb2 = dict(rec["body"], phase="expired", paused=False, terminal_reason="grant_expired", updated_at=now())
                rb2["status_ladder"] = _status_ladder(rb2, plan_body)
                _save_run(s, run_id, rb2, rec["id"])
                r5c.append_event(s, run_id, "expired", "memo_archive", "试验许可已过期，已停止")
        return

    # 2) Frozen code & ref.do drift check
    drifts = _check_frozen_digests(plan_body)
    if drifts:
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
            if rec and rec["body"]["phase"] == "active":
                if rec["body"].get("r3_task_id"):
                    try:
                        r3_coord.control_task(s, rec["body"]["r3_task_id"], "cancel", "冻结摘要漂移", ledger=ledger)
                    except Problem:
                        pass
                rb2 = dict(rec["body"], phase="stopped_drift", paused=False, terminal_reason="frozen_lock_drift",
                           drift_details=drifts, updated_at=now())
                rb2["status_ladder"] = _status_ladder(rb2, plan_body)
                _save_run(s, run_id, rb2, rec["id"])
                r5c.append_event(s, run_id, "stopped_drift", "memo_archive", f"冻结摘要漂移：{', '.join(sorted(drifts))}")
        return

    if rb.get("paused"):
        from argoism import live_collab as _lcol
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
            if rec and rec["body"].get("paused"):
                _lcol.confirm_safe_point_if_idle(s, rec["body"])
        return

    from argoism import live_collab as _lcol
    from .intent63 import locked
    with ledger.connection() as sql:
        s = Records(sql, actor_for(sql, who))
        rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
        if locked(s) or not rec or rec["body"]["phase"] != "active":
            return
        if _lcol.evaluate_execution_gate(s, rec["body"], plan_body, context="step"):
            return

    try:
        # Stage 1: Re-verify admission/grant/snapshot & single release of R3
        if rb["nodes"]["preflight_recheck"]["state"] == "waiting":
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
                if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                    return
                if _lcol.evaluate_execution_gate(s, rec["body"], plan_body, context="step"):
                    return
                rb2 = dict(rec["body"])
                ts = now()
                check_start(ledger, s, rb2, plan_body, allow_test_only_policy=allow_test_only_policy)
                r3_coord.control_task(s, rb2["r3_task_id"], "resume", "R5 准入与快照复核通过，单次放行 R3", ledger=ledger)
                rb2["nodes"]["preflight_recheck"].update(state="done", start=ts, end=ts, attempts=1, output={"view_hash": plan_body["asset"]["view_hash"]})
                rb2["nodes"]["r3_execute"].update(state="running", start=ts, attempts=1)
                rb2["updated_at"] = ts
                _save_run(s, run_id, rb2, rec["id"])
                r5c.append_event(s, run_id, "r3_released", "r3_execute", f"已单次放行 R3 任务 {rb2['r3_task_id'][:8]}（Stata 18 主估计 + Python 复算）")
            return

        # Stage 2: Monitor R3 completion (never re-runs R3!)
        if rb["nodes"]["r3_execute"]["state"] != "done":
            with ledger.connection() as sql:
                s = Records(sql, actor_for(sql, who))
                r3_t = s.latest(r3c.TASK_KIND, rb["r3_task_id"])
                r3_tb = r3_t["body"] if r3_t else None
            if not r3_tb or r3_tb["phase"] == "active":
                return
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
                if not rec or rec["body"]["phase"] != "active":
                    return
                rb2 = dict(rec["body"])
                r3_summ = r3_tb.get("summary") or {}
                r3_ok = r3_tb["phase"] in ("complete", "complete_with_warnings") and bool(r3_summ.get("reportable"))
                rb2["budget_used"]["stata_main"] = 1
                rb2["budget_used"]["python_check"] = 1
                rb2["nodes"]["r3_execute"].update(
                    state="done" if r3_ok else "failed", end=now(),
                    output={"r3_phase": r3_tb["phase"], "main_status": r3_summ.get("main_status")},
                    safe_error="" if r3_ok else (r3_summ.get("headline_reason") or r3_tb["phase"]),
                )
                if not r3_ok:
                    rb2["nodes"]["independent_ref"]["state"] = "skipped"
                    rb2["nodes"]["three_way_verify"]["state"] = "skipped"
                    rb2["nodes"]["memo_archive"].update(state="done", start=now(), end=now(), attempts=1)
                    rb2["phase"] = r3_tb["phase"] if r3_tb["phase"] in r5c.TERMINAL_PHASES else "failed"
                    rb2["terminal_reason"] = r3_tb.get("terminal_reason") or "r3_not_reportable"
                    rb2["memo_md"] = r5_verify.build_research_memo(rb2, plan_body, None, include_numbers=False)
                    rb2["status_ladder"] = _status_ladder(rb2, plan_body)
                    _save_run(s, run_id, rb2, rec["id"])
                    r5c.append_event(s, run_id, "r3_failed", "r3_execute", f"R3 终态 {rb2['phase']}（已保留失败记录，未启动独立参考）")
                    return
                rb2["updated_at"] = now()
                _save_run(s, run_id, rb2, rec["id"])
                r5c.append_event(s, run_id, "r3_done", "independent_ref", "R3→R2 双引擎估计完成，准备运行独立 Stata 18 参考")
                _lcol.confirm_safe_point_if_idle(s, rb2)
            return

        # Stage 3: Execute Independent Stata 18 reference ONCE on raw 13-col original-header CSV!
        if rb["nodes"]["independent_ref"]["state"] == "waiting":
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
                if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                    return
                if _lcol.evaluate_execution_gate(s, rec["body"], plan_body, context="step"):
                    return
                rb2 = dict(rec["body"])
                mat = _recheck_live_permission(ledger, s, plan_body, allow_test_only_policy=allow_test_only_policy)
                raw_13 = r5_preflight.build_raw_13col_csv(mat["payload_bytes"])
                in_dig = sha(raw_13)
                att_id, _ = r5c.reserve_pilot_attempt(s, run_id, "independent_ref", "stata18_ref", input_digest=in_dig)
                rb2["budget_used"]["stata_ref"] = 1
                rb2["nodes"]["independent_ref"].update(state="running", start=now(), attempts=1)
                rb2["updated_at"] = now()
                _save_run(s, run_id, rb2, rec["id"])

            def _ctrl():
                if stop.is_set():
                    return "cancelled"
                with ledger.connection() as sql_c:
                    sc = Records(sql_c, actor_for(sql_c, who))
                    cur = sc.latest(r5c.PILOT_RUN_KIND, run_id)
                    if not cur or cur["body"]["phase"] != "active":
                        return "cancelled"
                    if cur["body"].get("paused"):
                        return "paused"
                    if cur["body"].get("expires_at", "") <= now():
                        return "cancelled"
                    if plan_body.get("batch_kind") == "real_public_a0":
                        try:
                            _recheck_live_permission(ledger, sc, plan_body, allow_test_only_policy=allow_test_only_policy)
                        except Problem:
                            return "cancelled"
                return "running"

            code_lit_type = (plan_body.get("preflight") or {}).get("code_literal_type", "integer")
            ref_res = r5_verify.execute_independent_reference(
                ledger, raw_13,
                code_literal_type=code_lit_type,
                seconds=plan_body["budget"]["engine_seconds"],
                control=_ctrl,
                expected_ref_sha256=plan_body["ref_do_sha256"],
            )
            # Re-verify permission before persisting final receipt/comparison!
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
                if not rec or rec["body"]["phase"] != "active":
                    r5c.finish_pilot_attempt(s, att_id, state="cancelled", error="执行期间已撤销或停止，回执不发布")
                    return
                rb2 = dict(rec["body"])
                try:
                    _recheck_live_permission(ledger, s, plan_body, allow_test_only_policy=allow_test_only_policy)
                except Problem as err:
                    r5c.finish_pilot_attempt(s, att_id, state="failed", error=f"回执接收前许可失效：{err}")
                    rb2["phase"] = "revoked"
                    rb2["terminal_reason"] = "permission_revoked_before_receipt"
                    rb2["nodes"]["independent_ref"].update(state="failed", end=now(), safe_error=str(err)[:160])
                    rb2["status_ladder"] = _status_ladder(rb2, plan_body)
                    _save_run(s, run_id, rb2, rec["id"])
                    r5c.append_event(s, run_id, "revoked", "independent_ref", "回执接收前许可已撤销，拒绝发布")
                    return

                ok_ref = bool(ref_res.get("success") and isinstance(ref_res.get("payload"), dict))
                ref_meta = {
                    k: ref_res.get(k) for k in (
                        "success", "exit", "command", "version", "program", "input",
                        "receipt", "log_sha256", "table_bytes", "keys_bytes", "log_bytes",
                        "elapsed", "diagnosis", "source_origin",
                    )
                }
                ev_dir = _restricted_evidence_dir(ledger, run_id)
                # Persist sanitized ref receipt metadata (keys stay strictly inside Owner local evidence dir!)
                atomic_write(ev_dir / "ref_meta.json", canonical(ref_meta).encode("utf-8"))
                if ok_ref:
                    atomic_write(ev_dir / "ref_payload.json", canonical(ref_res["payload"]).encode("utf-8"))
                r5c.finish_pilot_attempt(
                    s, att_id,
                    state="succeeded" if ok_ref else "failed",
                    output_digest=ref_res.get("receipt"),
                    receipt_hash=ref_res.get("receipt"),
                    elapsed_ms=round((ref_res.get("elapsed") or 0) * 1000, 1),
                    error="" if ok_ref else str(ref_res.get("diagnosis") or "ref_failed"),
                    receipt_payload=ref_meta,
                )
                rb2["ref_meta"] = ref_meta
                rb2["nodes"]["independent_ref"].update(
                    state="done" if ok_ref else "failed", end=now(),
                    output={"receipt": ref_res.get("receipt"), "elapsed": ref_res.get("elapsed"), "version": ref_res.get("version")},
                    safe_error="" if ok_ref else str(ref_res.get("diagnosis") or "独立参考未通过"),
                )
                if not ok_ref:
                    rb2["nodes"]["three_way_verify"]["state"] = "failed"
                    rb2["nodes"]["memo_archive"].update(state="done", start=now(), end=now(), attempts=1)
                    rb2["phase"] = "failed"
                    rb2["terminal_reason"] = "independent_ref_failed"
                    rb2["memo_md"] = r5_verify.build_research_memo(rb2, plan_body, None, include_numbers=False)
                    rb2["status_ladder"] = _status_ladder(rb2, plan_body)
                    _save_run(s, run_id, rb2, rec["id"])
                    r5c.append_event(s, run_id, "ref_failed", "independent_ref", str(ref_res.get("diagnosis") or "独立参考失败"))
                    return
                rb2["updated_at"] = now()
                _save_run(s, run_id, rb2, rec["id"])
                r5c.append_event(s, run_id, "ref_done", "three_way_verify", f"独立 Stata 18 参考完成（{ref_res.get('elapsed')}s）")
                _lcol.confirm_safe_point_if_idle(s, rb2)
            return

        # Stage 4: Strict 3-way 50-item comparison + research memo + sealed evidence!
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
            if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                return
            if _lcol.evaluate_execution_gate(s, rec["body"], plan_body, context="step"):
                return
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, who))
            r2_det = r3_coord._load_r2_detail_internal(ledger, who, rb["r2_run_id"])
            st_pl = (r2_det.get("results") or {}).get("Stata", {}).get("payload")
            py_pl = (r2_det.get("results") or {}).get("Python", {}).get("payload")
            st_meta_r2 = {k: (r2_det.get("results") or {}).get("Stata", {}).get(k) for k in ("version", "elapsed", "exit", "program", "receipt")}
            py_meta_r2 = {k: (r2_det.get("results") or {}).get("Python", {}).get(k) for k in ("elapsed", "exit", "program", "receipt")}
        ev_dir = _restricted_evidence_dir(ledger, run_id)
        ref_pl = json.loads((ev_dir / "ref_payload.json").read_text("utf-8"))
        code_lit_type = (plan_body.get("preflight") or {}).get("code_literal_type", "integer")
        tw = r5_verify.compare_three_way(
            st_pl, py_pl, ref_pl,
            atol=r5_verify.ATOL, rtol=r5_verify.RTOL, min_clusters=30,
            code_literal_type=code_lit_type,
            allowed_projection=plan_body["allowed_columns"],
        )
        tw["engines"] = dict(
            stata=st_meta_r2,
            python=py_meta_r2,
            reference=rb.get("ref_meta"),
        )
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
            if not rec or rec["body"]["phase"] != "active":
                return
            try:
                _recheck_live_permission(ledger, s, plan_body, allow_test_only_policy=allow_test_only_policy)
            except Problem as err:
                rb2 = dict(rec["body"], phase="revoked", terminal_reason="permission_revoked_before_publish", updated_at=now())
                rb2["status_ladder"] = _status_ladder(rb2, plan_body)
                _save_run(s, run_id, rb2, rec["id"])
                r5c.append_event(s, run_id, "revoked", "memo_archive", f"归档前许可失效，未发布：{err}")
                return
            rb2 = dict(rec["body"])
            ts = now()
            rb2["three_way"] = tw
            ok_3 = (result_valid(sql, who, rb2, plan_body, registering=True)
                    and r5_verify.payloads_match(tw, r2_det["results"]["Stata"], r2_det["results"]["Python"], ref_pl))
            if not ok_3 and tw.get("three_way_match"):
                tw.update(three_way_match=False,quarantined=True,stage_failed="contract",headline_reason="样本、数值摘要或冻结回执不一致")
            rb2["nodes"]["three_way_verify"].update(
                state="done" if ok_3 else "failed", start=ts, end=ts, attempts=1,
                output={"three_way_match": ok_3, "max_abs_diff": tw.get("max_abs_diff"), "stage_failed": tw.get("stage_failed")},
                safe_error="" if ok_3 else str(tw.get("headline_reason") or "三路核验未通过"),
            )
            rb2["nodes"]["memo_archive"].update(state="done", start=ts, end=ts, attempts=1, output={"accepted": False})
            rb2["phase"] = "complete" if ok_3 else "quarantined"
            rb2["terminal_reason"] = None if ok_3 else f"three_way_mismatch:{tw.get('stage_failed')}"
            rb2["memo_md"] = r5_verify.build_research_memo(
                rb2, plan_body, tw,
                include_numbers=bool((plan_body.get("disclosure") or {}).get("owner_display")),
            )
            rb2["status_ladder"] = _status_ladder(rb2, plan_body)
            rb2["updated_at"] = ts
            _save_run(s, run_id, rb2, rec["id"])
            inc_num = bool((plan_body.get("disclosure") or {}).get("owner_display"))
            r5c.append_event(
                s, run_id, "verified" if ok_3 else "quarantined", "memo_archive",
                (tw.get("headline_reason") or rb2["phase"]) if inc_num else "已完成核验与证据封存（本机汇总展示未授权）",
                payload={"three_way_match": ok_3,
                         **({"max_abs_diff": tw.get("max_abs_diff")} if inc_num else {}),
                         **({"result_digest": digest(tw)} if ok_3 else {})},
            )
    except Exception as exc:
        logging.exception("R5 pilot %s", run_id)
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
            if rec and rec["body"]["phase"] == "active":
                rb2 = dict(rec["body"], phase="failed", terminal_reason="r5_coordinator_error", updated_at=now())
                rb2["nodes"]["memo_archive"]["safe_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
                rb2["status_ladder"] = _status_ladder(rb2, plan_body)
                _save_run(s, run_id, rb2, rec["id"])
                r5c.append_event(s, run_id, "failed", "memo_archive", f"R5 协调异常（{type(exc).__name__}）")


def get_r2_branch_states(ledger, who: str, r2_run_id: str | None) -> dict | None:
    """Return strictly non-secret live R2 parallel branch states (Stata & Python) for the Live execution tree."""
    if not r2_run_id:
        return None
    try:
        r2_det = r3_coord._load_r2_detail_internal(ledger, who, r2_run_id)
    except Exception:
        return None
    nodes = (r2_det.get("state") or {}).get("nodes") or {}
    results = r2_det.get("results") or {}
    out = {}
    for branch in ("Stata", "Python"):
        nd = nodes.get(branch)
        if not isinstance(nd, dict):
            continue
        res = results.get(branch) or {}
        out[branch] = dict(
            state=nd.get("state") or "waiting",
            start=nd.get("start"),
            end=nd.get("end"),
            attempt=nd.get("attempt"),
            error=str(nd.get("error") or "")[:160],
            elapsed=res.get("elapsed"),
            version=res.get("version"),
            exit=res.get("exit"),
            receipt=res.get("receipt"),
            status="done" if nd.get("state") == "done" else (nd.get("state") or "waiting"),
        )
    return out or None


def build_bundle_bytes(ledger, sql, owner_id: str, run_id: str, *, allow_test_only_policy: bool = False) -> bytes:
    """Build sanitized offline-verifiable zip evidence bundle (ZERO raw keys, paths, tokens, or padding cols)."""
    s = Records(sql, actor_for(sql, owner_id))
    rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
    require(rec is not None, "未找到面板研究试验运行", 404)
    rb = rec["body"]
    pl = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]
    disp = evaluate_owner_display(ledger, sql, owner_id, rb, pl, allow_test_only_policy=allow_test_only_policy)
    if not disp["results_readable"]:
        raise Problem(403, disp["code"] or "REAL_DISPLAY_DENIED", disp["reason"])
    if pl.get("disclosure",{}).get("version")==2:
        require(pl["disclosure"]["export"],"未批准本机导出",403)
    events = r5c.list_events(sql, owner_id, run_id, 0)
    attempts = r5c.list_pilot_attempts(sql, owner_id, run_id)
    safe_plan = r5c.sanitize_pilot_plan_for_delegate(pl)
    ab = pl.get("asset") or {}
    idents = dict(safe_plan.get("identities") or {})
    tw_sample = ((rb.get("three_way") or {}).get("sample")) or {}
    if tw_sample:
        idents["final_sample"] = {
            k: tw_sample.get(k) for k in ("N", "G", "df", "complete", "rounds", "years", "base", "ascii_lf_key_sha256", "sample_sha256")
        }
        idents["final_sample"]["sample_sha256"] = tw_sample.get("internal_sample_sha256")
    safe_plan["preflight_summary"]["missing"] = pl["preflight"].get("missing", {})
    safe_plan.update(
        identities=idents,
        verification_version=pl.get("verification_version", 1),
        pilot_run_id=rb["id"],
        reference_key_sha256=pl["preflight"]["reference_key_sha256"],
        frozen_spec_digest=pl.get("frozen_spec_digest"),
        ref_do_sha256=pl.get("ref_do_sha256"),
        r5_code_digest=pl.get("r5_code_digest"),
        r4_code_digest=pl.get("r4_code_digest"),
        r3_code_digest=pl.get("r3_code_digest"),
        r2_code_digest=pl.get("r2_code_digest"),
        asset_digests={
            k: ab.get(k) for k in (
                "snapshot_id", "manifest_hash", "dictionary_hash", "view_hash",
                "file_sha256", "source_bytes", "source_columns", "projection_sha256", "projection_bytes", "projection_columns",
            )
        },
    )
    summary_obj = dict(
        schema="r5_bundle_summary.v2",
        pilot_run_id=rb["id"],
        child_id=rb["child_id"],
        batch_kind=rb["batch_kind"],
        evidence_origin=rb["evidence_origin"],
        phase=rb["phase"],
        accepted=False,
        identities=idents,
        status_ladder=_status_ladder(rb, pl, live_display_ok=True),
        budget_used=rb.get("budget_used"),
        terminal_reason=rb.get("terminal_reason"),
    )
    files = {
        "summary.json": canonical(summary_obj),
        "plan.json": canonical(safe_plan),
        "three-way.json": canonical(rb.get("three_way") or {}),
        "memo.md": r5_verify.sanitize_text_no_paths(rb.get("memo_md") or ""),
        "events.jsonl": "".join(canonical(e) + "\n" for e in events),
        "attempts.jsonl": "".join(canonical({k: v for k, v in a.items() if k != "receipt_payload"}) + "\n" for a in attempts),
    }
    manifest = {k: sha(v.encode("utf-8")) for k, v in files.items()}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", canonical(manifest))
        for k, v in files.items():
            zf.writestr(k, v)
    return buf.getvalue()


def start(ledger):
    """Background R5 pilot coordinator loop; crash recovery strictly marks unknown instead of blind rerun."""
    stop = threading.Event()
    recovered = set()

    def loop():
        while not stop.wait(0.35):
            try:
                with ledger.connection() as sql:
                    rows = sql.execute(
                        """SELECT owner_id, stream FROM mixed_records e
                           WHERE kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
                           AND json_extract(body,'$.phase')='active'""",
                        (r5c.PILOT_RUN_KIND,),
                    ).fetchall()
                for who, rid in rows:
                    if stop.is_set():
                        break
                    if rid not in recovered:
                        recovered.add(rid)
                        if _recover_inflight(ledger, who, rid):
                            continue
                    step_pilot(ledger, who, rid, stop)
            except Exception:
                logging.exception("R5 pilot coordinator loop")

    t = threading.Thread(target=loop, daemon=True)
    t.start()

    def close():
        stop.set()
        t.join(5)

    return close
