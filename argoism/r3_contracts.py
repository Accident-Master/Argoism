"""Versioned R3 contracts, immutable record kinds, persistent attempts, R3 delegate auth, and disclosure helpers."""
import hashlib
from pathlib import Path
import secrets
import uuid

from argoism.core import Problem, canonical, digest, now, sha
from argoism.mixed_records import Records
from argoism.study_service import require

SCHEMA_VERSION = "r3.v1"
GOAL_KIND = "r3_goal_v1"
PLAN_KIND = "r3_plan_v1"
TASK_KIND = "r3_task_v1"
EVENT_KIND = "r3_event_v1"
REPORT_KIND = "r3_report_v1"
DELEGATE_KIND = "r3_delegate_v1"
RECEIPT_KIND = "r3_receipt_v1"
ATTEMPT_KIND = "r3_attempt_v1"

DEFAULT_PARALLEL = 3
DEFAULT_ENGINE_SECONDS = 45
DEFAULT_LOO_SECONDS = 45
DEFAULT_LOO_MAX_ENTITIES = 60
DEFAULT_MODEL_CALLS = 1
DEFAULT_RETRIES = 2
MIN_DISCLOSURE_CLUSTERS = 30

# Agent auxiliary menus strictly separated from pre-registered mandatory LOO!
TWFE_AUX_MENU = {
    "reconcile_missing_and_singletons": "reconcile missing and singleton pruning losses against canonical input",
    "verify_dual_engine_sample_summary": "verify exact dual-engine sample key parity, clusters, df, and tolerance margins",
}
SEN_AUX_MENU = {
    "audit_sen_pair_coverage": "audit valid rows, tied-X excluded pairs, and effective Sen pair count",
    "summarize_sen_distribution": "compute anonymized quantile summary and spread check for Sen X and Y",
}
AUX_TOOL_MENU = {**TWFE_AUX_MENU}  # Backward compatibility alias for TWFE default reference
AUX_TOOL_LABELS = {
    "reconcile_missing_and_singletons": "缺失与单例流失勾稽",
    "verify_dual_engine_sample_summary": "双引擎样本与簇数核对",
    "audit_sen_pair_coverage": "Sen 配对覆盖与同值 X 核对",
    "summarize_sen_distribution": "Sen 变量分布摘要",
}
ALLOWED_DELEGATE_ACTIONS = {"read", "claim", "submit", "cancel", "report"}
TERMINAL_PHASES = {
    "complete", "complete_with_warnings", "failed", "quarantined",
    "cancelled", "revoked", "expired", "needs_reconcile", "stopped_drift",
}
HERE = Path(__file__).resolve().parent


def aux_menu_for(method_kind):
    return dict(SEN_AUX_MENU) if method_kind == "sen" else dict(TWFE_AUX_MENU)


def code_digest():
    """Digest strictly over r3_*.py modules so V2 (harness*.py) and R2 (research_*.py) digests stay cleanly separated."""
    return digest({p.name: sha(p.read_bytes()) for p in sorted(HERE.glob("r3_*.py"))})


def new_token():
    raw = secrets.token_urlsafe(32)
    return raw, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def token_sha256(token):
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def issue_r3_delegate(s, task_id, *, allowed_nodes, allowed_actions, expires_at, label="R3 Delegate", disclosure_scope="summary"):
    """Create a task-scoped R3 delegation record completely separate from Owner or V2 tokens."""
    require(s.actor.kind == "owner", "仅研究空间所有者可签发 R3 委托", 403)
    task = s.latest(TASK_KIND, task_id)
    require(task is not None, "未找到指定 R3 任务", 404)
    actions = sorted({str(a).strip() for a in (allowed_actions or []) if str(a).strip()})
    require(bool(actions) and set(actions) <= ALLOWED_DELEGATE_ACTIONS, "R3 委托包含不支持的动作范围")
    require(disclosure_scope in ("summary", "status_only"), "不支持的委托披露范围")
    raw_tok, tok_hash = new_token()
    dlg_id = str(uuid.uuid4())
    body = dict(
        schema="r3_delegate.v1",
        id=dlg_id,
        task_id=task_id,
        owner_id=s.owner,
        token_digest=tok_hash,
        label=str(label)[:80],
        allowed_nodes=sorted({str(n).strip() for n in (allowed_nodes or []) if str(n).strip()}),
        allowed_actions=actions,
        disclosure_scope=disclosure_scope,
        created_at=now(),
        expires_at=expires_at,
        revoked_at=None,
    )
    rec = s.append(DELEGATE_KIND, body, stream=dlg_id)
    return dict(delegate_id=rec["stream"], delegate_token=raw_tok, token_digest=tok_hash,
                task_id=task_id, allowed_nodes=body["allowed_nodes"],
                allowed_actions=actions, expires_at=expires_at, disclosure_scope=disclosure_scope)


def revoke_r3_delegate(s, task_id, dlg_id):
    require(s.actor.kind == "owner", "仅研究空间所有者可撤销 R3 委托", 403)
    cur = s.latest(DELEGATE_KIND, dlg_id)
    require(cur is not None and cur["body"].get("task_id") == task_id, "未找到该任务绑定的 R3 委托", 404)
    if cur["body"].get("revoked_at"):
        return cur
    updated = dict(cur["body"], revoked_at=now())
    return s.append(DELEGATE_KIND, updated, stream=dlg_id, previous=cur["id"])


def resolve_r3_delegate(sql, header, task_id, action, *, node=None):
    """Verify an R3-scoped delegate Bearer token against task, expiry, revocation, action, and node."""
    if not header or not header.startswith("Bearer ") or not 20 <= len(header[7:]) <= 150:
        raise Problem(401, "ACCESS_DENIED", "缺少有效的 R3 委托令牌")
    tok_hash = token_sha256(header[7:])
    from argoism.mixed_records import unpack
    rows = sql.execute(
        """SELECT * FROM mixed_records e
           WHERE kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
           AND json_extract(body,'$.token_digest')=?""",
        (DELEGATE_KIND, tok_hash),
    ).fetchall()
    if not rows:
        raise Problem(401, "ACCESS_DENIED", "无效的 R3 委托令牌")
    rec = unpack(rows[0])
    b = rec["body"]
    if b.get("revoked_at"):
        raise Problem(403, "DELEGATE_REVOKED", "该 R3 委托已撤销")
    if b.get("expires_at") <= now():
        raise Problem(403, "DELEGATE_EXPIRED", "该 R3 委托已过期")
    if b.get("task_id") != task_id:
        raise Problem(403, "DELEGATE_CROSS_TASK", "委托未绑定到当前研究任务")
    if action not in (b.get("allowed_actions") or []):
        raise Problem(403, "DELEGATE_ACTION_DENIED", f"委托未获准执行动作：{action}")
    if node is not None and b.get("allowed_nodes") and node not in b["allowed_nodes"]:
        raise Problem(403, "DELEGATE_NODE_DENIED", f"委托未获准操作节点：{node}")
    return rec


def append_event(s, task_id, verb, node, note, *, payload=None):
    """Append an immutable versioned task_event.v1 record with monotonic seq."""
    latest = s.latest(EVENT_KIND, task_id)
    seq = (latest["version"] + 1) if latest else 1
    body = dict(
        schema="task_event.v1",
        seq=seq,
        task_id=task_id,
        at=now(),
        verb=str(verb),
        node=str(node),
        note=str(note)[:400],
    )
    if payload is not None:
        body["payload"] = payload
    return s.append(EVENT_KIND, body, stream=task_id, previous=latest["id"] if latest else None)


def list_events(sql, owner_id, task_id, after=0):
    from argoism.mixed_records import unpack
    rows = sql.execute(
        """SELECT * FROM mixed_records
           WHERE owner_id=? AND kind=? AND stream=? AND version>?
           ORDER BY version ASC""",
        (owner_id, EVENT_KIND, task_id, max(0, int(after))),
    ).fetchall()
    return [unpack(r)["body"] for r in rows]


def compute_action_key(task_id, node, tool, input_digest=None):
    """Deterministic persistent identity key binding task, node, action/tool, and frozen input digest."""
    return digest({
        "task_id": str(task_id),
        "node": str(node),
        "tool": str(tool),
        "input_digest": str(input_digest or ""),
    })


def find_attempt_by_action(sql, owner_id, task_id, action_key):
    """Return latest attempt row matching persistent action_key (across all states), if any."""
    from argoism.mixed_records import unpack
    rows = sql.execute(
        """SELECT * FROM mixed_records e
           WHERE owner_id=? AND kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
           AND json_extract(body,'$.task_id')=?
           AND json_extract(body,'$.action_key')=?
           ORDER BY created_at DESC""",
        (owner_id, ATTEMPT_KIND, task_id, action_key),
    ).fetchall()
    return unpack(rows[0])["body"] if rows else None


def reserve_attempt(s, task_id, node, tool, *, attempt_no=1, budget_field=None, input_digest=None, action_key=None):
    """Persist a pre-execution attempt reservation with unique action_key so crashes never cause silent reruns."""
    akey = action_key or compute_action_key(task_id, node, tool, input_digest)
    existing = find_attempt_by_action(s.sql, s.owner, task_id, akey)
    if existing is not None:
        raise Problem(
            409,
            "DUPLICATE_ACTION_ATTEMPT",
            f"动作 {node}/{tool} 已存在尝试记录（状态：{existing['state']}），禁止重复登记或重发",
        )
    # Also guard against legacy attempts without action_key matching the exact (task_id, node, tool)
    for prev in list_attempts(s.sql, s.owner, task_id):
        if not prev.get("action_key") and prev.get("node") == node and prev.get("tool") == tool:
            raise Problem(
                409,
                "DUPLICATE_ACTION_ATTEMPT",
                f"动作 {node}/{tool} 已存在历史尝试记录（状态：{prev['state']}），禁止重复登记或重发",
            )
    att_id = str(uuid.uuid4())
    body = dict(
        schema="r3_attempt.v1",
        id=att_id,
        task_id=task_id,
        node=node,
        tool=tool,
        action_key=akey,
        attempt_no=attempt_no,
        state="reserved",
        budget_field=budget_field,
        input_digest=input_digest,
        output_digest=None,
        receipt_hash=None,
        start=now(),
        end=None,
        elapsed_ms=None,
        error="",
    )
    rec = s.append(ATTEMPT_KIND, body, stream=att_id)
    return att_id, rec["body"]


def record_receipt(s, task_id, node, tool, *, attempt_id, input_digest, output_digest, receipt_hash, payload, receipt_type):
    """Persist an immutable verified receipt bound to one attempt for collect-only reconcile."""
    body = dict(
        schema="r3_receipt.v1",
        receipt_type=receipt_type,
        task_id=task_id,
        node=node,
        tool=tool,
        attempt_id=attempt_id,
        input_digest=input_digest,
        output_digest=output_digest,
        receipt_hash=receipt_hash,
        payload=payload,
        recorded_at=now(),
    )
    return s.append(RECEIPT_KIND, body, stream=attempt_id)["body"]


def find_verified_receipt(sql, owner_id, attempt, *, plan_body=None, task_body=None):
    """Look up and independently verify a persisted receipt matching an unknown/reserved attempt.

    Strictly read-only: NEVER executes models, tools, or engines. Returns verified receipt body or None.
    """
    from argoism import r3_aux_tools
    from argoism.mixed_records import unpack

    rows = sql.execute(
        """SELECT * FROM mixed_records e
           WHERE owner_id=? AND kind=? AND stream=?
           AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)""",
        (owner_id, RECEIPT_KIND, attempt["id"]),
    ).fetchall()
    if not rows:
        return None
    rec = unpack(rows[0])["body"]
    if rec.get("schema") != "r3_receipt.v1":
        return None
    for k in ("task_id", "node", "tool", "input_digest"):
        if attempt.get(k) is not None and rec.get(k) != attempt.get(k):
            return None
    if rec.get("attempt_id") != attempt.get("id"):
        return None
    payload = rec.get("payload")
    rtype = rec.get("receipt_type")
    if rtype == "aux_selection":
        if not isinstance(payload, dict):
            return None
        sel_tool = payload.get("selected_tool")
        r_hash = payload.get("receipt_hash")
        if not sel_tool or not r_hash or r_hash != rec.get("receipt_hash"):
            return None
        if digest(sel_tool) != rec.get("output_digest"):
            return None
        if plan_body and sel_tool not in aux_menu_for(plan_body.get("method_kind")):
            return None
        return rec
    if rtype == "aux_execution":
        if not isinstance(payload, dict) or not plan_body or not task_body:
            return None
        expected_tool = attempt["tool"].split(":", 1)[1] if str(attempt.get("tool", "")).startswith("exec:") else payload.get("tool")
        ok, _reason, _det = r3_aux_tools.verify_aux_execution_receipt(
            payload,
            expected_method_kind=plan_body.get("method_kind"),
            expected_tool=expected_tool,
            expected_view_hash=(plan_body.get("summary_card") or {}).get("view_hash"),
            expected_r2_run_id=task_body.get("r2_run_id"),
        )
        if not ok:
            return None
        if payload.get("receipt_hash") != rec.get("receipt_hash") or payload.get("output_digest") != rec.get("output_digest"):
            return None
        return rec
    if rtype == "loo_batch":
        if not isinstance(payload, dict):
            return None
        safe_loo = sanitize_loo_summary(payload)
        if not safe_loo or not safe_loo.get("receipt_sha256"):
            return None
        if safe_loo.get("receipt_sha256") != rec.get("receipt_hash"):
            return None
        if digest(safe_loo) != rec.get("output_digest"):
            return None
        return rec
    return None


def finish_attempt(s, att_id, *, state, output_digest=None, receipt_hash=None, elapsed_ms=None, error=""):
    cur = s.latest(ATTEMPT_KIND, att_id)
    if not cur:
        return None
    updated = dict(
        cur["body"],
        state=state,
        output_digest=output_digest,
        receipt_hash=receipt_hash,
        end=now(),
        elapsed_ms=elapsed_ms,
        error=str(error or "")[:240],
    )
    return s.append(ATTEMPT_KIND, updated, stream=att_id, previous=cur["id"])["body"]


def list_attempts(sql, owner_id, task_id):
    from argoism.mixed_records import unpack
    rows = sql.execute(
        """SELECT * FROM mixed_records e
           WHERE owner_id=? AND kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
           AND json_extract(body,'$.task_id')=?
           ORDER BY created_at ASC""",
        (owner_id, ATTEMPT_KIND, task_id),
    ).fetchall()
    return [unpack(r)["body"] for r in rows]


def sanitize_loo_summary(loo):
    """Unified LOO disclosure policy: hides ALL invertible batch numbers whenever ANY subset falls below min_clusters."""
    if not isinstance(loo, dict):
        return None
    can_disclose = bool(loo.get("disclosure_allowed")) and int(loo.get("restricted_count") or 0) == 0
    return dict(
        algorithm=loo.get("algorithm"),
        status=loo.get("status"),
        main_engine=loo.get("main_engine") or "Stata",
        main_status=loo.get("main_status") or "verified",
        planned_entities=loo.get("planned_entities"),
        succeeded=loo.get("succeeded"),
        failed=loo.get("failed"),
        restricted_count=int(loo.get("restricted_count") or 0),
        coverage_complete=bool(loo.get("coverage_complete")),
        disclosure_allowed=can_disclose,
        disclosure_reason=None if can_disclose else (
            loo.get("disclosure_reason") or "部分留一子样本经单例迭代后有效簇数低于披露门槛 30，默认隐藏批次数值汇总"
        ),
        min_b=loo.get("min_b") if can_disclose else None,
        max_b=loo.get("max_b") if can_disclose else None,
        max_abs_delta=loo.get("max_abs_delta") if can_disclose else None,
        sign_changes=loo.get("sign_changes") if can_disclose else None,
        elapsed_ms=loo.get("elapsed_ms"),
        note=loo.get("note"),
        receipt_sha256=loo.get("receipt_sha256"),
    )


def redact_task_for_default_api(task_body):
    """Apply unified disclosure policy to default API / report / bundle views (never leaks restricted LOO floats)."""
    tb = dict(task_body)
    if isinstance(tb.get("loo_result"), dict):
        if not tb["loo_result"].get("disclosure_allowed") or int(tb["loo_result"].get("restricted_count") or 0) > 0:
            tb["loo_result"] = sanitize_loo_summary(tb["loo_result"])
    if isinstance(tb.get("summary"), dict) and isinstance(tb["summary"].get("loo"), dict):
        loo = tb["summary"]["loo"]
        if not loo.get("disclosure_allowed") or int(loo.get("restricted_count") or 0) > 0:
            tb["summary"] = dict(tb["summary"], loo=sanitize_loo_summary(loo))
    return tb


def sanitize_task_for_delegate(task_body, plan_body, *, disclosure_scope="summary"):
    """Narrow delegate projection: strips raw keys, entity_map, paths, logs, tokens, and restricted/blocked floats."""
    nodes = {}
    for k, n in (task_body.get("nodes") or {}).items():
        nodes[k] = dict(
            state=n.get("state"),
            role=n.get("role"),
            decision_kind=n.get("decision_kind"),
            start=n.get("start"),
            end=n.get("end"),
            attempts=n.get("attempts", 0),
            error=n.get("safe_error") or "",
        )
    out = dict(
        schema="r3_delegate_view.v1",
        task_id=task_body["id"],
        plan_id=task_body["plan_id"],
        phase=task_body["phase"],
        paused=bool(task_body.get("paused")),
        pause_requested=bool(task_body.get("pause_requested")),
        terminal_reason=task_body.get("terminal_reason"),
        r2_run_id=task_body.get("r2_run_id"),
        method_kind=plan_body.get("method_kind"),
        budget=task_body.get("budget"),
        nodes=nodes,
        aux_menu=aux_menu_for(plan_body.get("method_kind")),
    )
    if disclosure_scope != "summary":
        return out
    summary = task_body.get("summary") or {}
    out["reportable"] = bool(summary.get("reportable"))
    out["quarantined"] = bool(summary.get("quarantined"))
    out["main_status"] = summary.get("main_status")
    out["aux_status"] = summary.get("aux_status")
    out["needs_reconcile"] = bool(summary.get("needs_reconcile"))
    out["overall_complete"] = bool(summary.get("overall_complete")) if "overall_complete" in summary else (task_body.get("phase") == "complete")
    out["aux_verification_error"] = summary.get("aux_verification_error")
    out["headline_reason"] = summary.get("headline_reason")
    out["difference_keys"] = sorted(summary.get("difference_keys") or [])
    if summary.get("reportable") and not summary.get("quarantined"):
        if summary.get("method_kind") == "twfe":
            st_g = (summary.get("sample") or {}).get("G")
            if isinstance(st_g, int) and not isinstance(st_g, bool) and st_g >= MIN_DISCLOSURE_CLUSTERS:
                out["aggregate"] = dict(
                    primary_engine="Stata",
                    N=(summary.get("sample") or {}).get("N"),
                    G=st_g,
                    core=summary.get("core"),
                    direction=summary.get("direction"),
                    significance=summary.get("significance"),
                    significance_disagreement=bool(summary.get("significance_disagreement")),
                    significance_note=summary.get("significance_note"),
                )
        elif summary.get("method_kind") == "sen":
            out["aggregate"] = dict(
                primary_engine="Python",
                N=(summary.get("sample") or {}).get("valid_obs"),
                pairs=(summary.get("sample") or {}).get("pairs"),
                slope=summary.get("sen_slope"),
            )
    if summary.get("loo") is not None:
        out["leave_one_out"] = sanitize_loo_summary(summary["loo"])
    if summary.get("aux_decision") is not None:
        ad = summary["aux_decision"]
        out["aux_decision"] = dict(
            decision_kind=ad.get("decision_kind"),
            selected_tool=ad.get("selected_tool"),
            source=ad.get("source"),
            receipt_hash=ad.get("receipt_hash"),
        )
    if summary.get("aux_execution") is not None:
        ae = summary["aux_execution"]
        out["aux_execution"] = dict(
            tool=ae.get("tool"),
            tool_version=ae.get("tool_version"),
            status=ae.get("status"),
            verdict=ae.get("verdict"),
            elapsed_ms=ae.get("elapsed_ms"),
            receipt_hash=ae.get("receipt_hash"),
            evidence_id=ae.get("evidence_id"),
            summary=ae.get("safe_summary"),
        )
    return out
