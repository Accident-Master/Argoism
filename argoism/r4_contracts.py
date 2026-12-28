"""Versioned R4 contracts, immutable record kinds, post-restore grant guard, R4 delegate auth, and attempt/receipt helpers."""
import hashlib
from pathlib import Path
import json
import secrets
import uuid

from argoism.core import Problem, digest, now, sha
from argoism.study_service import require

SCHEMA_VERSION = "r4.v1"
PROJECT_KIND = "r4_project_v1"
SOURCE_BLOB_KIND = "r4_source_blob_v1"
REFERENCE_KIND = "r4_reference_v1"
MEMORY_KIND = "r4_memory_v1"
METHOD_NOTE_KIND = "r4_method_note_v1"
CONTEXT_KIND = "r4_context_v1"
ROUND_PLAN_KIND = "r4_round_plan_v1"
ROUND_KIND = "r4_round_v1"
EVENT_KIND = "r4_event_v1"
COMPARISON_KIND = "r4_comparison_v1"
CLAIM_KIND = "r4_claim_v1"
DELEGATE_KIND = "r4_delegate_v1"
ATTEMPT_KIND = "r4_attempt_v1"
RECEIPT_KIND = "r4_receipt_v1"

MEMORY_TYPES = {
    "verified_fact": "已核验事实",
    "researcher_decision": "研究者决定",
    "failure_lesson": "失败经验",
    "candidate_explanation": "候选解释",
}
REF_ROLES = {"literature", "theory", "data_snapshot", "method", "r3_report"}
REVIEW_MENU = {
    "verify_cross_round_consistency": "verify comparability, sample keys, units, and evidence references across rounds",
    "audit_citation_and_boundary_tags": "audit verbatim PDF/theory excerpts, inert-source flags, and inference boundaries",
}
REVIEW_TOOL_LABELS = {
    "verify_cross_round_consistency": "跨轮次口径与证据核对",
    "audit_citation_and_boundary_tags": "引文定位与识别边界核对",
}
ALLOWED_DELEGATE_ACTIONS = {"read", "claim", "submit", "cancel", "report"}
TERMINAL_PHASES = {
    "complete", "complete_with_warnings", "failed", "quarantined",
    "cancelled", "revoked", "expired", "needs_reconcile", "stopped_drift",
}
DEFAULT_PARALLEL = 2
DEFAULT_MODEL_CALLS = 1
DEFAULT_RETRIES = 1
MIN_DISCLOSURE_CLUSTERS = 30
HERE = Path(__file__).resolve().parent


def code_digest():
    """Digest strictly over r4_*.py modules, cleanly separate from V2/R2/R3 digests."""
    return digest({p.name: sha(p.read_bytes()) for p in sorted(HERE.glob("r4_*.py"))})


def restore_marker(ledger):
    """Return restore metadata written by backups.restore_instance if this instance was restored from backup."""
    marker = Path(ledger.root) / "r4_restored.json"
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("restored_at") else None
    except Exception:
        return {"restored_at": "9999-12-31T23:59:59+00:00", "backup_id": "corrupt_marker"}


def require_post_restore_grant(ledger, grant_created_at):
    """Enforce that grants created prior to a backup restore CANNOT be reused for new R4 execution."""
    rm = restore_marker(ledger)
    if not rm:
        return True, None
    restored_at = str(rm.get("restored_at") or "")
    if not grant_created_at or str(grant_created_at) <= restored_at:
        return False, "该实例由备份恢复，历史报告与来源可读，但执行新研究须在恢复后重新授予本机 compute 权限。"
    return True, None


def new_token():
    raw = secrets.token_urlsafe(32)
    return raw, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def token_sha256(token):
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def issue_r4_delegate(s, project_id, round_id, *, allowed_nodes, allowed_actions, expires_at, label="R4 Delegate", disclosure_scope="summary"):
    require(s.actor.kind == "owner", "仅研究空间所有者可签发 R4 委托", 403)
    rnd = s.latest(ROUND_KIND, round_id)
    require(rnd is not None and rnd["body"].get("project_id") == project_id, "未找到该项目下的指定 R4 轮次", 404)
    actions = sorted({str(a).strip() for a in (allowed_actions or []) if str(a).strip()})
    require(bool(actions) and set(actions) <= ALLOWED_DELEGATE_ACTIONS, "R4 委托包含不支持的动作范围")
    require(disclosure_scope in ("summary", "status_only"), "不支持的委托披露范围")
    raw_tok, tok_hash = new_token()
    dlg_id = str(uuid.uuid4())
    body = dict(
        schema="r4_delegate.v1",
        id=dlg_id,
        project_id=project_id,
        round_id=round_id,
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
    return dict(
        delegate_id=rec["stream"],
        delegate_token=raw_tok,
        token_digest=tok_hash,
        project_id=project_id,
        round_id=round_id,
        allowed_nodes=body["allowed_nodes"],
        allowed_actions=actions,
        expires_at=expires_at,
        disclosure_scope=disclosure_scope,
    )


def revoke_r4_delegate(s, round_id, dlg_id):
    require(s.actor.kind == "owner", "仅研究空间所有者可撤销 R4 委托", 403)
    cur = s.latest(DELEGATE_KIND, dlg_id)
    require(cur is not None and cur["body"].get("round_id") == round_id, "未找到该轮次绑定的 R4 委托", 404)
    if cur["body"].get("revoked_at"):
        return cur
    return s.append(DELEGATE_KIND, dict(cur["body"], revoked_at=now()), stream=dlg_id, previous=cur["id"])


def resolve_r4_delegate(sql, header, round_id, action, *, project_id=None, node=None):
    if not header or not header.startswith("Bearer ") or not 20 <= len(header[7:]) <= 150:
        raise Problem(401, "ACCESS_DENIED", "缺少有效的 R4 委托令牌")
    tok_hash = token_sha256(header[7:])
    from argoism.mixed_records import unpack
    rows = sql.execute(
        """SELECT * FROM mixed_records e
           WHERE kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
           AND json_extract(body,'$.token_digest')=?""",
        (DELEGATE_KIND, tok_hash),
    ).fetchall()
    if not rows:
        raise Problem(401, "ACCESS_DENIED", "无效的 R4 委托令牌")
    rec = unpack(rows[0])
    b = rec["body"]
    if b.get("revoked_at"):
        raise Problem(403, "DELEGATE_REVOKED", "该 R4 委托已撤销")
    if b.get("expires_at") <= now():
        raise Problem(403, "DELEGATE_EXPIRED", "该 R4 委托已过期")
    if b.get("round_id") != round_id:
        raise Problem(403, "DELEGATE_CROSS_ROUND", "委托未绑定到当前研究轮次")
    if project_id is not None and b.get("project_id") != project_id:
        raise Problem(403, "DELEGATE_CROSS_PROJECT", "委托未绑定到当前研究项目")
    if action not in (b.get("allowed_actions") or []):
        raise Problem(403, "DELEGATE_ACTION_DENIED", f"委托未获准执行动作：{action}")
    if node is not None and b.get("allowed_nodes") and node not in b["allowed_nodes"]:
        raise Problem(403, "DELEGATE_NODE_DENIED", f"委托未获准操作节点：{node}")
    return rec


def append_event(s, round_id, verb, node, note, *, payload=None):
    latest = s.latest(EVENT_KIND, round_id)
    seq = (latest["version"] + 1) if latest else 1
    body = dict(
        schema="r4_event.v1",
        seq=seq,
        round_id=round_id,
        at=now(),
        verb=str(verb),
        node=str(node),
        note=str(note)[:400],
    )
    if payload is not None:
        body["payload"] = payload
    return s.append(EVENT_KIND, body, stream=round_id, previous=latest["id"] if latest else None)


def list_events(sql, owner_id, round_id, after=0):
    from argoism.mixed_records import unpack
    rows = sql.execute(
        """SELECT * FROM mixed_records
           WHERE owner_id=? AND kind=? AND stream=? AND version>?
           ORDER BY version ASC""",
        (owner_id, EVENT_KIND, round_id, max(0, int(after))),
    ).fetchall()
    return [unpack(r)["body"] for r in rows]


def compute_action_key(round_id, node, tool, input_digest=None):
    return digest({
        "round_id": str(round_id),
        "node": str(node),
        "tool": str(tool),
        "input_digest": str(input_digest or ""),
    })


def find_attempt_by_action(sql, owner_id, round_id, action_key):
    from argoism.mixed_records import unpack
    rows = sql.execute(
        """SELECT * FROM mixed_records e
           WHERE owner_id=? AND kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
           AND json_extract(body,'$.round_id')=?
           AND json_extract(body,'$.action_key')=?
           ORDER BY created_at DESC""",
        (owner_id, ATTEMPT_KIND, round_id, action_key),
    ).fetchall()
    return unpack(rows[0])["body"] if rows else None


def reserve_attempt(s, round_id, node, tool, *, attempt_no=1, budget_field=None, input_digest=None, action_key=None):
    akey = action_key or compute_action_key(round_id, node, tool, input_digest)
    existing = find_attempt_by_action(s.sql, s.owner, round_id, akey)
    if existing is not None:
        raise Problem(
            409, "DUPLICATE_ACTION_ATTEMPT",
            f"动作 {node}/{tool} 已存在尝试记录（状态：{existing['state']}），禁止重复登记或重发",
        )
    att_id = str(uuid.uuid4())
    body = dict(
        schema="r4_attempt.v1",
        id=att_id,
        round_id=round_id,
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
    return att_id, s.append(ATTEMPT_KIND, body, stream=att_id)["body"]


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


def list_attempts(sql, owner_id, round_id):
    from argoism.mixed_records import unpack
    rows = sql.execute(
        """SELECT * FROM mixed_records e
           WHERE owner_id=? AND kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
           AND json_extract(body,'$.round_id')=?
           ORDER BY created_at ASC""",
        (owner_id, ATTEMPT_KIND, round_id),
    ).fetchall()
    return [unpack(r)["body"] for r in rows]


def record_receipt(s, round_id, node, tool, *, attempt_id, input_digest, output_digest, receipt_hash, payload, receipt_type):
    body = dict(
        schema="r4_receipt.v1",
        receipt_type=receipt_type,
        round_id=round_id,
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


def find_verified_receipt(sql, owner_id, attempt):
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
    if rec.get("schema") != "r4_receipt.v1":
        return None
    for k in ("round_id", "node", "tool", "input_digest"):
        if attempt.get(k) is not None and rec.get(k) != attempt.get(k):
            return None
    if rec.get("attempt_id") != attempt.get("id"):
        return None
    payload = rec.get("payload")
    if not isinstance(payload, dict):
        return None
    if rec.get("receipt_type") == "review_selection":
        sel = payload.get("selected_tool")
        if sel not in REVIEW_MENU or payload.get("receipt_hash") != rec.get("receipt_hash"):
            return None
        if digest(sel) != rec.get("output_digest"):
            return None
        return rec
    if rec.get("receipt_type") == "review_execution":
        exp_out = digest(payload.get("result") or {})
        if exp_out != rec.get("output_digest") or payload.get("output_digest") != exp_out:
            return None
        exp_rh = digest({
            "tool": payload.get("tool"),
            "version": payload.get("tool_version"),
            "status": payload.get("status"),
            "input_digest": rec.get("input_digest"),
            "output_digest": exp_out,
        })
        if payload.get("receipt_hash") != exp_rh or rec.get("receipt_hash") != exp_rh:
            return None
        return rec
    return None


def sanitize_round_for_delegate(round_body, plan_body, *, disclosure_scope="summary"):
    """Narrow delegate view: strips raw keys, entity maps, file paths, logs, tokens, and restricted LOO values."""
    nodes = {}
    for k, n in (round_body.get("nodes") or {}).items():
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
        schema="r4_delegate_view.v1",
        project_id=round_body["project_id"],
        round_id=round_body["id"],
        parent_round_id=round_body.get("parent_round_id"),
        r3_task_id=round_body.get("r3_task_id"),
        phase=round_body["phase"],
        paused=bool(round_body.get("paused")),
        terminal_reason=round_body.get("terminal_reason"),
        method_kind=(plan_body or {}).get("method_kind"),
        budget=round_body.get("budget"),
        nodes=nodes,
        review_menu=dict(REVIEW_MENU),
    )
    if disclosure_scope != "summary":
        return out
    summ = round_body.get("summary") or {}
    out["main_status"] = summ.get("main_status")
    out["aux_status"] = summ.get("aux_status")
    out["review_status"] = summ.get("review_status")
    out["reportable"] = bool(summ.get("reportable"))
    out["overall_complete"] = bool(summ.get("overall_complete"))
    out["headline_reason"] = summ.get("headline_reason")
    if summ.get("reportable") and not summ.get("quarantined"):
        out["aggregate"] = dict(
            method_kind=summ.get("method_kind"),
            primary_engine=summ.get("primary_engine"),
            sample=summ.get("sample"),
            sen_slope=summ.get("sen_slope"),
            core=summ.get("core"),
        )
    if summ.get("review_execution"):
        rx = summ["review_execution"]
        out["review_execution"] = {
            k: rx.get(k) for k in ("tool", "tool_version", "status", "verdict", "elapsed_ms", "receipt_hash", "safe_summary")
        }
    return out
