"""Argoism Live 01-R1 FastAPI router.

Execution is deliberately split into two durable stages:
  1. a request-bound Owner-visible handshake (in-memory, short lived, window specific);
  2. a server-side single-flight worker that owns a real restricted R5 MCP trigger and
     independent background status tracking.
No CLI process has to stay alive after the visible window has been opened.
"""
import asyncio
import hmac
import json
import logging
import os
import secrets
import sys
import threading
import time
import uuid

from fastapi import APIRouter, Request
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from argoism import (
    live_contracts as lc,
    r4_contracts as r4c,
    r5_contracts as r5c,
    r5_pilot,
    r5_preflight,
    research_assets as r_assets,
)
from argoism import live_collab as lcol
from argoism.auth import identity, owner
from argoism.core import Problem, now
from argoism.dataset_routes import Authorization, Key
from argoism.mixed_records import Records
from argoism.study_service import actor_for, require

router = APIRouter(prefix="/api/v1/live")

_TERMINAL_PHASES = {
    "complete", "complete_with_warnings", "failed", "quarantined",
    "cancelled", "revoked", "expired", "needs_reconcile", "stopped_drift",
}
_SUCCESS_PHASES = {"complete", "complete_with_warnings"}


def _broker(request: Request) -> lc.LocalLiveBroker:
    return request.app.state.live


def _owner_id_from_db(ledger) -> str | None:
    with ledger.connection() as sql:
        row = sql.execute("SELECT id FROM principals WHERE kind='owner' LIMIT 1").fetchone()
        return row[0] if row else None


def _parse_tool_text(res):
    if not res.content:
        return None
    txt = res.content[0].text
    try:
        return json.loads(txt)
    except Exception:
        return txt


async def _run_mcp_delegate_chain(port: int, pilot_run_id: str, delegate_token: str, on_step, stop_check) -> dict:
    """Real restricted R5 MCP trigger, followed by quiet background status tracking.

    The delegated trigger is complete when r5_request_execute returns a receipt. Polling
    r5_get_status afterwards never publishes trigger-node progress and never changes UI focus.
    """
    child_env = {
        **{k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "PYTHONPATH")},
        "ARGOISM_DELEGATE_TOKEN": delegate_token,
        "ARGOISM_R5_MCP": "1",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", "argoism.mcp_server", "--url", f"http://127.0.0.1:{port}/api/v1"],
        env=child_env,
    )
    idem_key = f"live-exec-{pilot_run_id}"
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            tools = sorted(t.name for t in listed.tools)
            on_step("tools/list", "done", f"已验证受限 MCP 工具集（{len(tools)} 项）", None, None)
            if stop_check():
                on_step("abort", "revoked", "配对已撤销或过期，未发起执行", None, None)
                return {"triggered": False, "reason": "pairing_invalidated"}

            disc = await session.call_tool("r5_discover", {"pilot_run_id": pilot_run_id})
            if disc.is_error:
                on_step("r5_discover", "failed", "受托范围发现失败", "r5_discover", None)
                return {"triggered": False, "reason": "discover_failed"}
            on_step("r5_discover", "done", "已核对受托范围与允许动作", "r5_discover", None)

            plan = await session.call_tool("r5_get_plan", {"pilot_run_id": pilot_run_id})
            if plan.is_error:
                on_step("r5_get_plan", "failed", "读取冻结计划失败", "r5_get_plan", None)
                return {"triggered": False, "reason": "plan_failed"}
            on_step("r5_get_plan", "done", "已读取冻结规格与范围", "r5_get_plan", None)

            if stop_check():
                on_step("abort", "revoked", "触发前授权已失效，停止执行", None, None)
                return {"triggered": False, "reason": "pairing_invalidated"}

            try:
                ex = await session.call_tool("r5_request_execute", {
                    "pilot_run_id": pilot_run_id,
                    "idempotency_key": idem_key,
                })
            except Exception:
                # The request may already be committed on the R5 ledger. A lost response is
                # NOT a rejection: reconcile against the persisted receipt before saying anything.
                return {"triggered": False, "unknown": True, "reason": "execute_transport_error"}
            ex_data = _parse_tool_text(ex)
            if ex.is_error:
                err_txt = json.dumps(ex_data, ensure_ascii=False) if isinstance(ex_data, (dict, list)) else str(ex_data or "")
                matched_gate = next((code for code in lcol.GATE_BLOCK_CODES if code in err_txt), None)
                if matched_gate:
                    on_step("r5_request_execute", "pending", f"单次执行触发被协作门禁暂缓（{matched_gate}）", "r5_request_execute", None)
                    return {"triggered": False, "blocked_by_gate": True, "reason": matched_gate}
                on_step("r5_request_execute", "failed", "单次执行触发被明确拒绝", "r5_request_execute", None)
                return {"triggered": False, "reason": "execute_rejected"}
            if not isinstance(ex_data, dict) or not ex_data.get("receipt_id"):
                return {"triggered": False, "unknown": True, "reason": "execute_response_incomplete"}
            receipt = ex_data["receipt_id"]
            dedup = bool(ex_data.get("deduplicated"))
            on_step(
                "r5_request_execute", "done",
                "复用已有触发回执" if dedup else "已取得唯一触发回执",
                "r5_request_execute", receipt,
            )

            # From here on this is background reconciliation only. Do not emit mcp_delegate events.
            last_phase = ex_data.get("phase") or "active"
            deadline = time.monotonic() + 3600
            while time.monotonic() < deadline:
                if stop_check():
                    return {"triggered": True, "tracking": "interrupted", "last_phase": last_phase, "receipt_id": receipt}
                try:
                    st = await session.call_tool("r5_get_status", {"pilot_run_id": pilot_run_id, "after": 0})
                except Exception:
                    return {"triggered": True, "tracking": "error", "last_phase": last_phase, "receipt_id": receipt}
                st_data = _parse_tool_text(st)
                if st.is_error or not isinstance(st_data, dict):
                    return {"triggered": True, "tracking": "error", "last_phase": last_phase, "receipt_id": receipt}
                last_phase = st_data.get("phase") or last_phase
                if last_phase in _TERMINAL_PHASES:
                    return {"triggered": True, "tracking": "terminal", "last_phase": last_phase, "receipt_id": receipt}
                await asyncio.sleep(0.85)
            return {"triggered": True, "tracking": "timeout", "last_phase": last_phase, "receipt_id": receipt}


# ---------------------------------------------------------------------------
# Durable request helpers


def _save_request(s, body: dict) -> dict:
    old = s.latest(lc.LIVE_REQUEST_KIND, body["id"])
    s.append(lc.LIVE_REQUEST_KIND, body, stream=body["id"], previous=old["id"] if old else None)
    return body


def _request_rec(s, request_id: str):
    return s.latest(lc.LIVE_REQUEST_KIND, request_id)


def _finish_request(s, b: lc.LocalLiveBroker, rq: dict, state: str, reason: str, note: str, *, event_status: str | None = None, **extra) -> dict:
    if rq.get("state") in lc.LIVE_TERMINAL_REQUEST_STATES:
        return rq
    upd = dict(rq, state=state, terminal_reason=reason, updated_at=now(), handshake_nonce=None, **extra)
    _save_request(s, upd)
    b.revoke_handshake(rq["id"], reason)
    status = event_status or ("done" if state in ("completed", "reused_receipt") else "failed")
    if rq.get("pilot_run_id"):
        lc.append_live_event(
            s, rq["pilot_run_id"], actor="local_client", action="run-approved", status=status,
            note=note[:240], request_id=rq["id"], receipt_id=rq.get("trigger_receipt_id"),
            node_key="antigravity_request",
        )
    return upd


def _refresh_request_state(s, b: lc.LocalLiveBroker, rq: dict) -> dict:
    """Lazily persist expiry/pairing invalidation for untriggered requests."""
    if rq.get("state") not in lc.LIVE_PRETRIGGER_STATES:
        return rq
    if (rq.get("expires_at") or "") <= now():
        return _finish_request(
            s, b, rq, "expired", "request_expired",
            "执行请求已超过等待期限，未触发；请重新发起。", event_status="expired",
        )
    if rq.get("state") == "awaiting_window":
        pr_rec = s.latest(lc.LIVE_PAIRING_KIND, rq.get("pairing_id") or "") if rq.get("pairing_id") else None
        pr = pr_rec["body"] if pr_rec else None
        reason = None
        if not pr:
            reason = "pairing_missing"
        elif pr.get("revoked_at"):
            reason = "pairing_revoked"
        elif (pr.get("expires_at") or "") <= now():
            reason = "pairing_expired"
        elif not pr.get("allow_execute"):
            reason = "execute_permission_withdrawn"
        elif not b.has_token(pr["id"]):
            reason = "pairing_token_missing"
        if reason:
            return _finish_request(
                s, b, rq, "invalidated", reason,
                "本次执行请求的配对授权已失效，未触发且不会转交给其他配对。", event_status="invalidated",
            )
    return rq


def _invalidate_requests(
    s, b: lc.LocalLiveBroker, run_id: str, *, state: str, reason: str, note: str,
    event_status: str, exclude_request_id: str | None = None, pairing_id: str | None = None,
) -> list[dict]:
    changed = []
    for h in list(s.heads(lc.LIVE_REQUEST_KIND)):
        rq = h["body"]
        if rq.get("action") != "run-approved" or rq.get("state") not in lc.LIVE_PRETRIGGER_STATES:
            continue
        if rq.get("id") == exclude_request_id:
            continue
        if pairing_id is not None and rq.get("pairing_id") != pairing_id:
            continue
        related = rq.get("pilot_run_id") == run_id or run_id in (rq.get("candidate_run_ids") or [])
        if not related:
            continue
        changed.append(_finish_request(s, b, rq, state, reason, note, event_status=event_status))
    return changed


def _pairing_info_for(s, b: lc.LocalLiveBroker, rb: dict | None, rq: dict | None = None):
    if rq and rq.get("pairing_id"):
        rec = s.latest(lc.LIVE_PAIRING_KIND, rq["pairing_id"])
        return lc.sanitize_pairing(rec["body"], b) if rec else None
    if rb:
        rec = lc.find_pairing_for_run(s, rb["id"])
        return lc.sanitize_pairing(rec, b) if rec else None
    return None


def _receipt_evidence(s, rq: dict, rb: dict | None) -> dict:
    """Verify a persisted R5 delegate receipt belongs to exactly this Live request.

    Evidence lives in the real R5 run record (delegate_trigger). It must match the
    request's frozen spec, project, run, pairing delegate, trigger ownership and
    the deterministic idempotency key. Matching is never done by run id alone.
    """
    if not rq or rq.get("action") != "run-approved" or not rb:
        return {"kind": "none"}
    if (rb.get("id") != rq.get("pilot_run_id") or rb.get("project_id") != rq.get("project_id")
            or rb.get("plan_id") != rq.get("plan_id")):
        return {"kind": "mismatch", "reason": "run_binding_mismatch"}
    plan_rec = s.latest(r5c.PILOT_PLAN_KIND, rq.get("plan_id") or "")
    if not plan_rec or (plan_rec["body"].get("frozen_spec_digest") or "") != (rq.get("frozen_spec_digest") or ""):
        return {"kind": "mismatch", "reason": "frozen_spec_mismatch"}
    pr_rec = s.latest(lc.LIVE_PAIRING_KIND, rq.get("pairing_id") or "") if rq.get("pairing_id") else None
    if not pr_rec:
        return {"kind": "none", "reason": "pairing_missing"}
    pr = pr_rec["body"]
    if pr.get("pilot_run_id") != rq.get("pilot_run_id") or pr.get("project_id") != rq.get("project_id"):
        return {"kind": "mismatch", "reason": "pairing_binding_mismatch"}
    owner_request = pr.get("trigger_request_id") or pr.get("request_id")
    if owner_request != rq.get("id"):
        return {"kind": "other_request" if owner_request else "mismatch", "reason": "trigger_owner_mismatch"}
    trig = rb.get("delegate_trigger") or None
    if not trig:
        return {"kind": "none", "reason": "not_submitted"}
    if trig.get("delegate_id") != pr.get("delegate_id"):
        return {"kind": "other_delegate", "receipt_id": trig.get("receipt_id"), "reason": "delegate_mismatch"}
    if trig.get("idempotency_key") != f"live-exec-{rq.get('pilot_run_id')}":
        return {"kind": "mismatch", "reason": "idempotency_key_mismatch"}
    if not trig.get("receipt_id"):
        return {"kind": "none", "reason": "receipt_missing"}
    return {
        "kind": "confirmed", "receipt_id": trig["receipt_id"], "delegate_id": trig.get("delegate_id"),
        "idempotency_key": trig.get("idempotency_key"), "at": trig.get("at"),
    }


def _record_receipt(s, rq: dict, reported_receipt: str):
    """Attribute a receipt returned by r5_request_execute only when persisted evidence matches."""
    rec = s.latest(r5c.PILOT_RUN_KIND, rq.get("pilot_run_id") or "")
    ev = _receipt_evidence(s, rq, rec["body"] if rec else None)
    if ev.get("kind") == "confirmed":
        new = dict(rq, state="triggered", trigger_receipt_id=ev["receipt_id"], receipt_status="confirmed",
                   tracking_state=(rq.get("tracking_state") if rq.get("tracking_state") == "interrupted" else "active"),
                   updated_at=now())
        _save_request(s, new)
        return new, "confirmed"
    if ev.get("kind") in ("other_delegate", "other_request"):
        new = dict(rq, state="reused_receipt", trigger_receipt_id=reported_receipt, receipt_status="reused",
                   deduplicated=True, updated_at=now(), terminal_reason=ev.get("reason") or "already_triggered")
        _save_request(s, new)
        return new, "reused"
    if rq.get("state") == "triggering":
        new = dict(rq, state="receipt_unknown", receipt_status="unknown", updated_at=now())
        _save_request(s, new)
        return new, "unknown"
    return rq, "none"


def _reconcile_request(s, b: lc.LocalLiveBroker | None, rq: dict, rb: dict | None = None) -> dict:
    """Single reconciliation path for the trigger callback, exceptions and every read view.

    Only a verified receipt makes a request "started". A missing receipt after a
    possibly-committed submit stays unknown (not failed, not retried). If the run
    already reached a terminal phase while this request was triggered, close it
    here too so restart/read paths agree with the worker path.
    """
    if not rq or rq.get("action") != "run-approved":
        return rq
    state = rq.get("state")
    if state not in ("triggering", "receipt_unknown", "failed", "triggered"):
        return rq
    if rb is None and rq.get("pilot_run_id"):
        rec = s.latest(r5c.PILOT_RUN_KIND, rq["pilot_run_id"])
        rb = rec["body"] if rec else None
    ev = _receipt_evidence(s, rq, rb)
    phase = (rb or {}).get("phase")
    if ev.get("kind") == "confirmed":
        receipt = ev["receipt_id"]
        if state in ("triggering", "receipt_unknown") or (state == "failed" and rq.get("receipt_status") != "confirmed"):
            worker_live = bool(b is not None and b.is_worker_running(rq.get("pilot_run_id") or ""))
            recovered_tracking = "active" if (state == "triggering" and worker_live) else "interrupted"
            if rq.get("tracking_state") == "interrupted":
                recovered_tracking = "interrupted"
            new = dict(rq, state="triggered", trigger_receipt_id=receipt, receipt_status="confirmed",
                       tracking_state=recovered_tracking,
                       updated_at=now(), reconciled_at=now(), reconciled_from=state)
            new["terminal_reason"] = None
            new.pop("completed_at", None)
            new.pop("terminal_phase", None)
            new["reconciliations"] = [*(rq.get("reconciliations") or []), dict(
                at=now(), kind="receipt_recovered", from_state=state, to_state="triggered",
                receipt_id=receipt, evidence="persisted_run_delegate_trigger_matches_request_binding")]
            _save_request(s, new)
            lc.append_live_event(
                s, rq["pilot_run_id"], actor="receipt_reconciler", action="reconcile_receipt", status="done",
                note="对账：持久化运行与回执证明本次请求已提交执行，恢复为已确认执行（未重新触发）。",
                request_id=rq["id"], receipt_id=receipt, node_key="antigravity_request")
            rq = new
            state = "triggered"
        elif state == "triggered" and not rq.get("trigger_receipt_id"):
            new = dict(rq, trigger_receipt_id=receipt, receipt_status="confirmed", updated_at=now())
            _save_request(s, new)
            rq = new
        if state == "triggered" and phase in _TERMINAL_PHASES:
            ok = phase in _SUCCESS_PHASES
            target = "completed" if ok else "failed"
            new = dict(rq, state=target, receipt_status="confirmed", tracking_state="terminal",
                       terminal_phase=phase, completed_at=now(), updated_at=now())
            new["reconciliations"] = [*(rq.get("reconciliations") or []), dict(
                at=now(), kind="terminal_from_persisted_run", from_state="triggered", to_state=target,
                phase=phase, receipt_id=receipt)]
            _save_request(s, new)
            lc.append_live_event(
                s, rq["pilot_run_id"], actor="receipt_reconciler", action="reconcile_terminal",
                status="done" if ok else "failed",
                note=f"对账：持久化运行已到终态（{phase}），本次请求随之结束；未重新计算。",
                request_id=rq["id"], receipt_id=receipt, node_key="antigravity_request")
            rq = new
        elif rq.get("state") == "triggered" and b is not None and not b.is_worker_running(rq.get("pilot_run_id") or ""):
            # Service reopened (or the worker vanished) without a live status channel.
            # The receipt stays valid; only the tracking channel is honestly reported as interrupted.
            if rq.get("tracking_state") != "interrupted":
                new = dict(rq, tracking_state="interrupted", follow_state=rq.get("follow_state") or "worker_missing",
                           updated_at=now(), reconciled_at=now())
                new["reconciliations"] = [*(rq.get("reconciliations") or []), dict(
                    at=now(), kind="tracking_interrupted_no_worker", from_state="triggered", to_state="triggered",
                    receipt_id=receipt)]
                _save_request(s, new)
                lc.append_live_event(
                    s, rq["pilot_run_id"], actor="receipt_reconciler", action="tracking_interrupted",
                    status="failed",
                    note="对账：服务重开或后台跟踪不再运行；回执仍然有效，研究状态以原任务记录为准，不会重新触发。",
                    request_id=rq["id"], receipt_id=receipt, node_key="mcp_status_watch")
                rq = new
        return rq
    if state == "triggering":
        if b is not None and b.is_worker_running(rq.get("pilot_run_id") or ""):
            return rq
        new = dict(rq, state="receipt_unknown", receipt_status="unknown", updated_at=now(),
                   reconciled_at=now(), reconciled_from=state)
        new["reconciliations"] = [*(rq.get("reconciliations") or []), dict(
            at=now(), kind="receipt_unconfirmed", from_state=state, to_state="receipt_unknown",
            evidence=ev.get("reason") or ev.get("kind"))]
        _save_request(s, new)
        lc.append_live_event(
            s, rq["pilot_run_id"], actor="receipt_reconciler", action="reconcile_receipt", status="pending",
            note="对账：尚未确认本次请求的执行回执；不会自动重试或重新计算。",
            request_id=rq["id"], node_key="antigravity_request")
        return new
    return rq


def _receipt_status_of(rq: dict) -> str:
    rs = rq.get("receipt_status")
    if rs:
        return rs
    state = rq.get("state")
    if state == "reused_receipt":
        return "reused"
    if state == "receipt_unknown":
        return "unknown"
    if state in ("triggered", "completed") and rq.get("trigger_receipt_id"):
        return "confirmed"
    if state == "failed":
        return "confirmed" if rq.get("trigger_receipt_id") else "rejected"
    return "none"


def _request_summary(rq: dict, rb: dict | None, pr_info: dict | None, b: lc.LocalLiveBroker | None = None) -> dict:
    state = rq.get("state")
    rb = rb or {}
    pr_info = pr_info or {}
    run_receipt = (rb.get("delegate_trigger") or {}).get("receipt_id")
    is_exec_intent = rq.get("action") == "run-approved"
    receipt_status = _receipt_status_of(rq) if is_exec_intent else "none"
    owned_receipt = rq.get("trigger_receipt_id") if (is_exec_intent and receipt_status == "confirmed") else None
    # A reused receipt belongs to SOMEONE ELSE's trigger: expose it only as a deduplicated pointer.
    reused_receipt = (rq.get("trigger_receipt_id") or run_receipt) if (is_exec_intent and state == "reused_receipt") else None
    trigger_receipt = owned_receipt or reused_receipt
    started = bool(owned_receipt) and state in ("triggered", "completed", "failed")
    tracking_state = None
    if is_exec_intent and state in ("triggered", "completed", "failed") and receipt_status == "confirmed":
        tracking_state = rq.get("tracking_state")
        if not tracking_state:
            if state in ("completed", "failed"):
                tracking_state = "terminal"
            elif rq.get("follow_state") in ("interrupted", "error", "timeout"):
                tracking_state = "interrupted"
            else:
                tracking_state = "active"
    phase = rb.get("phase")
    # For execution intents the request state is authoritative. A run reaching a terminal
    # phase must first be reconciled by _reconcile_request; it cannot by itself mark
    # an unrelated/unknown request terminal. Watch/follow intents only observe history.
    is_terminal = state in lc.LIVE_TERMINAL_REQUEST_STATES or (not is_exec_intent and phase in _TERMINAL_PHASES)
    grant = b.handshake_for(rq["id"]) if (b is not None and rq.get("action") == "run-approved") else None
    return dict(
        ok=True,
        accepted=state not in ("rejected", "no_task"),
        action=rq.get("action"),
        request_id=rq["id"],
        state=state,
        status=state,
        message=_state_message(state, phase, rq),
        alias=rq.get("alias") or "",
        requested_alias=rq.get("requested_alias") or "",
        instance_id=rq.get("instance_id"),
        window_session_id=rq.get("window_session_id") or "",
        project_id=rq.get("project_id"),
        pilot_run_id=rq.get("pilot_run_id"),
        candidate_run_ids=rq.get("candidate_run_ids") or [],
        candidate_count=len(rq.get("candidate_run_ids") or []),
        plan_id=rq.get("plan_id"),
        frozen_spec_digest=rq.get("frozen_spec_digest"),
        pairing_id=rq.get("pairing_id"),
        pairing_state=pr_info.get("state") or "missing",
        allow_execute=bool(rq.get("allow_execute")) if state not in ("awaiting_owner_confirm",) else False,
        needs_approval=state in ("awaiting_owner_confirm", "ambiguous"),
        needs_owner_confirmation=state in ("awaiting_owner_confirm", "ambiguous"),
        needs_pairing=state in ("awaiting_owner_confirm", "ambiguous"),
        needs_selection=state == "ambiguous",
        ui_ready=bool(grant),
        phase=phase,
        paused=bool(rb.get("paused")),
        is_terminal=is_terminal,
        started=started,
        receipt_status=receipt_status,
        tracking_state=tracking_state,
        needs_reconcile=state == "receipt_unknown",
        reconciled_at=rq.get("reconciled_at"),
        reconciliation_count=len(rq.get("reconciliations") or []),
        trigger_receipt_id=trigger_receipt,
        run_receipt_id=run_receipt,
        deduplicated=bool(rq.get("deduplicated")),
        worker_active=bool(b.is_worker_running(rq["pilot_run_id"])) if (b is not None and rq.get("pilot_run_id")) else False,
        terminal_reason=rq.get("terminal_reason"),
        expires_at=rq.get("expires_at"),
        message_code=state,
    )


def _state_message(state: str, phase: str | None, rq: dict) -> str:
    if state == "triggered":
        tracking = rq.get("tracking_state") or ("interrupted" if rq.get("follow_state") in ("interrupted", "error", "timeout") else "active")
        if tracking == "interrupted":
            return "已取得唯一执行回执，但后台状态跟踪已中断；回执仍然有效，研究是否结束请以原任务记录为准。"
        return "已取得唯一执行回执，研究正在后台推进并由窗口持续跟随。"
    if state == "failed":
        rs = _receipt_status_of(rq)
        if rs != "confirmed" or not rq.get("trigger_receipt_id"):
            return "本次请求在提交执行前未获放行，未触发研究；不会自动重试。"
        if phase == "quarantined":
            return "研究已完成比对但未通过核验，结果已隔离；执行请求进入终态，不会自动重试。"
        return "研究已结束但未形成通过的结果；执行请求进入终态，不会自动重试。"
    return {
        "awaiting_owner_confirm": "请在已打开的可信窗口确认任务、授权范围与本次请求。确认后将自动继续，无需重新发令。",
        "awaiting_window": "已授权，等待对应监看窗口完成当前请求的可见性确认。",
        "triggering": "监看窗口已确认就绪，正由本机受托客户端取得执行回执。",
        "receipt_unknown": "尚未确认本次请求的执行回执。请核对原任务或稍后重新核对；不会自动重试或重新计算。",
        "completed": "本次研究已到终态，结果与证据已归档。",
        "reused_receipt": "该任务已由其他请求或委托触发；此处复用现有回执，本次请求未重复执行。",
        "terminal_history": "该任务已结束，仅供查看历史，不会再触发执行。",
        "expired": "请求等待已过期，未触发。",
        "cancelled": "请求已取消，未触发。",
        "invalidated": "请求绑定的配对或授权已失效，未触发。",
        "superseded": "原请求未获确认；后续新配对不会接收该旧命令。",
        "no_task": "没有找到可执行或可查看的匹配任务。",
        "ambiguous": "存在多个候选任务，请在可信窗口明确选择；不会自动选择最新一条。",
        "observing": "仅查看当前任务，零执行。",
        "history": "仅查看当前任务历史，零执行。",
    }.get(state, "请求状态已更新。")


def _public_run_summary(s, rb: dict) -> dict:
    rec = s.latest(r4c.PROJECT_KIND, rb.get("project_id") or "")
    title = rec["body"].get("title") if rec else ""
    return dict(
        id=rb["id"], child_id=rb.get("child_id"), phase=rb.get("phase"), paused=bool(rb.get("paused")),
        evidence_origin=rb.get("evidence_origin"), title=title or "",
    )


def _request_detail(s, b: lc.LocalLiveBroker, rq: dict) -> dict:
    rb_rec = s.latest(r5c.PILOT_RUN_KIND, rq["pilot_run_id"]) if rq.get("pilot_run_id") else None
    rb = rb_rec["body"] if rb_rec else None
    rq = _reconcile_request(s, b, rq, rb)
    pr_info = _pairing_info_for(s, b, rb, rq)
    candidate_ids = list(dict.fromkeys([x for x in (rq.get("candidate_run_ids") or []) if x] or ([rq["pilot_run_id"]] if rq.get("pilot_run_id") else [])))
    candidates = []
    for rid in candidate_ids:
        rec = s.latest(r5c.PILOT_RUN_KIND, rid)
        if rec:
            candidates.append(_public_run_summary(s, rec["body"]))
    out = _request_summary(rq, rb, pr_info, b)
    out.update(
        schema="live_request_detail.v1",
        created_at=rq.get("created_at"),
        updated_at=rq.get("updated_at"),
        handshake_nonce=rq.get("handshake_nonce") if rq.get("state") == "awaiting_window" else None,
        handshake_ttl_seconds=lc.LIVE_HANDSHAKE_TTL_SECONDS,
        revision=rq.get("revision", 0),
        candidates=candidates,
        needs_selection=len(candidates) > 1 and rq.get("state") in ("awaiting_owner_confirm", "ambiguous"),
    )
    return out


def _create_pairing_for_run(
    s, b: lc.LocalLiveBroker, rb: dict, *, alias: str, allow_execute: bool,
    ttl_seconds: int = 1800, request_id: str | None = None,
) -> tuple[dict, str]:
    exp = min(now(ttl_seconds), rb.get("expires_at") or now(ttl_seconds))
    acts = ["discover", "plan", "status"] + (["execute"] if allow_execute else [])
    dlg = r5c.issue_r5_delegate(
        s, rb["project_id"], rb["id"], allowed_actions=acts,
        allow_summary_disclosure=False, expires_at=exp,
        label=f"Live01-R1 Local Broker ({alias})",
    )
    pairing_id = str(uuid.uuid4())
    p_body = dict(
        schema="live_pairing.v1", id=pairing_id, owner_id=s.owner, instance_id=b.instance_id,
        project_id=rb["project_id"], pilot_run_id=rb["id"], alias=alias,
        delegate_id=dlg["delegate_id"], allow_execute=allow_execute,
        allow_summary_disclosure=False, expires_at=exp, revoked_at=None, created_at=now(),
        request_id=request_id,
    )
    s.append(lc.LIVE_PAIRING_KIND, p_body, stream=pairing_id)
    b.store_token(pairing_id, dlg["delegate_token"])
    lc.append_live_event(
        s, rb["id"], actor="owner", action="pair_live_client", status="done",
        note=f"已在可信窗口配对本机客户端（别名 {alias} · {'允许单次触发' if allow_execute else '仅观察'} · 不开放受托汇总）",
        request_id=request_id, node_key="mcp_delegate",
    )
    return p_body, dlg["delegate_token"]


def _revoke_pairing_rows(s, b: lc.LocalLiveBroker, run_id: str, *, reason: str) -> list[dict]:
    revoked = []
    for h in list(s.heads(lc.LIVE_PAIRING_KIND)):
        pb = h["body"]
        if pb.get("pilot_run_id") != run_id or pb.get("revoked_at"):
            continue
        upd = dict(pb, revoked_at=now(), revoke_reason=reason)
        s.append(lc.LIVE_PAIRING_KIND, upd, stream=pb["id"], previous=h["id"])
        b.drop_token(pb["id"])
        try:
            r5c.revoke_r5_delegate(s, run_id, pb["delegate_id"])
        except Problem:
            pass
        revoked.append(upd)
    return revoked


# ---------------------------------------------------------------------------
# Public non-secret identity


@router.get("/identity")
def live_identity(request: Request):
    b = _broker(request)
    fb = lc.frontend_build_info()
    return dict(
        schema="argoism_live_identity.v1", app=lc.APP_NAME, version=lc.LIVE_VERSION,
        instance_id=b.instance_id, mode="personal", ui_ready=fb["ui_ready"],
        frontend_build_sha256=fb["frontend_build_sha256"], last_ui_ping=b.last_ui_ping(),
        launch_id=b.launch_id,
    )


# ---------------------------------------------------------------------------
# Owner-authenticated Workbench endpoints


@router.get("/overview")
def live_overview(request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        runs_raw = r5c.list_pilot_runs(s)
        runs = []
        for rb in runs_raw:
            pl_rec = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])
            pl = pl_rec["body"] if pl_rec else {}
            item = r5_pilot.project_run_list_item(ledger, sql, s.owner, rb, pl)
            pr = lc.find_pairing_for_run(s, rb["id"])
            item["pairing"] = lc.sanitize_pairing(pr, b) if pr else None
            runs.append(item)
        pairings = [lc.sanitize_pairing(h["body"], b) for h in s.heads(lc.LIVE_PAIRING_KIND)]
        pairings.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        focus = b.latest_focus()
        if focus and focus.get("request_id"):
            freq = s.latest(lc.LIVE_REQUEST_KIND, focus["request_id"])
            if freq:
                rq_focus = freq["body"]
                focus = dict(focus, request_state=rq_focus.get("state"),
                             needs_monitor=(rq_focus.get("action") == "run-approved"
                                            and rq_focus.get("state") == "awaiting_window"))
            else:
                focus = dict(focus, request_state=None, needs_monitor=False)
        return dict(
            instance_id=b.instance_id, version=lc.LIVE_VERSION, viewer_ref=lc.viewer_ref(s.owner),
            runs=runs, pairings=pairings, last_ui_ping=b.last_ui_ping(), latest_focus=focus,
        )


@router.post("/pairings")
def create_pairing(body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    raw = body if isinstance(body, dict) else {}
    run_id = str(raw.get("pilot_run_id") or "").strip()
    require(bool(run_id), "缺少目标试验 run_id", 422)
    alias = lc.validate_alias(raw.get("alias") or lc.LIVE_DEFAULT_ALIAS)
    require(bool(alias), "配对别名不能为空", 422)
    allow_execute = r5c.strict_bool(raw.get("allow_execute"), "allow_execute", default=False)
    ttl_raw = raw.get("ttl_seconds")
    ttl = 1800 if ttl_raw is None else ttl_raw
    require(isinstance(ttl, int) and not isinstance(ttl, bool) and 60 <= ttl <= lc.LIVE_MAX_PAIRING_SECONDS,
            "配对有效期须为 60–3600 秒之间的整数", 422)

    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
        require(rec is not None, "未找到目标面板研究试验", 404)
        rb = rec["body"]
        old = _revoke_pairing_rows(s, b, run_id, reason="replaced_by_new_pairing")
        for pb in old:
            _invalidate_requests(
                s, b, run_id, state="invalidated", reason="pairing_replaced", event_status="invalidated",
                note="本次执行请求已失效（配对已替换），未触发且不会转交给新配对。", pairing_id=pb["id"],
            )
        pairing, _ = _create_pairing_for_run(
            s, b, rb, alias=alias, allow_execute=allow_execute, ttl_seconds=ttl,
        )
        # A fresh direct pairing never adopts an older unconfirmed CLI intent.
        _invalidate_requests(
            s, b, run_id, state="superseded", reason="pairing_created_without_request_confirmation",
            event_status="superseded",
            note="原执行请求未在可信窗口确认；新配对不会自动接收旧命令，未触发。",
        )
        return dict(pairing=lc.sanitize_pairing(pairing, b))


@router.post("/pairings/{pairing_id}/revoke")
def revoke_pairing(pairing_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        cur = s.latest(lc.LIVE_PAIRING_KIND, pairing_id)
        require(cur is not None, "未找到配对记录", 404)
        pb = cur["body"]
        if not pb.get("revoked_at"):
            upd = dict(pb, revoked_at=now(), revoke_reason="owner_revoked")
            s.append(lc.LIVE_PAIRING_KIND, upd, stream=pairing_id, previous=cur["id"])
            try:
                r5c.revoke_r5_delegate(s, pb["pilot_run_id"], pb["delegate_id"])
            except Problem:
                pass
            lc.append_live_event(
                s, pb["pilot_run_id"], actor="owner", action="revoke_live_pairing", status="revoked",
                note=f"负责人已撤销本机客户端配对（别名 {pb.get('alias')}）", node_key="mcp_delegate",
            )
        b.drop_token(pairing_id)
        # Only untriggered intents are invalidated. A running research task is never cancelled by closing a window.
        _invalidate_requests(
            s, b, pb["pilot_run_id"], state="invalidated", reason="pairing_revoked", event_status="invalidated",
            note="本次执行请求的配对已撤销，未触发且不会转交给其他配对。",
        )
        latest = s.latest(lc.LIVE_PAIRING_KIND, pairing_id)["body"]
        return dict(pairing=lc.sanitize_pairing(latest, b))


@router.get("/intents/{request_id}")
def owner_intent_detail(request_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = _request_rec(s, request_id)
        require(rec is not None, "未找到该实时请求记录", 404)
        rq = _refresh_request_state(s, b, rec["body"])
        return _request_detail(s, b, rq)


@router.post("/intents/{request_id}/authorize")
def owner_authorize_intent(request_id: str, body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    raw = body if isinstance(body, dict) else {}
    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = _request_rec(s, request_id)
        require(rec is not None, "未找到该实时请求记录", 404)
        rq = _refresh_request_state(s, b, rec["body"])
        require(rq.get("action") == "run-approved", "仅执行请求可在此确认授权", 409)
        require(rq.get("state") in ("awaiting_owner_confirm", "ambiguous"), "该请求已不在等待确认状态", 409)
        require((rq.get("expires_at") or "") > now(), "该执行请求已过期", 409)
        selected = str(raw.get("pilot_run_id") or "").strip()
        candidates = list(rq.get("candidate_run_ids") or ([rq["pilot_run_id"]] if rq.get("pilot_run_id") else []))
        require(bool(selected) and selected in candidates, "所选任务不属于本次请求的候选范围，请重新发起请求", 409)
        require(rq.get("pilot_run_id") in (None, "") or rq.get("pilot_run_id") == selected,
                "所选任务与本次请求绑定的目标不一致", 409)
        alias = lc.validate_alias(raw.get("alias") or rq.get("requested_alias") or "")
        require(bool(alias), "请确认本次请求的任务别名（1–32 位小写字母、数字、下划线或连字符）", 422)
        # Existing live pairings using the same alias for another run are a real ambiguity, never silently rebound.
        alias_runs = [p["pilot_run_id"] for p in lc.find_pairings_by_alias(s, alias) if p.get("pilot_run_id") != selected]
        require(not alias_runs, "该别名正被其他任务占用，请为本次请求选择不同的别名", 409)
        run_rec = s.latest(r5c.PILOT_RUN_KIND, selected)
        require(run_rec is not None, "未找到所选面板研究试验", 404)
        rb = run_rec["body"]
        require(rb.get("phase") == "awaiting_delegate" and not rb.get("delegate_trigger"), "该试验已不处于等待受托触发状态，不能重复触发", 409)
        require((rb.get("expires_at") or "") > now(), "所选试验许可已过期", 409)
        plan_rec = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])
        require(plan_rec is not None, "未找到目标试验的冻结规格", 409)
        plan = plan_rec["body"]

        old = _revoke_pairing_rows(s, b, selected, reason="replaced_by_request_authorization")
        for pb in old:
            _invalidate_requests(
                s, b, selected, state="invalidated", reason="pairing_replaced", event_status="invalidated",
                note="旧执行请求的配对已替换，未触发且不会转交给新配对。", pairing_id=pb["id"],
            )
        _invalidate_requests(
            s, b, selected, state="superseded", reason="another_request_confirmed", event_status="superseded",
            note="研究者确认了另一项执行请求，本旧请求已作废且未触发。", exclude_request_id=request_id,
        )
        pairing, _ = _create_pairing_for_run(
            s, b, rb, alias=alias, allow_execute=True, ttl_seconds=1800, request_id=request_id,
        )
        rq2 = dict(
            rq, state="awaiting_window", alias=alias, pairing_id=pairing["id"],
            project_id=rb["project_id"], pilot_run_id=selected, plan_id=rb["plan_id"],
            frozen_spec_digest=plan.get("frozen_spec_digest"), allow_execute=True,
            handshake_nonce=secrets.token_urlsafe(24), revision=int(rq.get("revision", 0)) + 1,
            authorized_at=now(), updated_at=now(), terminal_reason=None,
        )
        _save_request(s, rq2)
        b.set_focus(action="run-approved", alias=alias, pilot_run_id=selected, request_id=request_id)
        lc.append_live_event(
            s, selected, actor="owner", action="confirm_execution_request", status="done",
            note=f"研究者已在可信窗口确认任务、范围和本次请求（别名 {alias}），授权单次触发",
            request_id=request_id, node_key="antigravity_request",
        )
        lc.append_live_event(
            s, selected, actor="local_client", action="run-approved", status="pending",
            note=f"本次请求已获确认（别名 {alias}），等待同一监看窗口确认就绪",
            request_id=request_id, node_key="antigravity_request",
        )
        detail = _request_detail(s, b, rq2)
        detail["needs_approval"] = False
        detail["needs_owner_confirmation"] = False
        return detail


@router.post("/intents/{request_id}/cancel")
def owner_cancel_intent(request_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = _request_rec(s, request_id)
        require(rec is not None, "未找到该实时请求记录", 404)
        rq = _refresh_request_state(s, b, rec["body"])
        require(rq.get("action") == "run-approved", "仅未触发的执行请求可取消", 409)
        if rq.get("state") in lc.LIVE_PRETRIGGER_STATES:
            rq = _finish_request(
                s, b, rq, "cancelled", "owner_cancelled",
                "研究者已取消本次执行请求，未触发。", event_status="cancelled",
            )
            return _request_detail(s, b, rq)
        require(rq.get("state") in ("cancelled",), "该请求已进入执行交接，不能取消未触发的命令", 409)


@router.post("/ui-ready")
def mark_ui_ready(body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    raw = body if isinstance(body, dict) else {}
    request_id = str(raw.get("request_id") or "").strip()
    require(bool(request_id), "ui-ready 必须携带具体请求的 request_id", 422)
    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = _request_rec(s, request_id)
        require(rec is not None, "未找到该实时请求记录", 404)
        rq = _refresh_request_state(s, b, rec["body"])
        require(rq.get("action") == "run-approved", "只有本次 run-approved 请求可以握手；查看请求永不触发", 409)
        require(rq.get("state") == "awaiting_window",
                "该请求当前不需要或已不能进行窗口就绪确认", 409)
        require(str(raw.get("view_state") or "") == "visible_focused",
                "只有在监看视图实际可见且窗口聚焦时才能确认就绪", 409)
        require(hmac.compare_digest(str(raw.get("handshake_nonce") or ""), str(rq.get("handshake_nonce") or "")),
                "就绪确认不属于本次请求或已失效", 409)
        require(str(raw.get("window_session_id") or "") == str(rq.get("window_session_id") or ""),
                "窗口会话与本次请求不匹配", 409)
        require(str(raw.get("pilot_run_id") or "") == str(rq.get("pilot_run_id") or ""),
                "就绪确认的目标任务与本次请求不匹配", 409)
        require(str(raw.get("plan_id") or "") == str(rq.get("plan_id") or ""),
                "就绪确认的计划与本次请求不匹配", 409)
        require(str(raw.get("pairing_id") or "") == str(rq.get("pairing_id") or ""),
                "就绪确认的配对与本次请求不匹配", 409)

        run_rec = s.latest(r5c.PILOT_RUN_KIND, rq["pilot_run_id"])
        require(run_rec is not None, "未找到目标面板研究试验", 404)
        rb = run_rec["body"]
        plan_rec = s.latest(r5c.PILOT_PLAN_KIND, rq["plan_id"])
        require(plan_rec is not None, "未找到目标冻结规格", 409)
        plan = plan_rec["body"]
        require(hmac.compare_digest(str(raw.get("frozen_spec_digest") or ""), str(rq.get("frozen_spec_digest") or "")),
                "冻结规格摘要与请求绑定不一致", 409)
        require(rb.get("project_id") == rq.get("project_id") and rb.get("plan_id") == rq.get("plan_id"),
                "请求、项目与目标的绑定已变化", 409)
        require(plan.get("frozen_spec_digest") == rq.get("frozen_spec_digest"),
                "冻结规格已变化，请重新发起请求", 409)
        require(rq.get("instance_id") == b.instance_id, "实例与请求绑定不一致", 409)
        pr_rec = s.latest(lc.LIVE_PAIRING_KIND, rq.get("pairing_id") or "")
        require(pr_rec is not None, "请求绑定的配对不存在", 409)
        pr = pr_rec["body"]
        require(not pr.get("revoked_at") and (pr.get("expires_at") or "") > now() and bool(pr.get("allow_execute")),
                "当前配对未授权执行或已失效", 409)
        require(pr.get("pilot_run_id") == rq["pilot_run_id"] and pr.get("project_id") == rq.get("project_id"),
                "配对的实例、项目或试验绑定不一致", 409)
        require(b.has_token(pr["id"]), "内存受托令牌已清空，请在可信窗口重新授权本次请求", 409)
        require(rb.get("phase") == "awaiting_delegate" and not rb.get("delegate_trigger"),
                "试验已触发或不在等待受托触发状态，不会重复执行", 409)
        require((rb.get("expires_at") or "") > now(), "目标试验许可已过期", 409)
        lcol.check_execution_gate(s, rb, plan, context="ui_ready")
        r5_pilot.check_start(ledger, s, rb, plan)

    grant = b.mark_handshake(dict(
        request_id=request_id, nonce=rq["handshake_nonce"], window_session_id=rq["window_session_id"],
        pilot_run_id=rq["pilot_run_id"], project_id=rq["project_id"], plan_id=rq["plan_id"],
        pairing_id=rq["pairing_id"], frozen_spec_digest=rq["frozen_spec_digest"],
        revision=int(rq.get("revision", 0)), alias=rq.get("alias") or "",
        created_at=now(), last_seen_at=now(), expires_at=now(lc.LIVE_HANDSHAKE_TTL_SECONDS),
    ))
    result = _try_start_trigger(request.app, request, request_id, entry="ui_ready")
    return dict(
        ok=True, accepted=True, request_id=request_id, handshake_id=grant["handshake_id"],
        instance_id=b.instance_id, pilot_run_id=rq["pilot_run_id"], state=result.get("state"),
        started=result.get("started", False), trigger_receipt_id=result.get("trigger_receipt_id"),
    )


@router.post("/ui-handshake/heartbeat")
def ui_handshake_heartbeat(body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    raw = body if isinstance(body, dict) else {}
    request_id = str(raw.get("request_id") or "").strip()
    handshake_id = str(raw.get("handshake_id") or "").strip()
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = _request_rec(s, request_id)
        require(rec is not None, "未找到该实时请求记录", 404)
        rq = rec["body"]
        require(rq.get("action") == "run-approved" and rq.get("state") == "awaiting_window",
                "本次请求已不再等待窗口心跳", 409)
        require(hmac.compare_digest(str(raw.get("handshake_nonce") or ""), str(rq.get("handshake_nonce") or "")),
                "心跳握手凭据已失效", 409)
        require(str(raw.get("window_session_id") or "") == str(rq.get("window_session_id") or ""),
                "心跳窗口会话不匹配", 409)
    grant = b.touch_handshake(request_id, handshake_id, nonce=rq["handshake_nonce"], window_session_id=rq["window_session_id"])
    require(grant is not None, "窗口就绪确认已过期、失焦或被本次执行消费", 409)
    return dict(ok=True, request_id=request_id, handshake_id=grant["handshake_id"], expires_at=grant["expires_at"])


@router.post("/ui-handshake/revoke")
def ui_handshake_revoke(body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    raw = body if isinstance(body, dict) else {}
    request_id = str(raw.get("request_id") or "").strip()
    reason = str(raw.get("reason") or "window_not_visible_or_unfocused")[:60]
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = _request_rec(s, request_id)
        require(rec is not None, "未找到该实时请求记录", 404)
        pilot_id = rec["body"].get("pilot_run_id") or ""
    lock = b.trigger_lock(pilot_id) if pilot_id else threading.Lock()
    with lock:
        with ledger.connection(write=True) as sql:
            s = Records(sql, owner(identity(sql, authorization)))
            rec = _request_rec(s, request_id)
            if rec is None:
                raise Problem(404, "REQUEST_NOT_FOUND", "未找到该实时请求记录")
            rq = rec["body"]
            b.revoke_handshake(request_id, reason)
            # Once the trigger has been handed off, closing or hiding the window never cancels it.
            if rq.get("state") == "awaiting_window":
                rq2 = dict(
                    rq, handshake_nonce=secrets.token_urlsafe(24), revision=int(rq.get("revision", 0)) + 1,
                    updated_at=now(), handshake_revoked_at=now(), handshake_revoked_reason=reason,
                )
                _save_request(s, rq2)
                return dict(ok=True, request_id=request_id, state="awaiting_window", handshake_rotated=True)
            return dict(ok=True, request_id=request_id, state=rq.get("state"), handshake_rotated=False)


@router.get("/snapshot")
def live_snapshot(
    request: Request,
    pilot_run_id: str = "", alias: str = "", after_live: int = 0, after_pilot: int = 0,
    authorization: Authorization = None,
):
    ledger = request.app.state.ledger
    b = _broker(request)
    clean_alias = lc.validate_alias(alias) if alias else ""
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rb, mode, candidates = lc.resolve_target_run(s, alias=clean_alias, pilot_run_id=pilot_run_id.strip())
        if rb is None:
            safe_cands = []
            for cb in candidates:
                pl_rec = s.latest(r5c.PILOT_PLAN_KIND, cb["plan_id"])
                pl = pl_rec["body"] if pl_rec else {}
                item = r5_pilot.project_run_list_item(ledger, sql, s.owner, cb, pl)
                pr = lc.find_pairing_for_run(s, cb["id"])
                item["pairing"] = lc.sanitize_pairing(pr, b) if pr else None
                safe_cands.append(item)
            return dict(
                schema="live_snapshot.v1", instance_id=b.instance_id, viewer_ref=lc.viewer_ref(s.owner),
                server_ts=now(), match_mode=mode, alias=clean_alias, run=None, candidates=safe_cands,
            )

        pl = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]
        disp = r5_pilot.evaluate_owner_display(ledger, sql, s.owner, rb, pl)
        readable = bool(disp["results_readable"])
        pr = lc.find_pairing_for_run(s, rb["id"])
        pr_info = lc.sanitize_pairing(pr, b) if pr else None
        live_evs_all = lc.list_live_events(sql, s.owner, rb["id"], 0)
        live_evs_new = [e for e in live_evs_all if e["seq"] > max(0, int(after_live or 0))]
        pilot_evs_raw = r5c.list_events(sql, s.owner, rb["id"], max(0, int(after_pilot or 0)))
        pilot_evs = []
        for ev in pilot_evs_raw:
            if readable:
                pilot_evs.append(ev)
            else:
                ec = {k: v for k, v in ev.items() if k != "payload"}
                if ec.get("verb") in ("verified", "quarantined"):
                    ec["note"] = "[已脱敏：当前许可不允许展示结果数值]"
                pilot_evs.append(ec)

        r2_branches = r5_pilot.get_r2_branch_states(ledger, s.owner, rb.get("r2_run_id")) if rb.get("r2_run_id") else None
        tree = lc.build_execution_tree(
            rb, pl, live_evs_all, r2_branches, results_readable=readable, pairing_info=pr_info,
        )
        safe_result = None
        if readable and isinstance(rb.get("three_way"), dict):
            tw = rb["three_way"]
            safe_result = dict(
                three_way_match=bool(tw.get("three_way_match")), max_abs_diff=tw.get("max_abs_diff"),
                core=tw.get("core"), direction=tw.get("direction"),
                significance=tw.get("significance"), sample=tw.get("sample"),
            )
        trig = rb.get("delegate_trigger") or {}
        return dict(
            schema="live_snapshot.v1", instance_id=b.instance_id, viewer_ref=lc.viewer_ref(s.owner),
            server_ts=now(), match_mode=mode, alias=(pr_info or {}).get("alias") or clean_alias,
            run=dict(
                id=rb["id"], project_id=rb["project_id"], child_id=rb["child_id"],
                batch_kind=rb["batch_kind"], evidence_origin=rb["evidence_origin"], phase=rb["phase"],
                paused=bool(rb.get("paused")), terminal_reason=rb.get("terminal_reason"), accepted=False,
                budget_used=rb.get("budget_used"), created_at=rb.get("created_at"),
                updated_at=rb.get("updated_at"), expires_at=rb.get("expires_at"),
                delegate_trigger=rb.get("delegate_trigger"), results_readable=readable,
                evidence_retained=bool(disp["evidence_retained"]), disclosure_state=disp["disclosure_state"],
                disclosure_reason=disp["reason"], execution_started_at=trig.get("at"),
                execution_ended_at=rb.get("updated_at") if rb["phase"] in _TERMINAL_PHASES else None,
            ),
            plan_summary=dict(
                project_title=((s.latest(r4c.PROJECT_KIND, rb.get("project_id") or "") or {}).get("body", {}).get("title") or ""),
                dataset_name=(pl.get("asset") or {}).get("dataset_name"),
                snapshot_id=(pl.get("asset") or {}).get("snapshot_id"),
                snapshot_version=(pl.get("asset") or {}).get("snapshot_version"),
                frozen_spec_digest=pl.get("frozen_spec_digest"), ref_do_sha256=pl.get("ref_do_sha256"),
                source_file_sha256=((pl.get("identities") or {}).get("source") or {}).get("sha256") or (pl.get("asset") or {}).get("file_sha256"),
                projection_sha256=((pl.get("identities") or {}).get("projection") or {}).get("sha256") or (pl.get("asset") or {}).get("view_hash"),
                execution_trigger=pl.get("execution_trigger"),
                allowed_columns_count=len(pl.get("allowed_columns") or []),
            ),
            pairing=pr_info, tree=tree, result=safe_result,
            live_events=live_evs_new, live_events_last_seq=live_evs_all[-1]["seq"] if live_evs_all else after_live,
            pilot_events=pilot_evs, pilot_events_last_seq=pilot_evs_raw[-1]["seq"] if pilot_evs_raw else after_pilot,
            collab=lcol.build_owner_collab_view(s, rb["id"]),
            review_record=lcol.get_review_record(s, rb["id"]),
            is_terminal=rb["phase"] in _TERMINAL_PHASES, worker_active=b.is_worker_running(rb["id"]),
        )


# ---------------------------------------------------------------------------
# Local CLI endpoints


@router.post("/client/intent")
def client_intent(body: dict, request: Request):
    b = _broker(request)
    b.verify_client_request(request)
    raw = body if isinstance(body, dict) else {}
    action = lc.validate_action(raw.get("action") or "")
    require(action in ("watch", "run-approved", "follow", "status"), "该接口不接受 stop 动作", 422)
    alias = lc.validate_alias(raw.get("alias") or "")
    window_session = lc.validate_window_session(raw.get("window_session_id"), required=(action == "run-approved"))
    ledger = request.app.state.ledger
    owner_id = _owner_id_from_db(ledger)
    if not owner_id:
        return dict(ok=True, accepted=False, action=action, alias=alias, instance_id=b.instance_id,
                    status="space_uninitialized", state="space_uninitialized",
                    message="研究空间尚未初始化，请在已打开的窗口完成初始化")
    req_id = str(uuid.uuid4())
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        if action == "status":
            rb, mode, cands = lc.resolve_target_run(s, alias=alias)
            if rb is None:
                return dict(ok=True, accepted=False, action="status", request_id=None, alias=alias,
                            instance_id=b.instance_id, state=mode, status=mode, candidate_count=len(cands),
                            message="当前状态查询未定位到唯一任务")
            pr_info = _pairing_info_for(s, b, rb)
            trig = rb.get("delegate_trigger") or {}
            return dict(
                ok=True, accepted=True, action="status", request_id=None, alias=(pr_info or {}).get("alias") or alias,
                instance_id=b.instance_id, pilot_run_id=rb["id"], project_id=rb["project_id"], phase=rb["phase"],
                paused=bool(rb.get("paused")), is_terminal=rb["phase"] in _TERMINAL_PHASES,
                trigger_receipt_id=trig.get("receipt_id"), started=bool(trig),
                pairing_state=(pr_info or {}).get("state") or "missing",
                allow_execute=bool((pr_info or {}).get("allow_execute")), state="status", status="status",
            )
        if action in ("watch", "follow"):
            rb, mode, cands = lc.resolve_target_run(s, alias=alias)
            if rb is None:
                state = "ambiguous" if mode == "ambiguous" else "no_task"
                rq = dict(
                    schema="live_request.v2", id=req_id, action=action, alias=alias, requested_alias=alias,
                    owner_id=owner_id, instance_id=b.instance_id, window_session_id=window_session,
                    state=state, accepted=False, terminal_reason=mode, candidate_run_ids=[c["id"] for c in cands],
                    created_at=now(), updated_at=now(), expires_at=now(lc.LIVE_REQUEST_TTL_SECONDS),
                )
                _save_request(s, rq)
                b.set_focus(action=action, alias=alias, pilot_run_id=None, request_id=req_id)
                return _request_summary(rq, None, None, b)
            pr_info = _pairing_info_for(s, b, rb)
            state = "history" if rb["phase"] in _TERMINAL_PHASES or rb.get("delegate_trigger") else "observing"
            rq = dict(
                schema="live_request.v2", id=req_id, action=action, alias=(pr_info or {}).get("alias") or alias,
                requested_alias=alias, owner_id=owner_id, instance_id=b.instance_id,
                window_session_id=window_session, project_id=rb["project_id"], pilot_run_id=rb["id"],
                plan_id=rb["plan_id"], frozen_spec_digest=None, pairing_id=None, allow_execute=False,
                candidate_run_ids=[rb["id"]], state=state, accepted=True,
                created_at=now(), updated_at=now(), expires_at=now(lc.LIVE_REQUEST_TTL_SECONDS),
                terminal_reason="viewing_only" if state == "history" else None,
            )
            _save_request(s, rq)
            b.set_focus(action=action, alias=rq["alias"], pilot_run_id=rb["id"], request_id=req_id)
            lc.append_live_event(
                s, rb["id"], actor="local_client", action=action, status="done",
                note=f"收到本机查看请求 {action}（别名 {rq['alias'] or '单任务'} · 请求 {req_id[:8]}），零触发",
                request_id=req_id, node_key="antigravity_request",
            )
            return _request_summary(rq, rb, pr_info, b)

        # run-approved
        rb = None
        mode = ""
        cands: list[dict] = []
        if alias:
            rb, mode, cands = lc.resolve_target_run(s, alias=alias)
            if rb is not None and mode == "alias_history":
                latest_pr = lc.find_pairing_for_run(s, rb["id"])
                if latest_pr and latest_pr.get("alias") != alias and lc.sanitize_pairing(latest_pr, b)["state"] == "active":
                    rb, mode, cands = None, "alias_not_active", []
        else:
            rb, mode, cands = lc.resolve_target_run(s)

        if rb is None:
            # First use: a not-yet-aliased awaiting run can be proposed, but only Owner confirmation binds it.
            awaiting = [r for r in r5c.list_pilot_runs(s) if r.get("phase") == "awaiting_delegate" and not r.get("delegate_trigger")]
            if alias:
                chosen = []
                for r in awaiting:
                    pairs = [h["body"] for h in s.heads(lc.LIVE_PAIRING_KIND) if h["body"].get("pilot_run_id") == r["id"]]
                    if not pairs or any(p.get("alias") == alias for p in pairs):
                        chosen.append(r)
                if len(chosen) == 1:
                    rb, mode, cands = chosen[0], "unpaired_candidate", chosen
                elif len(chosen) > 1:
                    rb, mode, cands = None, "ambiguous", chosen
            elif len(awaiting) > 1:
                rb, mode, cands = None, "ambiguous", awaiting

        if rb is None:
            state = "ambiguous" if mode == "ambiguous" else "no_task"
            candidate_ids = [c["id"] for c in cands]
            rq = dict(
                schema="live_request.v2", id=req_id, action=action, alias=alias, requested_alias=alias,
                owner_id=owner_id, instance_id=b.instance_id, window_session_id=window_session,
                state=state, accepted=(state == "ambiguous"), terminal_reason=None if state == "ambiguous" else (mode or "no_task"),
                candidate_run_ids=candidate_ids, created_at=now(), updated_at=now(),
                expires_at=now(lc.LIVE_REQUEST_TTL_SECONDS), revision=0, needs_owner_confirmation=(state == "ambiguous"),
            )
            _save_request(s, rq)
            b.set_focus(action=action, alias=alias, pilot_run_id=None, request_id=req_id)
            return _request_summary(rq, None, None, b)

        if (rb.get("expires_at") or "") <= now():
            raise Problem(403, "PILOT_EXPIRED", "目标试验许可已过期，不能发起执行请求")
        pr_info = _pairing_info_for(s, b, rb)
        existing_trig = rb.get("delegate_trigger")
        if existing_trig or rb.get("phase") != "awaiting_delegate":
            state = "reused_receipt" if existing_trig else "terminal_history"
            receipt = (existing_trig or {}).get("receipt_id")
            rq = dict(
                schema="live_request.v2", id=req_id, action=action, alias=(pr_info or {}).get("alias") or alias,
                requested_alias=alias, owner_id=owner_id, instance_id=b.instance_id,
                window_session_id=window_session, project_id=rb["project_id"], pilot_run_id=rb["id"],
                plan_id=rb["plan_id"], frozen_spec_digest=None, pairing_id=None, allow_execute=False,
                candidate_run_ids=[rb["id"]], state=state, accepted=True, terminal_reason="already_triggered" if existing_trig else rb.get("phase"),
                trigger_receipt_id=receipt, deduplicated=bool(existing_trig), created_at=now(), updated_at=now(),
                expires_at=now(lc.LIVE_REQUEST_TTL_SECONDS), revision=0,
            )
            _save_request(s, rq)
            b.set_focus(action=action, alias=rq["alias"], pilot_run_id=rb["id"], request_id=req_id)
            lc.append_live_event(
                s, rb["id"], actor="local_client", action="run-approved", status="done",
                note="任务已触发或已到终态，复用已有回执（未重复执行）" if existing_trig else "任务已不在等待触发状态，仅查看当前历史（未执行）",
                request_id=req_id, receipt_id=receipt, node_key="antigravity_request",
            )
            return _request_summary(rq, rb, pr_info, b)

        plan_rec = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])
        plan = plan_rec["body"]
        active_pr = pr_info if pr_info and pr_info.get("state") == "active" and pr_info.get("allow_execute") else None
        if active_pr and alias and active_pr.get("alias") != alias:
            # Alias collision is refused rather than silently changing the run/alias binding.
            rq = dict(
                schema="live_request.v2", id=req_id, action=action, alias=alias, requested_alias=alias,
                owner_id=owner_id, instance_id=b.instance_id, window_session_id=window_session,
                state="no_task", accepted=False, terminal_reason="alias_mismatch", candidate_run_ids=[],
                created_at=now(), updated_at=now(), expires_at=now(lc.LIVE_REQUEST_TTL_SECONDS), revision=0,
            )
            _save_request(s, rq)
            b.set_focus(action=action, alias=alias, pilot_run_id=None, request_id=req_id)
            return _request_summary(rq, None, None, b)
        resolved_alias = alias or (active_pr or {}).get("alias") or ""
        state = "awaiting_window" if active_pr else "awaiting_owner_confirm"
        rq = dict(
            schema="live_request.v2", id=req_id, action=action, alias=resolved_alias, requested_alias=alias,
            owner_id=owner_id, instance_id=b.instance_id, window_session_id=window_session,
            project_id=rb["project_id"], pilot_run_id=rb["id"], plan_id=rb["plan_id"],
            frozen_spec_digest=plan["frozen_spec_digest"],
            pairing_id=active_pr["id"] if active_pr else None,
            allow_execute=bool(active_pr), candidate_run_ids=[rb["id"]],
            state=state, accepted=True, revision=0, created_at=now(), updated_at=now(),
            expires_at=now(lc.LIVE_REQUEST_TTL_SECONDS),
            handshake_nonce=secrets.token_urlsafe(24) if active_pr else None,
            needs_owner_confirmation=not bool(active_pr),
        )
        _save_request(s, rq)
        b.set_focus(action=action, alias=resolved_alias, pilot_run_id=rb["id"], request_id=req_id)
        note = (
            f"收到本机执行请求（别名 {resolved_alias or '待定'} · 请求 {req_id[:8]}），等待可信监看窗口确认就绪"
            if active_pr else
            f"收到本机执行请求（别名 {resolved_alias or '待定'} · 请求 {req_id[:8]}），等待研究者在可信窗口确认任务并授权本次请求"
        )
        lc.append_live_event(
            s, rb["id"], actor="local_client", action="run-approved", status="pending",
            note=note, request_id=req_id, node_key="antigravity_request",
        )
        return _request_summary(rq, rb, pr_info, b)


@router.get("/client/status/{request_id}")
def client_status(request_id: str, request: Request):
    b = _broker(request)
    b.verify_client_request(request)
    ledger = request.app.state.ledger
    owner_id = _owner_id_from_db(ledger)
    if not owner_id:
        raise Problem(404, "REQUEST_NOT_FOUND", "研究空间未初始化")
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        rec = _request_rec(s, request_id)
        require(rec is not None, "未找到该实时请求记录", 404)
        rq = _refresh_request_state(s, b, rec["body"])
        rb = s.latest(r5c.PILOT_RUN_KIND, rq["pilot_run_id"])["body"] if rq.get("pilot_run_id") and s.latest(r5c.PILOT_RUN_KIND, rq["pilot_run_id"]) else None
        rq = _reconcile_request(s, b, rq, rb)
        pr_info = _pairing_info_for(s, b, rb, rq)
        out = _request_summary(rq, rb, pr_info, b)
        out.update(ok=True, is_terminal=out["is_terminal"], terminal_reason=rq.get("terminal_reason"))
        return out


@router.post("/client/trigger/{request_id}")
def client_trigger(request_id: str, request: Request):
    """Idempotent server-side advancement. It can never substitute for the exact UI handshake."""
    b = _broker(request)
    b.verify_client_request(request)
    require(bool(_owner_id_from_db(request.app.state.ledger)), "研究空间未初始化", 404)
    return _try_start_trigger(request.app, request, request_id, entry="client_trigger")


def _try_start_trigger(app, request: Request, request_id: str, *, entry: str) -> dict:
    b: lc.LocalLiveBroker = app.state.live
    ledger = app.state.ledger
    owner_id = _owner_id_from_db(ledger)
    require(bool(owner_id), "研究空间未初始化", 404)
    with ledger.connection() as sql:
        s = Records(sql, actor_for(sql, owner_id))
        rec = _request_rec(s, request_id)
        require(rec is not None, "未找到该实时请求记录", 404)
        if rec["body"].get("action") != "run-approved":
            raise Problem(403, "LIVE_READ_ONLY_INTENT", "仅 run-approved 意图可触发执行（watch/follow/status 永远零执行）")
        pilot_lock_id = rec["body"].get("pilot_run_id") or request_id
    lock = b.trigger_lock(pilot_lock_id)
    with lock:
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, owner_id))
            rec = _request_rec(s, request_id)
            require(rec is not None, "未找到该实时请求记录", 404)
            rq = _refresh_request_state(s, b, rec["body"])
            state = rq.get("state")
            rb = s.latest(r5c.PILOT_RUN_KIND, rq["pilot_run_id"])["body"] if rq.get("pilot_run_id") and s.latest(r5c.PILOT_RUN_KIND, rq["pilot_run_id"]) else None
            rq = _reconcile_request(s, b, rq, rb)
            state = rq.get("state")
            pr_info = _pairing_info_for(s, b, rb, rq)
            if state in ("completed", "reused_receipt"):
                out = _request_summary(rq, rb, pr_info, b)
                out.update(status="already_triggered", deduplicated=True)
                return out
            if state == "triggered":
                out = _request_summary(rq, rb, pr_info, b)
                out.update(status="already_triggered", deduplicated=True)
                return out
            if state == "triggering":
                out = _request_summary(rq, rb, pr_info, b)
                out.update(status="trigger_in_progress", deduplicated=True)
                return out
            if state == "awaiting_window":
                pass
            elif state == "receipt_unknown":
                raise Problem(409, "LIVE_RECEIPT_UNKNOWN",
                              "本次请求的执行回执尚未确认；请核对原任务，不会自动重试或重新计算")
            elif state == "failed" and rq.get("trigger_receipt_id"):
                out = _request_summary(rq, rb, pr_info, b)
                out.update(status="already_triggered", deduplicated=True)
                return out
            elif state in ("expired", "cancelled", "invalidated", "superseded", "awaiting_owner_confirm", "ambiguous"):
                raise Problem(409, "LIVE_REQUEST_NOT_ARMED",
                              "尚无可执行的就绪确认；请在可信监看窗口完成当前请求的确认")
            elif state == "failed" or state == "terminal_history" or state == "rejected" or state == "ambiguous" or state == "no_task":
                raise Problem(409, "LIVE_REQUEST_NOT_EXECUTABLE", "本次请求未进入可执行状态，未触发")
            else:
                raise Problem(409, "LIVE_REQUEST_NOT_ARMED", "本次请求当前不能进入执行交接")

            # Revalidate every binding, not an alias or a saved timestamp.
            plan_rec = s.latest(r5c.PILOT_PLAN_KIND, rq["plan_id"])
            pr_rec = s.latest(lc.LIVE_PAIRING_KIND, rq.get("pairing_id") or "")
            if rb is None or plan_rec is None or pr_rec is None:
                raise Problem(409, "LIVE_BINDING_MISMATCH", "请求、冻结规格、运行或配对已不存在")
            if rb.get("project_id") != rq.get("project_id") or rb.get("plan_id") != rq.get("plan_id"):
                raise Problem(409, "LIVE_BINDING_MISMATCH", "请求与目标任务、项目或计划不一致")
            if plan_rec["body"].get("frozen_spec_digest") != rq.get("frozen_spec_digest"):
                raise Problem(409, "LIVE_BINDING_MISMATCH", "冻结规格已变化，请重新发起请求")
            pr = pr_rec["body"]
            if pr.get("revoked_at") or (pr.get("expires_at") or "") <= now() or not pr.get("allow_execute"):
                raise Problem(409, "LIVE_REQUEST_NOT_ARMED", "配对授权不再有效，未触发")
            if pr.get("pilot_run_id") != rq["pilot_run_id"] or not b.has_token(pr["id"]):
                raise Problem(409, "LIVE_REQUEST_NOT_ARMED", "配对绑定或内存令牌不再有效，未触发")
            if (rb.get("expires_at") or "") <= now():
                raise Problem(409, "PILOT_EXPIRED", "目标试验许可已过期，未触发")
            if rb.get("phase")=="awaiting_delegate" and not rb.get("delegate_trigger") and not b.handshake_for(request_id):
                raise Problem(409,"LIVE_UI_NOT_READY","请先完成当前窗口可见就绪确认")
            lcol.check_execution_gate(s, rb, plan_rec["body"], context="execute")
            r5_pilot.check_start(ledger, s, rb, plan_rec["body"])
            if rb.get("delegate_trigger") or rb.get("phase") != "awaiting_delegate":
                existing = rb.get("delegate_trigger") or {}
                owned = (existing.get("delegate_id") == pr.get("delegate_id")
                         and existing.get("idempotency_key") == f"live-exec-{rq['pilot_run_id']}")
                finished = _finish_request(
                    s, b, rq, "reused_receipt" if rb.get("delegate_trigger") else "terminal_history",
                    "already_triggered_by_another_request" if rb.get("delegate_trigger") else "not_awaiting_delegate",
                    ("目标试验已被触发，复用回执且未重复执行。" if owned else "目标试验已由其他请求或委托触发，复用现有回执；本次请求未重复执行。") if rb.get("delegate_trigger") else "目标试验不再是等待触发状态，未执行。",
                    event_status="done" if rb.get("delegate_trigger") else "failed",
                    deduplicated=bool(rb.get("delegate_trigger")),
                    trigger_receipt_id=existing.get("receipt_id") if existing else None,
                    receipt_status=("reused" if not owned else "reused") if existing else None,
                )
                out = _request_summary(finished, rb, pr_info, b)
                out.update(status="already_triggered" if rb.get("delegate_trigger") else "terminal_history",
                           deduplicated=bool(rb.get("delegate_trigger")))
                return out
            grant = b.handshake_for(request_id)
            if not grant:
                raise Problem(409, "LIVE_UI_NOT_READY", "实时监看窗口尚未完成当前请求的可见就绪确认，暂不触发执行")
            if (grant.get("nonce") != rq.get("handshake_nonce") or grant.get("window_session_id") != rq.get("window_session_id")
                    or int(grant.get("revision", 0)) != int(rq.get("revision", 0))):
                raise Problem(409, "LIVE_HANDSHAKE_MISMATCH", "就绪握手与本次请求、窗口或会话版本不一致")
            if not b.consume_handshake(request_id, grant["handshake_id"]):
                raise Problem(409, "LIVE_HANDSHAKE_EXPIRED", "就绪握手已过期或被本次执行消费，请窗口重新确认")
            rq2 = dict(
                rq, state="triggering", trigger_started_at=now(), updated_at=now(),
                handshake_consumed_at=now(), trigger_entry=entry,
            )
            _save_request(s, rq2)
            # Attribute this pairing's single trigger attempt to this exact request,
            # in the same ledger transaction as the triggering state.
            if pr.get("trigger_request_id") != request_id:
                s.append(lc.LIVE_PAIRING_KIND,
                         dict(pr, trigger_request_id=request_id, trigger_started_at=now()),
                         stream=pr["id"], previous=pr_rec["id"])
            lc.append_live_event(
                s, rq["pilot_run_id"], actor="local_client", action="run-approved", status="running",
                note="监看窗口已在目标任务上确认就绪，本次请求正在交接给本机受托客户端",
                request_id=request_id, node_key="antigravity_request",
            )
            token = b.get_token(pr["id"])
            pairing_id = pr["id"]
            port = request.url.port or 18790

        def _worker():
            def _on_step(action_name, status, note, tool, receipt_id):
                try:
                    with ledger.connection(write=True) as sql_w:
                        sw = Records(sql_w, actor_for(sql_w, owner_id))
                        lc.append_live_event(
                            sw, rq["pilot_run_id"], actor="mcp_delegate", action=action_name, status=status,
                            note=note, request_id=request_id, tool=tool, receipt_id=receipt_id, node_key="mcp_delegate",
                        )
                        if action_name == "r5_request_execute" and status == "done" and receipt_id:
                            rr_w = sw.latest(lc.LIVE_REQUEST_KIND, request_id)
                            if rr_w and rr_w["body"].get("state") in ("triggering", "triggered"):
                                prev_w = rr_w["body"]
                                updated_w, attribution = _record_receipt(sw, prev_w, receipt_id)
                                if attribution == "confirmed" and prev_w.get("state") == "triggering":
                                    lc.append_live_event(
                                        sw, rq["pilot_run_id"], actor="local_client", action="run-approved", status="done",
                                        note="本机受托客户端已取得唯一执行回执，触发已完成；后台独立跟踪研究状态",
                                        request_id=request_id, receipt_id=updated_w.get("trigger_receipt_id") or receipt_id,
                                        node_key="antigravity_request",
                                    )
                                elif attribution == "reused" and prev_w.get("state") == "triggering":
                                    lc.append_live_event(
                                        sw, rq["pilot_run_id"], actor="local_client", action="run-approved", status="done",
                                        note="目标试验已由其他请求或委托触发，复用现有回执；本次请求未重复执行。",
                                        request_id=request_id, receipt_id=receipt_id, node_key="antigravity_request",
                                    )
                except Exception:
                    logging.exception("Live event write failed for %s", rq["pilot_run_id"])

            def _stop_check():
                if not b.has_token(pairing_id):
                    return True
                with ledger.connection() as sql_c:
                    sc = Records(sql_c, actor_for(sql_c, owner_id))
                    pr_c = sc.latest(lc.LIVE_PAIRING_KIND, pairing_id)
                    if not pr_c or pr_c["body"].get("revoked_at") or (pr_c["body"].get("expires_at") or "") <= now():
                        return True
                return False

            outcome = {}
            try:
                outcome = asyncio.run(_run_mcp_delegate_chain(port, rq["pilot_run_id"], token, _on_step, _stop_check)) or {}
            except Exception as exc:
                logging.exception("Live MCP delegate chain failed for %s", rq["pilot_run_id"])
                outcome = {"triggered": False, "unknown": True, "reason": "worker_exception"}
            try:
                with ledger.connection(write=True) as sql_f:
                    sf = Records(sql_f, actor_for(sql_f, owner_id))
                    rr_f = sf.latest(lc.LIVE_REQUEST_KIND, request_id)
                    if not rr_f:
                        return
                    rb_rec = sf.latest(r5c.PILOT_RUN_KIND, rq["pilot_run_id"])
                    rb_f = rb_rec["body"] if rb_rec else None
                    # One reconciliation path for the callback, exceptions and every read view.
                    _reconcile_request(sf, b, rr_f["body"], rb_f)
                    rrf = sf.latest(lc.LIVE_REQUEST_KIND, request_id)
                    rqf = rrf["body"]
                    state_f = rqf.get("state")
                    rs_f = _receipt_status_of(rqf) if rqf.get("action") == "run-approved" else "none"
                    receipt_f = rqf.get("trigger_receipt_id") if rs_f == "confirmed" else None
                    if state_f in ("triggered", "triggering") and receipt_f:
                        tracking = outcome.get("tracking") if outcome.get("triggered") else None
                        if tracking == "terminal":
                            phase = outcome.get("last_phase") or (rb_f or {}).get("phase")
                            ok = phase in _SUCCESS_PHASES
                            target = "completed" if ok else "failed"
                            sf.append(
                                lc.LIVE_REQUEST_KIND,
                                dict(rqf, state=target, terminal_phase=phase, completed_at=now(), updated_at=now(), tracking_state="terminal"),
                                stream=request_id, previous=rrf["id"],
                            )
                            lc.append_live_event(
                                sf, rq["pilot_run_id"], actor="mcp_status_watch", action="terminal_tracking",
                                status="done" if ok else "failed",
                                note=f"后台受托状态跟踪确认研究终态（{phase}）", request_id=request_id,
                                receipt_id=receipt_f, node_key="mcp_status_watch",
                            )
                            if ok:
                                note_f = "本次研究已完成，三路核验一致，证据已归档；执行请求进入终态。"
                            elif phase == "quarantined":
                                note_f = "本次研究已结束，但三路核验未通过，结果已隔离；执行请求进入终态。"
                            else:
                                note_f = "本次研究已终止，未形成通过的结果；执行请求进入终态。"
                            lc.append_live_event(
                                sf, rq["pilot_run_id"], actor="local_client", action="run-approved",
                                status="done" if ok else "failed", note=note_f,
                                request_id=request_id, receipt_id=receipt_f, node_key="antigravity_request",
                            )
                        elif tracking in ("interrupted", "error", "timeout") or tracking is None:
                            # Receipt is confirmed, but no status channel is still running for this worker.
                            # (Including the case where the receipt was recovered only by reconciliation.)
                            if rrf["body"].get("state") == "triggered" and rrf["body"].get("tracking_state") != "interrupted":
                                sf.append(
                                    lc.LIVE_REQUEST_KIND,
                                    dict(rrf["body"], follow_state=(tracking or "worker_stopped"), tracking_state="interrupted", updated_at=now()),
                                    stream=request_id, previous=rrf["id"],
                                )
                                lc.append_live_event(
                                    sf, rq["pilot_run_id"], actor="mcp_status_watch", action="tracking_interrupted",
                                    status="revoked" if tracking == "interrupted" else "failed",
                                    note="后台状态通道已中断；触发回执仍有效，不会再次触发研究。请以原任务记录为准。",
                                    request_id=request_id, receipt_id=receipt_f, node_key="mcp_status_watch",
                                )
                    elif state_f in ("triggered", "triggering") and not receipt_f:
                        if outcome.get("triggered") and outcome.get("receipt_id"):
                            # The chain reported a receipt, but persisted evidence does not attribute it to
                            # this request. Never claim it as "started" here; re-check evidence once.
                            ev_now = _receipt_evidence(sf, rrf["body"], rb_f)
                            if ev_now.get("kind") in ("other_delegate", "other_request"):
                                sf.append(
                                    lc.LIVE_REQUEST_KIND,
                                    dict(rrf["body"], state="reused_receipt", trigger_receipt_id=outcome.get("receipt_id"),
                                         receipt_status="reused", deduplicated=True, updated_at=now(),
                                         terminal_reason=ev_now.get("reason") or "already_triggered"),
                                    stream=request_id, previous=rrf["id"],
                                )
                                lc.append_live_event(
                                    sf, rq["pilot_run_id"], actor="local_client", action="run-approved", status="done",
                                    note="目标试验已由其他请求或委托触发，复用现有回执；本次请求未重复执行。",
                                    request_id=request_id, receipt_id=outcome.get("receipt_id"), node_key="antigravity_request",
                                )
                        elif outcome.get("unknown") or outcome.get("reason") == "worker_exception":
                            if rrf["body"].get("state") == "triggering":
                                sf.append(
                                    lc.LIVE_REQUEST_KIND,
                                    dict(rrf["body"], state="receipt_unknown", receipt_status="unknown", updated_at=now()),
                                    stream=request_id, previous=rrf["id"],
                                )
                                lc.append_live_event(
                                    sf, rq["pilot_run_id"], actor="local_client", action="run-approved", status="pending",
                                    note="尚未确认执行回执；请核对原任务，不会自动重试或重新计算。",
                                    request_id=request_id, node_key="antigravity_request",
                                )
                        elif outcome.get("blocked_by_gate"):
                            if rrf["body"].get("state") == "triggering":
                                reason = str(outcome.get("reason") or "GATE_BLOCKED")[:60]
                                sf.append(
                                    lc.LIVE_REQUEST_KIND,
                                    dict(rrf["body"], state="awaiting_window", receipt_status="blocked_by_gate",
                                         blocked_reason=reason, updated_at=now()),
                                    stream=request_id, previous=rrf["id"],
                                )
                                lc.append_live_event(
                                    sf, rq["pilot_run_id"], actor="local_client", action="run-approved", status="pending",
                                    note=f"提交执行前被协作门禁阻断（{reason}），未生成回执；解除阻断后可继续。",
                                    request_id=request_id, node_key="antigravity_request",
                                )
                        else:
                            # Explicit pre-submit rejection / no-trigger outcome: known NOT submitted.
                            if rrf["body"].get("state") == "triggering":
                                reason = str(outcome.get("reason") or "delegate_rejected")[:60]
                                sf.append(
                                    lc.LIVE_REQUEST_KIND,
                                    dict(rrf["body"], state="failed", terminal_reason=reason, receipt_status="rejected",
                                         tracking_state="none", completed_at=now(), updated_at=now()),
                                    stream=request_id, previous=rrf["id"],
                                )
                                lc.append_live_event(
                                    sf, rq["pilot_run_id"], actor="local_client", action="run-approved", status="failed",
                                    note="本次请求在提交执行前未获放行，未触发研究；不会自动重试。",
                                    request_id=request_id, node_key="antigravity_request",
                                )
            except Exception:
                logging.exception("Live finalization failed for %s", rq["pilot_run_id"])

        t = threading.Thread(target=_worker, daemon=True, name=f"argo-live-{rq['pilot_run_id'][:8]}")
        b.register_worker(rq["pilot_run_id"], t)
        t.start()
        return dict(ok=True, status="trigger_started", state="triggering", pilot_run_id=rq["pilot_run_id"],
                    request_id=request_id, phase="awaiting_delegate", deduplicated=False)


# ---------------------------------------------------------------------------
# Bidirectional Researcher <-> Agent collaboration endpoints


def _load_run_and_plan(s, run_id: str):
    rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
    require(rec is not None, "未找到目标面板研究试验", 404)
    rb = rec["body"]
    pl_rec = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])
    require(pl_rec is not None, "未找到目标试验的冻结规格", 409)
    return rb, pl_rec["body"]


@router.get("/runs/{run_id}/collab")
def owner_collab_get(run_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rb, _ = _load_run_and_plan(s, run_id)
        return dict(ok=True, pilot_run_id=rb["id"], **lcol.build_owner_collab_view(s, rb["id"]))


@router.post("/runs/{run_id}/collab/command")
def owner_collab_command(run_id: str, body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    raw = body if isinstance(body, dict) else {}
    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rb, plan = _load_run_and_plan(s, run_id)
        msg, dedup = lcol.submit_owner_command(s, b, rb, plan, raw)
        intent = msg.get("intent")
        if not dedup and intent == "return_to_agent":
            r5_pilot.check_start(ledger, s, rb, plan)
        # Atomically mirror pause/resume onto real R5 control state (no swallowed Problem!).
        # If R5 refuses, the write transaction rolls back so NO false collab state is committed.
        if not dedup and intent == "pause_and_handoff" and rb.get("phase") in ("active", "awaiting_delegate") and not rb.get("paused"):
            r5_pilot.control_pilot(s, run_id, "pause", "研究员请求暂停并准备接手", ledger=ledger)
        elif not dedup and intent == "return_to_agent" and rb.get("paused") and rb.get("phase") in ("active", "awaiting_delegate"):
            # Only lift R5 paused flag when no pending precheck/question still blocks execution.
            if lcol.evaluate_execution_gate(s, rb, plan, context="resume") is None:
                r5_pilot.control_pilot(s, run_id, "resume", "研究员交回 Agent 从未完成处继续", ledger=ledger)
        elif not dedup and intent in ("request_revision",) and rb.get("phase") in ("active", "awaiting_delegate") and not rb.get("paused"):
            r5_pilot.control_pilot(s, run_id, "pause", "研究员申请修订并锁定旧版本", ledger=ledger)
        elif not dedup and intent == "reply_question" and (msg.get("decision") or {}).get("choice") == "revise" and rb.get("phase") in ("active", "awaiting_delegate") and not rb.get("paused"):
            r5_pilot.control_pilot(s, run_id, "pause", "研究员选择停止本版并申请修订", ledger=ledger)
        return dict(
            ok=True, deduplicated=dedup, msg=lcol.sanitize_msg_for_owner(msg),
            collab=lcol.build_owner_collab_view(s, run_id),
        )


@router.post("/runs/{run_id}/collab/questions/{question_id}/defer")
def owner_collab_defer(run_id: str, question_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rb, _ = _load_run_and_plan(s, run_id)
        q = lcol.defer_question(s, rb, question_id)
        return dict(ok=True, msg=lcol.sanitize_msg_for_owner(q))


@router.post("/runs/{run_id}/review")
def owner_record_review(run_id: str, body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    b = _broker(request)
    raw = body if isinstance(body, dict) else {}
    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rb, _ = _load_run_and_plan(s, run_id)
        rec = lcol.record_human_review(s, b, rb, raw)
        return dict(ok=True, review_record=rec)


@router.get("/client/collab/poll")
def client_collab_poll(
    request: Request, pilot_run_id: str, after_seq: int = 0,
    client_id: str = "local-worker", client_kind: str = "local_client",
):
    b = _broker(request)
    b.verify_client_request(request)
    ledger = request.app.state.ledger
    owner_id = _owner_id_from_db(ledger)
    require(bool(owner_id), "研究空间未初始化", 404)
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        rb, plan = _load_run_and_plan(s, pilot_run_id)
        lcol.touch_presence(s, rb["id"], client_id=client_id, client_kind=client_kind)
        msgs = [lcol.sanitize_msg_for_delegate(m) for m in lcol.list_msgs(s, rb["id"], after_seq=after_seq)]
        cstate = lcol.get_collab_state(s, rb["id"])
        all_msgs = lcol.list_msgs(s, rb["id"], after_seq=0)
        last_seq = max((int(m.get("seq") or 0) for m in all_msgs), default=after_seq)
        return dict(
            ok=True, pilot_run_id=rb["id"], frozen_spec_digest=plan.get("frozen_spec_digest"),
            phase=rb.get("phase"), paused=bool(rb.get("paused")),
            handoff_state=cstate.get("handoff_state"), precheck_status=cstate.get("precheck_status"),
            verification_status=cstate.get("verification_status") or "none",
            revision_locked=bool(lcol.is_revision_locked(s, rb["id"], cstate)),
            in_flight_nodes=lcol.in_flight_nodes(rb),
            last_seq=last_seq, messages=msgs,
        )


@router.post("/client/collab/heartbeat")
def client_collab_heartbeat(body: dict, request: Request):
    b = _broker(request)
    b.verify_client_request(request)
    raw = body if isinstance(body, dict) else {}
    run_id = str(raw.get("pilot_run_id") or "").strip()
    require(bool(run_id), "缺少 pilot_run_id", 422)
    ledger = request.app.state.ledger
    owner_id = _owner_id_from_db(ledger)
    require(bool(owner_id), "研究空间未初始化", 404)
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        rb, _ = _load_run_and_plan(s, run_id)
        pres = lcol.touch_presence(
            s, rb["id"],
            client_id=str(raw.get("client_id") or "local-worker"),
            client_kind=str(raw.get("client_kind") or "local_client"),
            active_msg_id=raw.get("active_msg_id"),
        )
        return dict(ok=True, presence=pres)


@router.post("/client/collab/claim")
def client_collab_claim(body: dict, request: Request):
    b = _broker(request)
    b.verify_client_request(request)
    raw = body if isinstance(body, dict) else {}
    run_id = str(raw.get("pilot_run_id") or "").strip()
    require(bool(run_id), "缺少 pilot_run_id", 422)
    ledger = request.app.state.ledger
    owner_id = _owner_id_from_db(ledger)
    require(bool(owner_id), "研究空间未初始化", 404)
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        rb, _ = _load_run_and_plan(s, run_id)
        claimed = lcol.claim_next_command(
            s, b, rb,
            client_id=str(raw.get("client_id") or "local-worker"),
            client_kind=str(raw.get("client_kind") or "local_client"),
            msg_id=raw.get("msg_id"),
            lease_seconds=int(raw.get("lease_seconds") or lcol.DEFAULT_LEASE_SECONDS),
        )
        return dict(ok=True, claimed=claimed is not None, msg=lcol.sanitize_msg_for_delegate(claimed) if claimed else None)


@router.post("/client/collab/{msg_id}/report")
def client_collab_report(msg_id: str, body: dict, request: Request):
    b = _broker(request)
    b.verify_client_request(request)
    raw = body if isinstance(body, dict) else {}
    run_id = str(raw.get("pilot_run_id") or "").strip()
    require(bool(run_id), "缺少 pilot_run_id", 422)
    ledger = request.app.state.ledger
    owner_id = _owner_id_from_db(ledger)
    require(bool(owner_id), "研究空间未初始化", 404)
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        rb, plan = _load_run_and_plan(s, run_id)
        msg, dedup = lcol.report_command_progress(
            s, b, rb, msg_id, raw,
            client_id=str(raw.get("client_id") or "local-worker"),
            client_kind=str(raw.get("client_kind") or "local_client"),
            plan=plan,
        )
        return dict(ok=True, deduplicated=dedup, msg=lcol.sanitize_msg_for_delegate(msg))


@router.post("/client/collab/ask")
def client_collab_ask(body: dict, request: Request):
    b = _broker(request)
    b.verify_client_request(request)
    raw = body if isinstance(body, dict) else {}
    run_id = str(raw.get("pilot_run_id") or "").strip()
    require(bool(run_id), "缺少 pilot_run_id", 422)
    ledger = request.app.state.ledger
    owner_id = _owner_id_from_db(ledger)
    require(bool(owner_id), "研究空间未初始化", 404)
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        rb, plan = _load_run_and_plan(s, run_id)
        msg, dedup = lcol.raise_agent_question(
            s, b, rb, plan, raw,
            client_id=str(raw.get("client_id") or "local-worker"),
            client_kind=str(raw.get("client_kind") or "local_client"),
        )
        return dict(ok=True, deduplicated=dedup, msg=lcol.sanitize_msg_for_delegate(msg))


@router.post("/client/collab/preflight-check")
def client_collab_preflight_check(body: dict, request: Request):
    """Read-only dual-layer verification returning ONLY sanitized counts, statuses, and digests.

    Strict 3-state semantics:
      - verified      : materialized 13-col projection exists AND BOTH source SHA-256 and projection SHA-256/view_hash match frozen digests.
      - metadata_only : plan has no real grant/snapshot materialization binding (NEVER satisfies verify_sample_keys).
      - unverifiable  : grant/read/integrity/digest verification failed (HTTP 403/409, ok=False; never swallowed into ok=True).
    """
    from fastapi.responses import JSONResponse
    from argoism.core import sha as sha256_bytes

    b = _broker(request)
    b.verify_client_request(request)
    raw = body if isinstance(body, dict) else {}
    run_id = str(raw.get("pilot_run_id") or "").strip()
    require(bool(run_id), "缺少 pilot_run_id", 422)
    ledger = request.app.state.ledger
    owner_id = _owner_id_from_db(ledger)
    require(bool(owner_id), "研究空间未初始化", 404)
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, owner_id))
        rb, plan = _load_run_and_plan(s, run_id)
        cstate = lcol.get_collab_state(s, rb["id"])
        if cstate.get("handoff_state") == "handed_off":
            raise Problem(409, "HANDOFF_ACTIVE", "研究员已接手当前任务，禁止执行推进检查")
        if lcol.is_revision_locked(s, rb["id"], cstate):
            raise Problem(409, "REVISION_PENDING", "旧版本已锁定待修订，禁止继续核验推进")
        ab = plan.get("asset") or {}
        ident = plan.get("identities") or {}
        mode = str(raw.get("mode") or "keys")
        cols = list(plan.get("allowed_columns") or [])
        if mode == "boundary":
            ok_b = cols == list(r5c.ALLOWED_13) and bool(plan.get("frozen_spec_digest"))
            return dict(
                ok=ok_b, mode="boundary",
                verification_status="verified" if ok_b else "unverifiable",
                columns=len(cols),
                evidence_digest=str(plan.get("frozen_spec_digest") or "")[:32],
                checked_at=now(),
            )

        has_grant_binding = bool(ab.get("session_id") and ab.get("grant_id") and ab.get("snapshot_id"))
        if not has_grant_binding:
            cstate["verification_status"] = "metadata_only"
            lcol._save_collab_state(s, rb["id"], cstate)
            return dict(
                ok=False,
                verification_status="metadata_only",
                verification_label=lcol.VERIFICATION_LABELS["metadata_only"],
                mode="metadata_only",
                source_verified=False,
                projection_verified=False,
                error_code="METADATA_ONLY_NOT_VERIFIED",
                message="当前计划仅有冻结摘要，缺少可物化的授权快照绑定，无法完成真实样本键核验。",
                checked_at=now(),
            )

        def _fail(http_code: int, code: str, msg: str):
            cstate["verification_status"] = "unverifiable"
            lcol._save_collab_state(s, rb["id"], cstate)
            return JSONResponse(
                status_code=http_code,
                content=dict(
                    ok=False,
                    verification_status="unverifiable",
                    verification_label=lcol.VERIFICATION_LABELS["unverifiable"],
                    mode="dual_layer_preflight",
                    source_verified=False,
                    projection_verified=False,
                    error_code=code,
                    message=msg,
                    checked_at=now(),
                ),
            )

        try:
            mat = r_assets.materialize_asset_grant(
                ledger, s, s.actor,
                {"session_id": ab["session_id"], "grant_id": ab["grant_id"], "snapshot_id": ab["snapshot_id"]},
                r5_admission_id=plan.get("admission_id"),
            )
        except Problem as err:
            return _fail(403 if err.status in (401, 403) else 409, err.code, str(err))
        except Exception as exc:
            return _fail(409, "MATERIALIZE_FAILED", f"无法物化授权快照：{type(exc).__name__}")

        frozen_src = ((ident.get("source") or {}).get("sha256") or ab.get("source_file_sha256") or ab.get("file_sha256") or "").strip().lower()
        frozen_proj = ((ident.get("projection") or {}).get("sha256") or ab.get("projection_sha256") or ab.get("view_hash") or "").strip().lower()
        frozen_view = (ab.get("view_hash") or frozen_proj or "").strip().lower()
        actual_src = str(mat.get("source_file_sha256") or "").strip().lower()
        actual_proj = str(mat.get("projection_sha256") or "").strip().lower()
        actual_view = str(mat.get("view_hash") or "").strip().lower()
        actual_bytes_sha = sha256_bytes(mat["payload_bytes"]).lower()

        if not frozen_src or not frozen_proj or not frozen_view:
            return _fail(409, "FROZEN_DIGEST_MISSING", "冻结计划缺少源文件或投影摘要，拒绝自证通过。")
        if list(mat.get("allowed_columns") or []) != list(r5c.ALLOWED_13):
            return _fail(409, "PROJECTION_SCOPE_DRIFT", "授权投影列集合或顺序漂移，已阻断。")
        if ab.get("manifest_hash") and mat.get("manifest_hash") != ab.get("manifest_hash"):
            return _fail(409, "MANIFEST_HASH_DRIFT", "快照清单摘要与冻结记录不一致，已阻断。")
        if ab.get("dictionary_hash") and mat.get("dictionary_hash") != ab.get("dictionary_hash"):
            return _fail(409, "DICTIONARY_HASH_DRIFT", "数据字典摘要与冻结记录不一致，已阻断。")
        if not actual_src or actual_src != frozen_src:
            return _fail(409, "SOURCE_SHA_MISMATCH", "源文件 SHA-256 与冻结源摘要不一致，无法核验。")
        if not actual_proj or actual_proj != frozen_proj or actual_view != frozen_view or actual_bytes_sha != frozen_proj:
            return _fail(409, "PROJECTION_SHA_MISMATCH", "13 列物化投影字节摘要与冻结投影/视图摘要不一致，无法核验。")

        pf = r5_preflight.inspect_csv_bytes(mat["payload_bytes"], expected_sha256=frozen_proj)
        if not pf.get("ok"):
            issues = "；".join((pf.get("issues") or [])[:3]) or "投影 CSV 样本键核验未通过"
            return _fail(409, "CSV_PREFLIGHT_FAILED", issues)

        ev_digest = str(pf.get("reference_key_sha256") or actual_proj)[:32]
        checked_at = now()
        ev_rec = lcol.record_precheck_evidence(
            s, b, rb, plan,
            {
                "source_verified": True,
                "projection_verified": True,
                "source_file_sha256": actual_src,
                "projection_sha256": actual_proj,
                "view_hash": actual_view,
                "manifest_hash": mat.get("manifest_hash") or "",
                "dictionary_hash": mat.get("dictionary_hash") or "",
                "reference_key_sha256": pf.get("reference_key_sha256") or "",
                "evidence_digest": ev_digest,
                "rows": pf.get("rows") or 0,
                "columns": pf.get("columns") or 0,
                "code_literal_type": pf.get("code_literal_type"),
                "code_has_leading_zeros": bool(pf.get("code_has_leading_zeros")),
                "missing_union": pf.get("missing_union"),
                "checked_at": checked_at,
            },
        )
        cstate["verification_status"] = "verified"
        lcol._save_collab_state(s, rb["id"], cstate)
        return dict(
            ok=True,
            verification_status="verified",
            verification_label=lcol.VERIFICATION_LABELS["verified"],
            mode="dual_layer_preflight",
            source_verified=True,
            projection_verified=True,
            source_file_sha256=actual_src[:16],
            projection_sha256=actual_proj[:16],
            rows=ev_rec["rows"],
            columns=ev_rec["columns"],
            code_literal_type=ev_rec["code_literal_type"],
            code_has_leading_zeros=ev_rec["code_has_leading_zeros"],
            missing_union=ev_rec["missing_union"],
            evidence_digest=ev_digest,
            checked_at=checked_at,
        )
