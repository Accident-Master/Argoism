"""Persistent, fenced bidirectional Researcher <-> Agent collaboration for Argoism Live / R5.

Design note on Harness vs R5 relationship:
  Harness (argoism.harness) and Live/R5 (argoism.r5_pilot / argoism.live_routes) are DISTINCT
  execution models with separate schemas, run IDs, and delegate scopes. There is no implicit
  cross-mapping between Harness runs and R5 pilot runs. This module NEVER reuses a Harness ID
  or permission for an R5 run; instead it applies the same durable discipline directly inside
  the Live/R5 ledger:
    - append-only ordered events (mixed_records)
    - strict instance / project / run / plan / frozen_spec_digest / node binding
    - decision-locked retain / revise replies (scope changes create pending revisions, never mutate frozen runs)
    - safe-point pause / human handoff / verified return-to-agent
    - lease + epoch fencing so competing clients, crashes, replays, and late acks never double-execute
    - strict separation between verification results and persisted human review records
"""
from __future__ import annotations

import json
import uuid

from argoism import live_contracts as lc
from argoism import r5_contracts as r5c
from argoism.core import Problem, digest, now
from argoism.study_service import require

LIVE_COLLAB_MSG_KIND = "live_collab_msg_v1"
LIVE_COLLAB_SEQ_KIND = "live_collab_seq_v1"
LIVE_COLLAB_STATE_KIND = "live_collab_state_v1"
LIVE_COLLAB_PRESENCE_KIND = "live_collab_presence_v1"
LIVE_COLLAB_REVISION_KIND = "live_revision_req_v1"
LIVE_REVIEW_KIND = "live_review_record_v1"
LIVE_PRECHECK_EVIDENCE_KIND = "live_precheck_evidence_v1"

GATE_BLOCK_CODES = (
    "REVISION_PENDING",
    "HANDOFF_ACTIVE",
    "PAUSE_REQUESTED",
    "DECISION_PENDING",
    "PRECHECK_PENDING",
    "PRECHECK_FAILED",
    "PRECHECK_UNVERIFIED",
)

VERIFICATION_LABELS = {
    "verified": "样本键已核验",
    "metadata_only": "仅有计划摘要（未核验）",
    "unverifiable": "无法核验",
    "none": "未核验",
}

CLIENT_ONLINE_SECONDS = 12
DEFAULT_LEASE_SECONDS = 30

ALLOWED_INTENTS = (
    "verify_sample_keys",
    "check_spec_boundary",
    "pause_and_handoff",
    "return_to_agent",
    "request_revision",
    "annotate_node",
    "reply_question",
)

SCOPE_CHANGING_INTENTS = {"request_revision"}

# Stages past which a pre-execution read-only key check can no longer be inserted safely.
_STAGES_PAST_PRECHECK = {"three_way_verify", "archive"}
_TERMINAL_PHASES = set(r5c.TERMINAL_PHASES)
_MSG_TERMINAL_STATES = {"completed", "rejected", "failed", "superseded"}
_CLIENT_CLAIMABLE_INTENTS = {"verify_sample_keys", "check_spec_boundary", "pause_and_handoff", "return_to_agent"}

# Pre-approved sanitized issue templates (no raw keys, rows, titles, or model free-text leak).
ALLOWED_ISSUE_CODES = {
    "sample_scope_divergence": {
        "default_fact": "核验发现样本口径待确认项（前导零或缺失值合并规则差异）。",
        "default_impact": "保留原定口径将继续按冻结规则推进；申请修订将停止本版并创建待批修订。",
        "default_options": [
            {"choice": "retain", "label": "保留原定口径继续"},
            {"choice": "revise", "label": "停止本版并申请修订"},
        ],
        "default_recommended": "retain",
    },
    "boundary_check_notice": {
        "default_fact": "核验发现冻结边界存在需要确认的提醒项。",
        "default_impact": "保留原定口径将继续执行当前版本；申请修订将保留原版并等待重新批准。",
        "default_options": [
            {"choice": "retain", "label": "保留原定口径继续"},
            {"choice": "revise", "label": "停止本版并申请修订"},
        ],
        "default_recommended": "retain",
    },
}

VALID_REVIEW_STATUSES = {
    "reviewed_not_accepted": "已复核（未正式接纳）",
    "revision_requested": "已要求修订",
    "accepted_record": "已记录人工复核意见（非自动正式接纳）",
}

INTENT_LABELS = {
    "verify_sample_keys": "先核对样本键，再继续",
    "check_spec_boundary": "核对冻结口径边界",
    "pause_and_handoff": "请求暂停并接手",
    "return_to_agent": "交回 Agent 继续",
    "request_revision": "申请修订口径（保留原版）",
    "annotate_node": "记录节点批注",
    "reply_question": "回复待决策问题",
}


def _next_seq(s, pilot_run_id: str) -> int:
    prev = s.latest(LIVE_COLLAB_SEQ_KIND, pilot_run_id)
    nxt = (int(prev["body"].get("seq") or 0) + 1) if prev else 1
    s.append(LIVE_COLLAB_SEQ_KIND, {"seq": nxt, "pilot_run_id": pilot_run_id, "at": now()},
             stream=pilot_run_id, previous=prev["id"] if prev else None)
    return nxt


def _save_msg(s, body: dict, prev_id: str | None = None) -> dict:
    cur = s.latest(LIVE_COLLAB_MSG_KIND, body["id"]) if prev_id is None else {"id": prev_id}
    s.append(LIVE_COLLAB_MSG_KIND, body, stream=body["id"], previous=cur["id"] if cur else None)
    return body


def get_collab_state(s, pilot_run_id: str) -> dict:
    rec = s.latest(LIVE_COLLAB_STATE_KIND, pilot_run_id)
    if rec:
        return dict(rec["body"])
    return {
        "schema": "live_collab_state.v1",
        "pilot_run_id": pilot_run_id,
        "handoff_state": "agent_active",  # agent_active | pause_requested | handed_off
        "precheck_status": "none",  # none | queued | running | passed | rejected | failed | metadata_only | unverifiable
        "precheck_digest": None,
        "verification_status": "none",  # none | verified | metadata_only | unverifiable
        "revision_locked": False,
        "next_step_hint": "",
        "active_question_id": None,
        "pending_revision_id": None,
        "updated_at": None,
    }


def _save_collab_state(s, pilot_run_id: str, state: dict) -> dict:
    prev = s.latest(LIVE_COLLAB_STATE_KIND, pilot_run_id)
    upd = dict(state, pilot_run_id=pilot_run_id, updated_at=now())
    s.append(LIVE_COLLAB_STATE_KIND, upd, stream=pilot_run_id, previous=prev["id"] if prev else None)
    return upd


def touch_presence(s, pilot_run_id: str, *, client_id: str, client_kind: str, active_msg_id: str | None = None) -> dict:
    prev = s.latest(LIVE_COLLAB_PRESENCE_KIND, pilot_run_id)
    body = {
        "schema": "live_collab_presence.v1",
        "pilot_run_id": pilot_run_id,
        "client_id": str(client_id or "local-worker")[:64],
        "client_kind": str(client_kind or "local_client")[:40],
        "last_seen_at": now(),
        "active_msg_id": active_msg_id,
    }
    s.append(LIVE_COLLAB_PRESENCE_KIND, body, stream=pilot_run_id, previous=prev["id"] if prev else None)
    return body


def presence_summary(s, pilot_run_id: str) -> dict:
    rec = s.latest(LIVE_COLLAB_PRESENCE_KIND, pilot_run_id)
    if not rec:
        return {"state": "waiting_client", "label": "等待客户端连接", "client_id": None, "client_kind": None, "last_seen_at": None}
    b = rec["body"]
    ts_str = b.get("last_seen_at") or ""
    alive = False
    try:
        from datetime import datetime, timezone
        dt = datetime.fromisoformat(ts_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - dt).total_seconds()
        alive = age <= CLIENT_ONLINE_SECONDS
    except Exception:
        alive = False
    return {
        "state": "connected" if alive else "waiting_client",
        "label": "受托客户端已连接" if alive else "等待客户端连接",
        "client_id": b.get("client_id"),
        "client_kind": b.get("client_kind"),
        "last_seen_at": ts_str,
        "active_msg_id": b.get("active_msg_id") if alive else None,
    }


def list_msgs(s, pilot_run_id: str, *, after_seq: int = 0) -> list[dict]:
    items = [
        h["body"] for h in s.heads(LIVE_COLLAB_MSG_KIND)
        if h["body"].get("pilot_run_id") == pilot_run_id
        and int(h["body"].get("seq") or 0) > max(0, int(after_seq or 0))
    ]
    items.sort(key=lambda x: (int(x.get("seq") or 0), x.get("created_at") or ""))
    return items


def list_revisions(s, pilot_run_id: str) -> list[dict]:
    items = [
        h["body"] for h in s.heads(LIVE_COLLAB_REVISION_KIND)
        if h["body"].get("pilot_run_id") == pilot_run_id
    ]
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return items


def get_review_record(s, pilot_run_id: str) -> dict | None:
    rec = s.latest(LIVE_REVIEW_KIND, pilot_run_id)
    return dict(rec["body"]) if rec else None


def get_latest_precheck_evidence(s, pilot_run_id: str) -> dict | None:
    rec = s.latest(LIVE_PRECHECK_EVIDENCE_KIND, pilot_run_id)
    return dict(rec["body"]) if rec else None


def record_precheck_evidence(s, broker, rb: dict, plan: dict, ev: dict) -> dict:
    """Persist server-verified dual-layer preflight evidence (never stores raw rows or raw keys)."""
    prev = s.latest(LIVE_PRECHECK_EVIDENCE_KIND, rb["id"])
    body = {
        "schema": "live_precheck_evidence.v1",
        "pilot_run_id": rb["id"],
        "instance_id": broker.instance_id,
        "plan_id": rb["plan_id"],
        "frozen_spec_digest": plan.get("frozen_spec_digest"),
        "verification_status": "verified",
        "source_verified": bool(ev.get("source_verified")),
        "projection_verified": bool(ev.get("projection_verified")),
        "source_file_sha256": str(ev.get("source_file_sha256") or "")[:64],
        "projection_sha256": str(ev.get("projection_sha256") or "")[:64],
        "view_hash": str(ev.get("view_hash") or "")[:64],
        "manifest_hash": str(ev.get("manifest_hash") or "")[:64],
        "dictionary_hash": str(ev.get("dictionary_hash") or "")[:64],
        "reference_key_sha256": str(ev.get("reference_key_sha256") or "")[:64],
        "evidence_digest": str(ev.get("evidence_digest") or "")[:64],
        "rows": int(ev.get("rows") or 0),
        "columns": int(ev.get("columns") or 0),
        "code_literal_type": ev.get("code_literal_type"),
        "code_has_leading_zeros": bool(ev.get("code_has_leading_zeros")),
        "missing_union": ev.get("missing_union"),
        "checked_at": ev.get("checked_at") or now(),
    }
    s.append(LIVE_PRECHECK_EVIDENCE_KIND, body, stream=rb["id"], previous=prev["id"] if prev else None)
    return body


def in_flight_nodes(rb: dict | None) -> list[str]:
    nodes = (rb or {}).get("nodes") or {}
    return [k for k, v in nodes.items() if isinstance(v, dict) and v.get("state") == "running"]


def is_revision_locked(s, pilot_run_id: str, cstate: dict | None = None) -> str | None:
    cs = cstate if cstate is not None else get_collab_state(s, pilot_run_id)
    if cs.get("pending_revision_id"):
        return str(cs["pending_revision_id"])
    if cs.get("revision_locked"):
        return "locked"
    for rev in list_revisions(s, pilot_run_id):
        if rev.get("state") == "awaiting_owner_revision_approval":
            return str(rev.get("id") or "locked")
    return None


def _has_active_precheck_msg(s, pilot_run_id: str) -> dict | None:
    for m in list_msgs(s, pilot_run_id, after_seq=0):
        if m.get("intent") == "verify_sample_keys" and m.get("state") in ("queued", "claimed", "executing"):
            return m
    return None


def _pending_question(s, pilot_run_id: str) -> dict | None:
    msgs = list_msgs(s, pilot_run_id, after_seq=0)
    return next((m for m in reversed(msgs) if m.get("kind") == "agent_question" and m.get("state") == "awaiting_decision"), None)


def evaluate_execution_gate(s, rb: dict, plan: dict | None = None, *, context: str = "execute") -> dict | None:
    """Single source of truth for whether researcher directives block execution/dispatch/resume/next step."""
    run_id = rb["id"]
    cstate = get_collab_state(s, run_id)
    rev_id = is_revision_locked(s, run_id, cstate)
    if rev_id:
        return {
            "code": "REVISION_PENDING",
            "message": "已申请修订并锁定旧版本，禁止继续执行、交回或恢复；请另建修订版本后重新批准。",
            "revision_id": rev_id,
        }
    if context != "return_to_agent":
        hs = cstate.get("handoff_state") or "agent_active"
        if hs == "handed_off":
            return {
                "code": "HANDOFF_ACTIVE",
                "message": "研究员已接手当前任务，禁止继续执行或推进下一步。",
            }
        if hs == "pause_requested":
            return {
                "code": "PAUSE_REQUESTED",
                "message": "已请求暂停，正在等待当前步骤到达安全点，禁止启动下一步。",
            }
    pq = _pending_question(s, run_id)
    if pq:
        return {
            "code": "DECISION_PENDING",
            "message": "存在待研究员决定的问题（包括暂缓处理项），合法答复前禁止继续执行。",
            "question_id": pq.get("id"),
        }
    pre_status = cstate.get("precheck_status") or "none"
    active_pre = _has_active_precheck_msg(s, run_id)
    if active_pre or pre_status in ("queued", "running"):
        return {
            "code": "PRECHECK_PENDING",
            "message": "样本键核验正在排队或执行中，取得服务端双层已核验证据前禁止继续执行。",
        }
    if pre_status in ("rejected", "failed", "metadata_only", "unverifiable"):
        return {
            "code": "PRECHECK_FAILED",
            "message": "样本键核验未通过（或仅有计划摘要/无法核验），已阻断继续执行。",
        }
    if pre_status == "passed":
        ev = get_latest_precheck_evidence(s, run_id)
        plan_digest = (plan or {}).get("frozen_spec_digest")
        ok_ev = (
            ev is not None
            and ev.get("plan_id") == rb.get("plan_id")
            and (not plan_digest or ev.get("frozen_spec_digest") == plan_digest)
            and ev.get("verification_status") == "verified"
            and ev.get("source_verified") is True
            and ev.get("projection_verified") is True
            and bool(ev.get("evidence_digest"))
            and (not cstate.get("precheck_digest") or ev.get("evidence_digest") == cstate.get("precheck_digest"))
        )
        if not ok_ev:
            return {
                "code": "PRECHECK_UNVERIFIED",
                "message": "缺少与当前冻结版本匹配的服务器双层核验证据，拒绝放行执行。",
            }
    return None


def check_execution_gate(s, rb: dict, plan: dict | None = None, *, context: str = "execute") -> None:
    blocker = evaluate_execution_gate(s, rb, plan, context=context)
    if blocker:
        raise Problem(409, blocker["code"], blocker["message"])


def confirm_safe_point_if_idle(s, rb: dict) -> bool:
    """Scheduler-owned safe-point transition: pause_requested -> handed_off ONLY after in-flight nodes exit."""
    run_id = rb["id"]
    cstate = get_collab_state(s, run_id)
    if cstate.get("handoff_state") != "pause_requested":
        return False
    if not rb.get("paused"):
        return False
    running = in_flight_nodes(rb)
    if running:
        if running != ["r3_execute"] or not rb.get("r3_task_id"):
            return False
        from argoism.r3_coordinator import paused_at_boundary
        if not paused_at_boundary(s, rb["r3_task_id"]):
            return False
    ts = now()
    cstate["handoff_state"] = "handed_off"
    cstate["next_step_hint"] = "调度器已确认安全点并完成交接，接手期间禁止推进"
    _save_collab_state(s, run_id, cstate)
    for m in list_msgs(s, run_id, after_seq=0):
        if m.get("intent") == "pause_and_handoff" and m.get("state") in ("pause_requested", "claimed", "executing"):
            rec = s.latest(LIVE_COLLAB_MSG_KIND, m["id"])
            if rec:
                upd = dict(
                    m,
                    state="handed_off",
                    status_reason="scheduler_safe_point_confirmed",
                    summary="当前步骤已结束并到达安全点，调度器已完成人工接手",
                    next_stage_effect="已接手（禁止 Agent 推进，等待交回继续）",
                    lease_expires_at=None,
                    updated_at=ts,
                )
                _save_msg(s, upd, rec["id"])
    lc.append_live_event(
        s, run_id, actor="argoism_scheduler", action="collab:pause_and_handoff:handed_off", status="done",
        note="当前运行步骤已安全结束，调度器已确认切换为人工已接手（未启动下一步）",
        node_key="argoism_scheduler",
    )
    return True


def find_msg_by_idempotency(s, pilot_run_id: str, idem_key: str) -> dict | None:
    if not idem_key:
        return None
    for h in s.heads(LIVE_COLLAB_MSG_KIND):
        b = h["body"]
        if b.get("pilot_run_id") == pilot_run_id and b.get("idempotency_key") == idem_key:
            return b
    return None


def compute_decision_lock(instance_id: str, pilot_run_id: str, plan_id: str, frozen_spec_digest: str, node_key: str, issue_code: str) -> str:
    return digest([instance_id, pilot_run_id, plan_id, frozen_spec_digest, node_key, issue_code])


def sanitize_msg_for_owner(m: dict) -> dict:
    return {k: m.get(k) for k in (
        "id", "seq", "kind", "intent", "intent_label", "pilot_run_id", "project_id", "plan_id",
        "frozen_spec_digest", "node_key", "request_id", "sender", "scope", "visibility",
        "changes_scope", "state", "status_reason", "summary", "local_note",
        "evidence_digest", "next_stage_effect", "question", "decision", "decision_lock",
        "reply_to_id", "revision_id", "lease_holder", "lease_epoch", "lease_expires_at",
        "deferred_at", "created_at", "updated_at", "idempotency_key",
    )}


def sanitize_msg_for_delegate(m: dict) -> dict:
    """Strictly omit local_note, raw keys, raw rows, project titles, and unapproved values."""
    q = m.get("question")
    safe_q = None
    if isinstance(q, dict):
        safe_q = {
            "issue_code": q.get("issue_code"),
            "fact_summary": q.get("fact_summary"),
            "impact": q.get("impact"),
            "options": q.get("options"),
            "recommended": q.get("recommended"),
        }
    d = m.get("decision")
    safe_d = None
    if isinstance(d, dict):
        safe_d = {
            "choice": d.get("choice"),
            "decision_lock": d.get("decision_lock"),
            "decided_at": d.get("decided_at"),
            "revision_id": d.get("revision_id"),
        }
    return {
        "id": m.get("id"),
        "seq": m.get("seq"),
        "kind": m.get("kind"),
        "intent": m.get("intent"),
        "pilot_run_id": m.get("pilot_run_id"),
        "plan_id": m.get("plan_id"),
        "frozen_spec_digest": m.get("frozen_spec_digest"),
        "node_key": m.get("node_key"),
        "request_id": m.get("request_id"),
        "sender": m.get("sender"),
        "scope": m.get("scope"),
        "changes_scope": bool(m.get("changes_scope")),
        "state": m.get("state"),
        "status_reason": m.get("status_reason"),
        "summary": m.get("summary"),
        "evidence_digest": m.get("evidence_digest"),
        "next_stage_effect": m.get("next_stage_effect"),
        "question": safe_q,
        "decision": safe_d,
        "decision_lock": m.get("decision_lock"),
        "reply_to_id": m.get("reply_to_id"),
        "revision_id": m.get("revision_id"),
        "lease_holder": m.get("lease_holder"),
        "lease_epoch": m.get("lease_epoch"),
        "lease_expires_at": m.get("lease_expires_at"),
        "created_at": m.get("created_at"),
        "updated_at": m.get("updated_at"),
    }


def _create_revision_proposal(s, broker, rb: dict, plan: dict, *, node_key: str, reason_summary: str, source_msg_id: str, requested_by: str) -> dict:
    rev_id = str(uuid.uuid4())
    rev = {
        "schema": "live_revision_req.v1",
        "id": rev_id,
        "instance_id": broker.instance_id,
        "project_id": rb["project_id"],
        "pilot_run_id": rb["id"],
        "base_plan_id": rb["plan_id"],
        "base_frozen_spec_digest": plan.get("frozen_spec_digest"),
        "node_key": node_key,
        "source_msg_id": source_msg_id,
        "requested_by": requested_by,
        "summary": str(reason_summary or "请求修订冻结口径")[:240],
        "state": "awaiting_owner_revision_approval",
        "requires_owner_approval": True,
        "mutated_frozen_record": False,
        "created_at": now(),
    }
    s.append(LIVE_COLLAB_REVISION_KIND, rev, stream=rev_id)
    return rev


def _precheck_can_insert(rb: dict, node_key: str) -> tuple[bool, str, str]:
    phase = rb.get("phase") or ""
    if phase in _TERMINAL_PHASES:
        return False, "STAGE_ALREADY_PASSED", f"试验已处于终态（{phase}），不能再在执行前插入样本键核验。"
    nodes = rb.get("nodes") or {}
    if node_key in _STAGES_PAST_PRECHECK:
        return False, "STAGE_ALREADY_PASSED", "所选节点已进入核验或归档阶段，不能安全插入前置样本键核验。"
    if (nodes.get("three_way_verify") or {}).get("state") == "done" or (nodes.get("memo_archive") or {}).get("state") == "done":
        return False, "STAGE_ALREADY_PASSED", "当前任务已完成主要计算与核验阶段，无法再插入前置样本键核验。"
    if (nodes.get("independent_ref") or {}).get("state") == "done":
        return False, "STAGE_ALREADY_PASSED", "独立参考阶段已完成，已错过可安全插入核验的节点。"
    return True, "", ""


def submit_owner_command(s, broker, rb: dict, plan: dict, body: dict) -> tuple[dict, bool]:
    """Validate and persist a Researcher -> Agent structured collaboration command or annotation."""
    intent = str(body.get("intent") or "").strip()
    if intent not in ALLOWED_INTENTS:
        raise Problem(
            422, "UNSUPPORTED_INTENT",
            "不支持该协作意图。当前仅支持受限结构化意图（样本键核验、边界核对、暂停接手、交回继续、申请修订、批注、回复问题），不支持任意代码、SQL 或自动批准。",
        )
    node_key = str(body.get("node_key") or "argoism_scheduler").strip()[:64]
    request_id = str(body.get("request_id") or "").strip() or None
    local_note = str(body.get("note") or "").strip()[:400]
    idem_key = str(body.get("idempotency_key") or "").strip()[:160] or str(uuid.uuid4())
    existing = find_msg_by_idempotency(s, rb["id"], idem_key)
    if existing:
        return existing, True

    cstate = get_collab_state(s, rb["id"])
    msg_id = str(uuid.uuid4())
    seq = _next_seq(s, rb["id"])
    ts = now()
    changes_scope = intent in SCOPE_CHANGING_INTENTS
    scope_desc = "read_only_check"
    state = "queued"
    status_reason = ""
    summary = INTENT_LABELS.get(intent, intent)
    revision_id = None
    decision_obj = None
    decision_lock = None
    reply_to_id = None

    if intent == "annotate_node":
        require(bool(local_note), "请填写要记录的批注内容", 422)
        scope_desc = "local_annotation_only"
        state = "recorded"
        summary = f"已记录节点批注（仅本地可见，不发往客户端，不影响其他任务）"

    elif intent == "verify_sample_keys":
        ok, err_code, err_msg = _precheck_can_insert(rb, node_key)
        if not ok:
            state = "rejected"
            status_reason = err_code
            summary = err_msg
            # No check was admitted. Preserve the previous gate and its evidence.
        else:
            cstate["precheck_status"] = "queued"
            cstate["precheck_digest"] = None
            cstate["verification_status"] = "none"
            cstate["next_step_hint"] = "等待受托客户端领取并执行只读样本键核验（完成前已阻断推进）"
            _save_collab_state(s, rb["id"], cstate)
            summary = "已发出只读核验指令：先核对样本键，核验通过前已阻断后续推进"

    elif intent == "check_spec_boundary":
        if rb.get("phase") in _TERMINAL_PHASES:
            state = "rejected"
            status_reason = "STAGE_ALREADY_PASSED"
            summary = "试验已结束，无需再插入运行前口径边界核对。"
        else:
            summary = "已发出只读指令：核对冻结 13 列与方法边界"

    elif intent == "pause_and_handoff":
        require(rb.get("phase") not in _TERMINAL_PHASES, "该试验已处于终态，不能暂停接手", 409)
        if cstate.get("handoff_state") == "handed_off":
            state = "completed"
            summary = "当前已处于人工接手状态"
        else:
            running = in_flight_nodes(rb)
            if running:
                cstate["handoff_state"] = "pause_requested"
                cstate["next_step_hint"] = "已请求暂停，等待当前步骤到达安全点后转为已接手"
                state = "pause_requested"
                summary = "已请求暂停；当前步骤不可强行打断，将在安全点切换为人工已接手"
            else:
                cstate["handoff_state"] = "handed_off"
                cstate["next_step_hint"] = "你已接手控制权；接手期间禁止 Agent 推进相关步骤"
                state = "handed_off"
                summary = "已进入人工接手状态（接手期间已禁止 Agent 推进）"
            _save_collab_state(s, rb["id"], cstate)

    elif intent == "return_to_agent":
        require(rb.get("phase") not in _TERMINAL_PHASES, "试验已结束，无法交回继续", 409)
        if is_revision_locked(s, rb["id"], cstate):
            raise Problem(409, "REVISION_PENDING", "已申请修订并锁定旧版本，禁止交回旧版继续执行；请另建修订版本后重新批准")
        require(cstate.get("handoff_state") != "pause_requested", "尚未到达安全点", 409)
        # Strict pre-return verification: version/digest, grant validity, budget, current stage.
        exp_digest = str(body.get("expected_frozen_spec_digest") or plan.get("frozen_spec_digest") or "")
        if exp_digest != (plan.get("frozen_spec_digest") or ""):
            raise Problem(409, "VERSION_MISMATCH", "冻结规格摘要已变化，拒绝交回继续；请先核对版本或另建修订")
        if (rb.get("expires_at") or "") <= now():
            raise Problem(409, "GRANT_EXPIRED", "试验许可已过期，无法交回继续")
        pr = lc.find_pairing_for_run(s, rb["id"], active_only=True)
        if not pr:
            raise Problem(409, "PAIRING_INVALID", "当前没有有效的受托配对，请先重新确认授权再交回")
        used = rb.get("budget_used") or {}
        if any(int(used.get(k) or 0) > 1 for k in ("stata_main", "python_check", "stata_ref")):
            raise Problem(409, "BUDGET_EXCEEDED", "执行预算已达上限，拒绝继续推进")
        expected_phase = body.get("expected_phase")
        if expected_phase and expected_phase != rb.get("phase"):
            raise Problem(409, "STAGE_CHANGED", "当前阶段已变化，请刷新后再确认交回")
        scope_desc = "handoff_return"
        cstate["handoff_state"] = "agent_active"
        cstate["next_step_hint"] = "已交回 Agent，将从未完成的安全点继续"
        _save_collab_state(s, rb["id"], cstate)
        state = "queued"
        summary = "已通过版本、授权、预算与阶段核验，交回 Agent 从未完成处继续"

    elif intent == "request_revision":
        scope_desc = "revision_proposal"
        rev = _create_revision_proposal(
            s, broker, rb, plan, node_key=node_key,
            reason_summary=local_note or "研究员申请调整样本/变量/规格/预算/披露或权限边界",
            source_msg_id=msg_id, requested_by="owner",
        )
        revision_id = rev["id"]
        cstate["pending_revision_id"] = revision_id
        cstate["revision_locked"] = True
        if rb.get("phase") not in _TERMINAL_PHASES:
            cstate["handoff_state"] = "handed_off"
        cstate["next_step_hint"] = "已创建待批准修订并锁定旧版本，原冻结记录保持不变"
        _save_collab_state(s, rb["id"], cstate)
        state = "completed"
        summary = f"已创建待批准修订（{revision_id[:8]}）并锁定旧版本，原冻结记录保持未改动"

    elif intent == "reply_question":
        reply_to_id = str(body.get("question_id") or "").strip()
        require(bool(reply_to_id), "缺少待回复的问题编号", 422)
        q_rec = s.latest(LIVE_COLLAB_MSG_KIND, reply_to_id)
        require(q_rec is not None, "未找到对应的待决策问题", 404)
        qm = q_rec["body"]
        if qm.get("pilot_run_id") != rb["id"] or qm.get("kind") != "agent_question":
            raise Problem(409, "WRONG_TASK", "该问题不属于当前研究任务，拒绝跨任务回复")
        if qm.get("state") in _MSG_TERMINAL_STATES:
            raise Problem(409, "QUESTION_ALREADY_RESOLVED", "该问题已有决定，不可重复提交")
        supplied_lock = str(body.get("decision_lock") or "").strip()
        if not supplied_lock or supplied_lock != qm.get("decision_lock"):
            raise Problem(409, "DECISION_LOCK_MISMATCH", "决策锁不匹配，冻结内容或问题已变化，请刷新后再决策")
        choice = str(body.get("choice") or "").strip()
        if choice not in ("retain", "revise"):
            raise Problem(422, "INVALID_DECISION", "仅支持 retain（保留原定口径继续）或 revise（停止本版并申请修订）")
        decision_lock = supplied_lock
        changes_scope = choice == "revise"
        scope_desc = "decision_reply"
        if choice == "revise":
            rev = _create_revision_proposal(
                s, broker, rb, plan, node_key=qm.get("node_key") or node_key,
                reason_summary=local_note or "根据待确认口径分歧选择停止本版并申请修订",
                source_msg_id=msg_id, requested_by="owner",
            )
            revision_id = rev["id"]
            cstate["pending_revision_id"] = revision_id
            cstate["revision_locked"] = True
            cstate["handoff_state"] = "handed_off"
            cstate["next_step_hint"] = "已停止本版并锁定旧版本，等待另建修订后重新批准"
            summary = f"已决定：停止本版并申请修订（{revision_id[:8]}），旧版本已永久锁定"
        else:
            cstate["next_step_hint"] = "已决定：保留原定口径继续，等待客户端读回分流"
            summary = "已决定：保留原定口径继续，等待客户端读回分流"
        decision_obj = {
            "choice": choice,
            "decision_lock": decision_lock,
            "decided_at": ts,
            "revision_id": revision_id,
            "question_id": reply_to_id,
        }
        # Mark original question as resolved and clear active pointer.
        q_upd = dict(
            qm, state="completed", decision=decision_obj, revision_id=revision_id,
            status_reason=f"resolved:{choice}", updated_at=ts,
            summary=f"研究员已答复：{'保留原定口径继续' if choice == 'retain' else '停止本版并申请修订'}",
        )
        _save_msg(s, q_upd, q_rec["id"])
        if cstate.get("active_question_id") == reply_to_id:
            cstate["active_question_id"] = None
        _save_collab_state(s, rb["id"], cstate)
        state = "queued"
        node_key = qm.get("node_key") or node_key

    msg = {
        "schema": "live_collab_msg.v1",
        "id": msg_id,
        "seq": seq,
        "idempotency_key": idem_key,
        "kind": "annotation" if intent == "annotate_node" else ("decision_reply" if intent == "reply_question" else "owner_command"),
        "intent": intent,
        "intent_label": INTENT_LABELS.get(intent, intent),
        "instance_id": broker.instance_id,
        "project_id": rb["project_id"],
        "pilot_run_id": rb["id"],
        "plan_id": rb["plan_id"],
        "frozen_spec_digest": plan.get("frozen_spec_digest"),
        "node_key": node_key,
        "request_id": request_id,
        "sender": "owner",
        "scope": scope_desc,
        "visibility": "owner_local" if intent == "annotate_node" else "owner_and_delegate_sanitized",
        "changes_scope": changes_scope,
        "state": state,
        "status_reason": status_reason,
        "summary": summary,
        "local_note": local_note,
        "evidence_digest": None,
        "next_stage_effect": cstate.get("next_step_hint") or "",
        "question": None,
        "decision": decision_obj,
        "decision_lock": decision_lock,
        "reply_to_id": reply_to_id,
        "revision_id": revision_id,
        "lease_holder": None,
        "lease_epoch": 0,
        "lease_expires_at": None,
        "final_ack_key": None,
        "created_at": ts,
        "updated_at": ts,
    }
    _save_msg(s, msg)
    ev_status = "done" if state in ("completed", "recorded", "handed_off") else ("failed" if state == "rejected" else "pending")
    lc.append_live_event(
        s, rb["id"], actor="owner", action=f"collab:{intent}", status=ev_status,
        note=summary[:240], request_id=request_id, node_key=node_key,
        payload={"msg_id": msg_id, "seq": seq, "intent": intent, "changes_scope": changes_scope, "state": state},
    )
    return msg, False


def defer_question(s, rb: dict, question_id: str) -> dict:
    q_rec = s.latest(LIVE_COLLAB_MSG_KIND, question_id)
    require(q_rec is not None, "未找到该待决策问题", 404)
    qm = q_rec["body"]
    if qm.get("pilot_run_id") != rb["id"] or qm.get("kind") != "agent_question":
        raise Problem(409, "WRONG_TASK", "问题与当前任务不匹配")
    if qm.get("state") in _MSG_TERMINAL_STATES:
        return qm
    upd = dict(qm, deferred_at=now(), updated_at=now(), status_reason="deferred_by_owner")
    _save_msg(s, upd, q_rec["id"])
    return upd


def raise_agent_question(s, broker, rb: dict, plan: dict, body: dict, *, client_id: str, client_kind: str) -> tuple[dict, bool]:
    """Delegate raises a sanitized decision question locked to this exact run and frozen spec."""
    cstate = get_collab_state(s, rb["id"])
    if cstate.get("handoff_state") == "handed_off":
        raise Problem(409, "HANDOFF_ACTIVE", "研究员已接手当前任务，禁止受托端发起新的决策阻断")
    require(rb.get("phase") not in _TERMINAL_PHASES, "试验已处于终态，不能发起新的决策问题", 409)
    issue_code = str(body.get("issue_code") or "").strip()
    if issue_code not in ALLOWED_ISSUE_CODES:
        raise Problem(422, "UNSUPPORTED_ISSUE_CODE", "仅允许使用白名单内的受限核验问题类型")
    node_key = str(body.get("node_key") or "argoism_scheduler").strip()[:64]
    idem_key = str(body.get("idempotency_key") or "").strip()[:160] or str(uuid.uuid4())
    existing = find_msg_by_idempotency(s, rb["id"], idem_key)
    if existing:
        return existing, True

    tpl = ALLOWED_ISSUE_CODES[issue_code]
    dlock = compute_decision_lock(
        broker.instance_id, rb["id"], rb["plan_id"], plan.get("frozen_spec_digest") or "", node_key, issue_code,
    )
    msg_id = str(uuid.uuid4())
    seq = _next_seq(s, rb["id"])
    ts = now()
    fact = str(body.get("fact_summary") or tpl["default_fact"]).strip()[:220]
    impact = str(body.get("impact") or tpl["default_impact"]).strip()[:220]
    q_obj = {
        "issue_code": issue_code,
        "fact_summary": fact,
        "impact": impact,
        "options": tpl["default_options"],
        "recommended": tpl["default_recommended"],
    }
    msg = {
        "schema": "live_collab_msg.v1",
        "id": msg_id,
        "seq": seq,
        "idempotency_key": idem_key,
        "kind": "agent_question",
        "intent": "ask_decision",
        "intent_label": "需要研究员决定",
        "instance_id": broker.instance_id,
        "project_id": rb["project_id"],
        "pilot_run_id": rb["id"],
        "plan_id": rb["plan_id"],
        "frozen_spec_digest": plan.get("frozen_spec_digest"),
        "node_key": node_key,
        "request_id": body.get("request_id") or None,
        "sender": client_kind or "local_client",
        "scope": "decision_request",
        "visibility": "owner_and_delegate_sanitized",
        "changes_scope": False,
        "state": "awaiting_decision",
        "status_reason": issue_code,
        "summary": fact,
        "local_note": "",
        "evidence_digest": str(body.get("evidence_digest") or "")[:64] or None,
        "next_stage_effect": "等待研究员选择保留原定口径继续，或停止本版并申请修订",
        "question": q_obj,
        "decision": None,
        "decision_lock": dlock,
        "reply_to_id": None,
        "revision_id": None,
        "lease_holder": client_id,
        "lease_epoch": 1,
        "lease_expires_at": None,
        "final_ack_key": None,
        "created_at": ts,
        "updated_at": ts,
    }
    _save_msg(s, msg)
    cstate["active_question_id"] = msg_id
    cstate["next_step_hint"] = "等待你在当前节点答复口径分歧"
    _save_collab_state(s, rb["id"], cstate)
    touch_presence(s, rb["id"], client_id=client_id, client_kind=client_kind, active_msg_id=msg_id)
    lc.append_live_event(
        s, rb["id"], actor=client_kind or "mcp_delegate", action="collab:ask_decision", status="pending",
        note=fact[:240], request_id=msg.get("request_id"), node_key=node_key,
        payload={"msg_id": msg_id, "seq": seq, "issue_code": issue_code, "decision_lock": dlock},
    )
    return msg, False


def claim_next_command(
    s, broker, rb: dict, *, client_id: str, client_kind: str,
    msg_id: str | None = None, lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> dict | None:
    """Atomically claim one eligible command (or reclaim an expired lease) with epoch fencing."""
    cstate = get_collab_state(s, rb["id"])
    touch_presence(s, rb["id"], client_id=client_id, client_kind=client_kind)
    ts = now()
    lease_sec = max(5, min(120, int(lease_seconds or DEFAULT_LEASE_SECONDS)))
    handed_off = cstate.get("handoff_state") == "handed_off"
    pause_req = cstate.get("handoff_state") == "pause_requested"
    rev_locked = bool(is_revision_locked(s, rb["id"], cstate))

    candidates = list_msgs(s, rb["id"], after_seq=0)
    picked = None
    for m in candidates:
        if msg_id and m["id"] != msg_id:
            continue
        if m.get("kind") not in ("owner_command", "decision_reply"):
            continue
        if m.get("intent") not in _CLIENT_CLAIMABLE_INTENTS and m.get("intent") != "reply_question":
            continue
        # Block progression claims when locked for revision, handed off, or pausing (allow only safe acks).
        if rev_locked and m.get("intent") not in ("reply_question", "pause_and_handoff"):
            continue
        if handed_off and m.get("intent") not in ("pause_and_handoff", "return_to_agent", "reply_question"):
            continue
        if pause_req and m.get("intent") not in ("pause_and_handoff", "reply_question"):
            continue
        st = m.get("state")
        if st == "queued" or st == "pause_requested":
            picked = m
            break
        if st in ("claimed", "executing") and (m.get("lease_expires_at") or "") <= ts:
            picked = m
            break
    if not picked:
        if rev_locked and msg_id:
            raise Problem(409, "REVISION_PENDING", "已申请修订并锁定旧版本，禁止受托端领取推进指令")
        if handed_off and msg_id:
            raise Problem(409, "HANDOFF_ACTIVE", "研究员已接手当前任务，禁止受托端领取推进指令")
        if pause_req and msg_id:
            raise Problem(409, "PAUSE_REQUESTED", "正在等待安全点暂停，禁止受托端领取推进指令")
        return None

    cur_rec = s.latest(LIVE_COLLAB_MSG_KIND, picked["id"])
    new_epoch = int(picked.get("lease_epoch") or 0) + 1
    upd = dict(
        picked,
        state="claimed",
        lease_holder=client_id,
        lease_epoch=new_epoch,
        lease_expires_at=now(lease_sec),
        updated_at=ts,
        status_reason="reclaimed_after_lease_expiry" if picked.get("state") in ("claimed", "executing") else "claimed",
    )
    _save_msg(s, upd, cur_rec["id"])
    if upd.get("intent") == "verify_sample_keys":
        cstate["precheck_status"] = "running"
        _save_collab_state(s, rb["id"], cstate)
    touch_presence(s, rb["id"], client_id=client_id, client_kind=client_kind, active_msg_id=upd["id"])
    lc.append_live_event(
        s, rb["id"], actor=client_kind or "mcp_delegate", action=f"collab:claim:{upd['intent']}", status="running",
        note=f"受托客户端已领取指令（第 {new_epoch} 任租约）：{upd.get('intent_label')}",
        request_id=upd.get("request_id"), node_key=upd.get("node_key"),
        payload={"msg_id": upd["id"], "lease_epoch": new_epoch, "intent": upd.get("intent")},
    )
    return upd


def report_command_progress(
    s, broker, rb: dict, msg_id: str, body: dict, *, client_id: str, client_kind: str, plan: dict | None = None,
) -> tuple[dict, bool]:
    """Fenced, idempotent status/result feedback from the independent delegate client."""
    rec = s.latest(LIVE_COLLAB_MSG_KIND, msg_id)
    require(rec is not None, "未找到协作指令", 404)
    m = rec["body"]
    if m.get("pilot_run_id") != rb["id"]:
        raise Problem(409, "WRONG_TASK", "回写任务与当前协作指令绑定不一致，拒绝写入")
    idem_key = str(body.get("idempotency_key") or "").strip()[:160]
    if idem_key and m.get("final_ack_key") == idem_key and m.get("state") in _MSG_TERMINAL_STATES:
        return m, True
    if m.get("state") in _MSG_TERMINAL_STATES:
        raise Problem(409, "MESSAGE_ALREADY_TERMINAL", "协作指令已结束，拒绝迟到状态覆盖")
    req_epoch = body.get("lease_epoch")
    if not isinstance(req_epoch, int) or isinstance(req_epoch, bool) or req_epoch != int(m.get("lease_epoch") or 0):
        raise Problem(409, "STALE_LEASE_EPOCH", "租约代次已过期或不匹配，拒绝旧客户端写入")
    if m.get("lease_holder") != client_id:
        raise Problem(409, "LEASE_HOLDER_MISMATCH", "当前租约属于其他受托客户端，拒绝写入")

    status = str(body.get("status") or "").strip()
    if status not in ("executing", "completed", "rejected", "failed", "handed_off"):
        raise Problem(422, "INVALID_STATUS", "不支持的回写状态")
    intent = m.get("intent")
    ev_dig = str(body.get("evidence_digest") or "").strip()[:64] or m.get("evidence_digest")
    reason = str(body.get("reason") or "").strip()[:80]

    # Server-verified invariants: workers CANNOT forge verification completion or premature handoff.
    if intent == "verify_sample_keys" and status == "completed":
        ev = get_latest_precheck_evidence(s, rb["id"])
        pl_dig = (plan or {}).get("frozen_spec_digest")
        if (
            not ev
            or ev.get("plan_id") != rb.get("plan_id")
            or (pl_dig and ev.get("frozen_spec_digest") != pl_dig)
            or ev.get("verification_status") != "verified"
            or ev.get("source_verified") is not True
            or ev.get("projection_verified") is not True
            or not ev_dig
            or ev.get("evidence_digest") != ev_dig
        ):
            raise Problem(
                409, "VERIFICATION_EVIDENCE_MISSING",
                "缺少服务端持久化的双层已核验证据或摘要不匹配，拒绝将样本键核验标记为已完成",
            )
    if intent == "pause_and_handoff" and status in ("handed_off", "completed"):
        if in_flight_nodes(rb):
            raise Problem(
                409, "STEP_STILL_RUNNING",
                "当前步骤仍在运行，必须等待调度器确认安全点结束后才能完成人工接手",
            )

    summary = str(body.get("summary") or m.get("summary") or "").strip()[:240]
    next_effect = str(body.get("next_stage_effect") or "").strip()[:240] or m.get("next_stage_effect")
    ts = now()
    is_final = status in ("completed", "rejected", "failed", "handed_off")
    upd = dict(
        m,
        state="handed_off" if status == "handed_off" else status,
        summary=summary,
        evidence_digest=ev_dig,
        next_stage_effect=next_effect,
        status_reason=reason or status,
        updated_at=ts,
        lease_expires_at=(None if is_final else now(DEFAULT_LEASE_SECONDS)),
        final_ack_key=(idem_key or str(uuid.uuid4())) if is_final else m.get("final_ack_key"),
    )
    _save_msg(s, upd, rec["id"])

    cstate = get_collab_state(s, rb["id"])
    if intent == "verify_sample_keys":
        if status == "completed":
            cstate["precheck_status"] = "passed"
            cstate["precheck_digest"] = ev_dig
            cstate["verification_status"] = "verified"
            cstate["next_step_hint"] = next_effect or "样本键已核验通过，可继续下一步"
        elif status in ("rejected", "failed"):
            if reason == "METADATA_ONLY_NOT_VERIFIED":
                cstate["precheck_status"] = "metadata_only"
                cstate["verification_status"] = "metadata_only"
            else:
                cstate["precheck_status"] = "rejected" if status == "rejected" else "failed"
                cstate["verification_status"] = "unverifiable"
            cstate["precheck_digest"] = None
            cstate["next_step_hint"] = summary
        elif status == "executing":
            cstate["precheck_status"] = "running"
    elif intent == "pause_and_handoff" and status in ("handed_off", "completed"):
        cstate["handoff_state"] = "handed_off"
        cstate["next_step_hint"] = "已到达安全点并完成交接，接手期间禁止 Agent 推进"
    elif intent == "reply_question" and status == "completed":
        choice = (m.get("decision") or {}).get("choice")
        if choice == "retain":
            cstate["next_step_hint"] = "受托客户端已读回“保留原定口径继续”并按原版分流推进"
        elif choice == "revise":
            cstate["handoff_state"] = "handed_off"
            cstate["revision_locked"] = True
            cstate["next_step_hint"] = "受托客户端已读回“停止本版并申请修订”，旧版本已锁定"
    elif intent == "return_to_agent" and status == "completed":
        if is_revision_locked(s, rb["id"], cstate):
            raise Problem(409, "REVISION_PENDING", "旧版本已锁定待修订，拒绝交回执行")
        cstate["handoff_state"] = "agent_active"
        cstate["next_step_hint"] = next_effect or "受托客户端已接回执行权，继续未完成步骤"
    _save_collab_state(s, rb["id"], cstate)

    touch_presence(s, rb["id"], client_id=client_id, client_kind=client_kind, active_msg_id=(None if is_final else msg_id))
    ev_st = {"executing": "running", "completed": "done", "handed_off": "done", "rejected": "failed", "failed": "failed"}[status]
    lc.append_live_event(
        s, rb["id"], actor=client_kind or "mcp_delegate", action=f"collab:{intent}:{status}", status=ev_st,
        note=summary[:240], request_id=m.get("request_id"), node_key=m.get("node_key"),
        payload={"msg_id": msg_id, "status": status, "evidence_digest": ev_dig, "next_stage_effect": next_effect, "lease_epoch": req_epoch},
    )
    return upd, False


def record_human_review(s, broker, rb: dict, body: dict) -> dict:
    """Persist an explicit human review record separate from automatic verification or auto-acceptance."""
    status = str(body.get("status") or "").strip()
    if status not in VALID_REVIEW_STATUSES:
        raise Problem(422, "INVALID_REVIEW_STATUS", "不支持的复核记录状态")
    note = str(body.get("note") or "").strip()[:500]
    prev = s.latest(LIVE_REVIEW_KIND, rb["id"])
    rec = {
        "schema": "live_review_record.v1",
        "pilot_run_id": rb["id"],
        "instance_id": broker.instance_id,
        "status": status,
        "label": VALID_REVIEW_STATUSES[status],
        "note": note,
        "auto_accepted": False,
        "recorded_by": "owner",
        "recorded_at": now(),
    }
    s.append(LIVE_REVIEW_KIND, rec, stream=rb["id"], previous=prev["id"] if prev else None)
    lc.append_live_event(
        s, rb["id"], actor="owner", action="human_review_recorded", status="done",
        note=f"已记录人工复核状态：{VALID_REVIEW_STATUSES[status]}（非自动正式接纳）",
        node_key="archive",
    )
    return rec


def build_owner_collab_view(s, pilot_run_id: str) -> dict:
    msgs = [sanitize_msg_for_owner(m) for m in list_msgs(s, pilot_run_id, after_seq=0)]
    cstate = get_collab_state(s, pilot_run_id)
    pres = presence_summary(s, pilot_run_id)
    revs = list_revisions(s, pilot_run_id)
    rev_rec = get_review_record(s, pilot_run_id)
    ev_rec = get_latest_precheck_evidence(s, pilot_run_id)
    run_rec = s.latest(r5c.PILOT_RUN_KIND, pilot_run_id)
    rb = run_rec["body"] if run_rec else None
    plan_rec = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"]) if rb and rb.get("plan_id") else None
    plan = plan_rec["body"] if plan_rec else None
    grant_id = ((plan or {}).get("asset") or {}).get("grant_id")
    if grant_id:
        grant = s.sql.execute("SELECT revoked_at, expires_at FROM data_grants WHERE id=?", (grant_id,)).fetchone()
        cstate["compute_state"] = ("revoked" if not grant or grant["revoked_at"] else
                                   "expired" if grant["expires_at"] <= now() else "current")
    rev_lock = is_revision_locked(s, pilot_run_id, cstate)
    cstate["revision_locked"] = bool(rev_lock)
    ver_status = cstate.get("verification_status") or ("verified" if ev_rec else "none")
    cstate["verification_status"] = ver_status
    cstate["verification_label"] = VERIFICATION_LABELS.get(ver_status, "未核验")
    gate_blocker = evaluate_execution_gate(s, rb, plan, context="view") if rb else None
    pending_q = next((m for m in reversed(msgs) if m.get("kind") == "agent_question" and m.get("state") == "awaiting_decision"), None)
    last_seq = max((int(m.get("seq") or 0) for m in msgs), default=0)
    needs_me = "none"
    if rev_lock:
        needs_me = "revision_pending"
    elif pending_q:
        needs_me = "decision"
    elif cstate.get("handoff_state") == "handed_off":
        needs_me = "handed_off"
    elif cstate.get("handoff_state") == "pause_requested":
        needs_me = "pause_requested"
    elif gate_blocker and gate_blocker["code"] in ("PRECHECK_FAILED", "PRECHECK_UNVERIFIED"):
        needs_me = "precheck_failed"
    return {
        "messages": msgs,
        "last_seq": last_seq,
        "state": cstate,
        "presence": pres,
        "pending_question": pending_q,
        "revisions": revs,
        "review_record": rev_rec,
        "precheck_evidence": ev_rec,
        "gate_blocker": gate_blocker,
        "in_flight_nodes": in_flight_nodes(rb),
        "needs_me": needs_me,
    }
