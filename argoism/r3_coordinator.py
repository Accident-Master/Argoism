"""R3-R1 orchestrator: R2 hold-gate, strict pause/expiry/drift enforcement, persistent attempts, real aux tool execution, and LOO."""
from concurrent.futures import ThreadPoolExecutor
import logging
import threading
import time
import uuid

from argoism.core import Problem, digest, now, sha
from argoism.mixed_records import Records
from argoism import (
    harness_local,
    r3_aux_tools,
    r3_contracts as rc,
    r3_diagnostics as r3_diag,
    r3_goals,
    r3_local_model,
    r3_managed_client,
    r3_reports,
    research_asset_twfe as asset_twfe,
    research_assets as r_assets,
    research_flow,
)
from argoism.study_service import actor_for, require


def _mark_summary_needs_reconcile(existing_summary, headline_reason):
    """Transition summary to needs_reconcile while STRICTLY preserving any already-verified main result."""
    if (
        isinstance(existing_summary, dict)
        and existing_summary.get("main_status") == "verified"
        and existing_summary.get("reportable") is True
        and not existing_summary.get("quarantined")
    ):
        warnings = list(existing_summary.get("warnings") or [])
        if headline_reason not in warnings:
            warnings.append(headline_reason)
        diff_keys = list(dict.fromkeys([*(existing_summary.get("difference_keys") or []), "inflight_attempt_unknown"]))
        return dict(
            existing_summary,
            aux_status="unknown",
            needs_reconcile=True,
            overall_complete=False,
            headline_reason=headline_reason,
            difference_keys=diff_keys,
            warnings=warnings,
        )
    return dict(
        reportable=False,
        quarantined=True,
        main_status="needs_reconcile",
        aux_status="unknown",
        needs_reconcile=True,
        overall_complete=False,
        headline_reason=headline_reason,
        difference_keys=["inflight_attempt_unknown"],
    )


def _apply_collected_receipt(tb, att, receipt_rec):
    """Apply a verified persisted receipt onto task state without re-executing anything."""
    rtype = receipt_rec["receipt_type"]
    payload = receipt_rec["payload"]
    if rtype == "aux_selection":
        tb["aux_decision"] = payload
        if isinstance(tb.get("summary"), dict):
            tb["summary"] = dict(tb["summary"], aux_decision=payload, aux_status="pending")
        tb["nodes"]["aux_route"].update(
            state="selected",
            decision_kind=payload.get("decision_kind"),
            start=payload.get("start") or now(),
            attempts=1,
            output={
                "phase": "selected",
                "selected_tool": payload.get("selected_tool"),
                "source": payload.get("source"),
                "receipt_hash": payload.get("receipt_hash"),
                "collected_from_receipt": True,
            },
            safe_error="",
        )
        return "succeeded"
    if rtype == "aux_execution":
        ok_exec = (payload.get("status") == "succeeded" and payload.get("verdict") == "ok")
        tb["aux_execution"] = payload
        tb["aux_verification_error"] = None
        if isinstance(tb.get("summary"), dict):
            tb["summary"] = dict(
                tb["summary"],
                aux_execution=payload,
                aux_verification_error=None,
                aux_status="succeeded" if ok_exec else "failed",
            )
        tb["nodes"]["aux_route"].update(
            state="done" if ok_exec else "failed",
            end=payload.get("end") or now(),
            output={
                "phase": "executed" if ok_exec else "exec_failed",
                "selected_tool": payload.get("tool"),
                "verdict": payload.get("verdict"),
                "elapsed_ms": payload.get("elapsed_ms"),
                "receipt_hash": payload.get("receipt_hash"),
                "evidence_id": payload.get("evidence_id"),
                "collected_from_receipt": True,
            },
            safe_error="" if ok_exec else (payload.get("safe_summary") or "辅助核对未通过"),
        )
        return "succeeded" if ok_exec else "failed"
    if rtype == "loo_batch":
        ok_loo = (payload.get("status") == "complete")
        safe_loo = rc.sanitize_loo_summary(payload)
        tb["loo_result"] = payload
        if isinstance(tb.get("summary"), dict):
            tb["summary"] = dict(tb["summary"], loo=payload)
        if "sensitivity_loo" in tb["nodes"]:
            tb["nodes"]["sensitivity_loo"].update(
                state="done" if ok_loo else "failed",
                decision_kind="engine",
                end=now(),
                attempts=1,
                output=safe_loo,
                safe_error="" if ok_loo else (payload.get("reason") or "覆盖不完整"),
            )
        return "succeeded" if ok_loo else "failed"
    return "failed"


def _save_task(s, task_id, body, previous_id):
    return s.append(rc.TASK_KIND, body, stream=task_id, previous=previous_id)


def _init_nodes(dag):
    nodes = {}
    for k, meta in dag.items():
        nodes[k] = dict(
            state="waiting",
            role=meta["role"],
            label=meta.get("label", k),
            deps=list(meta["deps"]),
            tools=list(meta.get("tools") or []),
            attempts=0,
            decision_kind=None,
            start=None,
            end=None,
            thread_id=None,
            output=None,
            safe_error="",
        )
    return nodes


def _check_frozen_locks(plan_body):
    """Verify frozen R3 code, R2 code, and (if required) local model lock have NOT drifted."""
    drifts = {}
    cur_r3 = rc.code_digest()
    if plan_body.get("r3_code_digest") and plan_body["r3_code_digest"] != cur_r3:
        drifts["r3_code_digest"] = {"expected": plan_body["r3_code_digest"], "actual": cur_r3}
    cur_r2 = research_flow.code()
    if plan_body.get("r2_code_digest") and plan_body["r2_code_digest"] != cur_r2:
        drifts["r2_code_digest"] = {"expected": plan_body["r2_code_digest"], "actual": cur_r2}
    if plan_body.get("aux_mode") == "qwen_local" and plan_body.get("local_model_lock") and not plan_body.get("allow_rule_fallback", True):
        try:
            cur_lock = harness_local.lock()
            if cur_lock.get("sha256") != plan_body["local_model_lock"].get("sha256"):
                drifts["local_model_lock"] = {"expected": plan_body["local_model_lock"].get("sha256"), "actual": cur_lock.get("sha256")}
        except Exception as err:
            drifts["local_model_lock"] = {"expected": plan_body["local_model_lock"].get("sha256"), "actual": f"unavailable:{str(err)[:60]}"}
    return drifts


def _stop_for_drift(ledger, who, task_id, drifts, reason_prefix="检测到已冻结程序或依赖锁变化，已停止推进"):
    """Stop task cleanly on lock drift: cancel held R2 run, forbid generating any new research report."""
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, who))
        rec = s.latest(rc.TASK_KIND, task_id)
        if not rec or rec["body"]["phase"] in rc.TERMINAL_PHASES:
            return
        t2 = dict(rec["body"])
        r2_id = t2.get("r2_run_id")
        if r2_id:
            try:
                research_flow.change(s, {"action": "cancel", "run": r2_id})
            except Problem:
                pass
        detail_msg = f"{reason_prefix}（{', '.join(sorted(drifts.keys()))}），请基于此计划创建新修订。"
        t2.update(
            phase="stopped_drift",
            paused=False,
            pause_requested=False,
            terminal_reason="frozen_lock_drift",
            drift_details=drifts,
            report_id=None,  # Strictly forbid generating a new research report after drift!
            updated_at=now(),
            summary=dict(
                reportable=False,
                quarantined=True,
                main_status="stopped_drift",
                aux_status="skipped",
                drift_detected=True,
                drift_details=drifts,
                headline_reason=detail_msg,
                difference_keys=sorted(drifts.keys()),
            ),
        )
        for nk, nv in t2["nodes"].items():
            if nv["state"] in ("waiting", "running", "waiting_external", "selected"):
                nv["state"] = "failed"
                nv["safe_error"] = "冻结锁已变化，已停止"
                nv["end"] = now()
        _save_task(s, task_id, t2, rec["id"])
        rc.append_event(s, task_id, "drift_stopped", "root", detail_msg, payload={"drifts": drifts})


def approve_plan(ledger, s, body, *, r5_admission_id=None, r5_pilot_run_id=None, allow_test_only_policy=False, engine_seconds_override=None):
    """Atomically verify preview digest, create a HELD R2 run (zero execution yet), and bind ONE R3 task."""
    require(s.actor.kind == "owner", "仅研究空间所有者可批准研究计划", 403)
    req = body.get("request")
    expected = body.get("expected")
    require(isinstance(req, dict) and isinstance(expected, str), "缺少批准参数或摘要")

    pv = r3_goals.build_plan_preview(
        ledger, s, req,
        r5_admission_id=r5_admission_id,
        allow_test_only_policy=allow_test_only_policy,
        engine_seconds_override=engine_seconds_override,
    )
    require(pv["status"] == "preview", pv.get("reason") or pv.get("question") or "当前目标尚未达到可批准状态")
    require(pv["expected"] == expected, "研究计划或授权依赖已变化，请重新生成计划预览")

    plan_body = pv["plan"]
    r2_plan = research_flow.request_plan(
        ledger, s, plan_body["r2_request"],
        r5_admission_id=r5_admission_id,
        allow_test_only_policy=allow_test_only_policy,
    )
    require(digest(r2_plan) == plan_body["r2_expected"], "底层 R2 执行预演摘要变化，请重新生成预览")
    if r5_pilot_run_id is not None:
        r2_plan = dict(r2_plan, r5_pilot_run_id=r5_pilot_run_id)

    # Approve R2 in HELD state so R2 scheduler CANNOT start engines before R3 preflight & lock recheck!
    r2_run_id = research_flow.approve(s, r2_plan, hold_for_r3=True)
    plan_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())
    stored_plan = dict(plan_body, id=plan_id, approved_at=now(), r2_run_id=r2_run_id, expected=expected,
                       r5_admission_id=r5_admission_id, r5_pilot_run_id=r5_pilot_run_id)
    s.append(rc.PLAN_KIND, stored_plan, stream=plan_id)

    nodes = _init_nodes(stored_plan["dag"])
    ts = now()
    nodes["goal_parse"].update(state="done", decision_kind="rule", start=ts, end=ts, attempts=1,
                               output={"intent": stored_plan["goal"]["intent"], "version": "goal.v1",
                                       "revision": stored_plan.get("revision", 1)})
    nodes["plan_approval"].update(state="done", decision_kind="human", start=ts, end=ts, attempts=1,
                                  output={"expected": expected, "r2_run_id": r2_run_id, "r2_initial_phase": "held"})
    task_body = dict(
        schema="r3_task.v1",
        id=task_id,
        plan_id=plan_id,
        r2_run_id=r2_run_id,
        owner_id=s.owner,
        phase="active",
        paused=False,
        pause_requested=False,
        terminal_reason=None,
        drift_details=None,
        created_at=ts,
        updated_at=ts,
        nodes=nodes,
        budget=dict(
            parallel_limit=stored_plan["limits"]["parallel"],
            engine_seconds=stored_plan["limits"]["engine_seconds"],
            loo_seconds=stored_plan["limits"]["loo_seconds"],
            model_calls_limit=stored_plan["limits"]["model_calls"],
            model_calls_used=0,
            retries_limit=stored_plan["limits"]["retries"],
            retries_used=0,
            remote_cost_usd=0.0,
            expires_at=stored_plan["limits"]["expires_at"],
        ),
        summary=None,
        report_id=None,
        aux_claim=None,
        aux_submission=None,
        aux_decision=None,
        aux_execution=None,
        loo_result=None,
    )
    s.append(rc.TASK_KIND, task_body, stream=task_id)
    rc.append_event(s, task_id, "approved", "plan_approval",
                    f"负责人一次批准（R{stored_plan.get('revision', 1)}，R2 已冻结待预检：{r2_run_id[:8]}）",
                    payload={"plan_id": plan_id, "r2_run_id": r2_run_id, "expected": expected, "r2_phase": "held"})
    return dict(task_id=task_id, plan_id=plan_id, r2_run_id=r2_run_id, phase="active", r2_phase="held")


def paused_at_boundary(s, task_id):
    rec = s.latest(rc.TASK_KIND, task_id)
    if not rec:
        return False
    task = rec["body"]
    if task["phase"] != "active":
        return True
    if not task.get("paused"):
        return False
    child = task.get("r2_run_id")
    if child:
        _, state = research_flow.load(s, child)
        if state["phase"] == "active" and any(
            n["state"] in ("waiting", "running") or n.get("before") == "running"
            for n in state["nodes"].values()
        ):
            return False
    elif any(n["state"] == "running" for n in task["nodes"].values()):
        return False
    if task.get("pause_requested"):
        _save_task(s, task_id, dict(task, pause_requested=False, updated_at=now()), rec["id"])
    return True


def control_task(s, task_id, action, note="", *, ledger=None):
    """Pause, resume, cancel, revoke, or reconcile an R3 task (strictly governing held & active R2 runs)."""
    require(s.actor.kind == "owner", "仅研究空间所有者可执行控制操作", 403)
    rec = s.latest(rc.TASK_KIND, task_id)
    require(rec is not None, "未找到 R3 任务", 404)
    tb = dict(rec["body"])
    plan_body = s.latest(rc.PLAN_KIND, tb["plan_id"])["body"]
    r2_id = tb.get("r2_run_id")

    if action == "pause":
        require(tb["phase"] == "active", "仅进行中任务可请求暂停")
        # Check if any engine branch is already actively running (safe-point semantics)
        running_engines = [k for k in ("estimate_stata", "estimate_python", "sensitivity_loo")
                           if k in tb["nodes"] and tb["nodes"][k]["state"] == "running"]
        if r2_id:
            _, r2_st = research_flow.load(s, r2_id)
            if r2_st["phase"] == "active":
                for rn_k, rn_v in r2_st["nodes"].items():
                    if rn_v["state"] == "running":
                        running_engines.append(rn_k)
                    elif rn_v["state"] == "waiting" and rn_k != "lean":
                        research_flow.change(s, {"action": "pause", "run": r2_id, "node": rn_k}, ledger=ledger)
        tb["paused"] = True
        tb["pause_requested"] = bool(running_engines)
        tb["updated_at"] = now()
        _save_task(s, task_id, tb, rec["id"])
        msg = "已请求暂停，等待当前不可中断步骤到达安全点" if running_engines else "已暂停（不重置预算与授权期限，R2 未放行或已暂停）"
        rc.append_event(s, task_id, "pause", "root", msg)
        return tb

    if action == "resume":
        require(tb["phase"] == "active", "仅进行中任务可继续")
        require(tb["budget"]["expires_at"] > now(), "授权已过期，无法通过恢复续权", 403)
        drifts = _check_frozen_locks(plan_body)
        require(not drifts, f"冻结程序或依赖锁已变化（{', '.join(sorted(drifts))}），请修订计划后重新运行", 409)
        if r2_id:
            _, r2_st = research_flow.load(s, r2_id)
            if r2_st["phase"] == "active":
                for rn_k, rn_v in r2_st["nodes"].items():
                    if rn_v["state"] == "paused":
                        research_flow.change(s, {"action": "resume", "run": r2_id, "node": rn_k}, ledger=ledger)
        tb["paused"] = False
        tb["pause_requested"] = False
        tb["updated_at"] = now()
        _save_task(s, task_id, tb, rec["id"])
        rc.append_event(s, task_id, "resume", "root", "已恢复自动推进")
        return tb

    if action in ("cancel", "revoke"):
        if tb["phase"] in rc.TERMINAL_PHASES and tb["phase"] != "needs_reconcile":
            return tb
        target_phase = "cancelled" if action == "cancel" else "revoked"
        if r2_id:
            try:
                research_flow.change(s, {"action": action, "run": r2_id})
            except Problem:
                pass
        prev_sum = tb.get("summary")
        had_verified_main = (
            isinstance(prev_sum, dict)
            and prev_sum.get("main_status") == "verified"
            and not prev_sum.get("quarantined")
        )
        tb["phase"] = target_phase
        tb["paused"] = False
        tb["pause_requested"] = False
        tb["terminal_reason"] = f"owner_{action}"
        tb["updated_at"] = now()
        base_msg = "负责人已取消研究" if action == "cancel" else "负责人已撤销授权"
        if had_verified_main:
            tb["summary"] = dict(
                prev_sum,
                reportable=False,
                quarantined=True,
                main_status="verified",
                aux_status=target_phase,
                needs_reconcile=False,
                overall_complete=False,
                headline_reason=f"{base_msg}（已核验主结果已保留供核对）",
            )
        else:
            tb["summary"] = dict(
                reportable=False, quarantined=True, main_status=target_phase, aux_status="skipped",
                needs_reconcile=False, overall_complete=False,
                headline_reason=base_msg,
                difference_keys=[],
            )
        for nk, nv in tb["nodes"].items():
            if nv["state"] in ("waiting", "running", "waiting_external", "selected"):
                nv["state"] = target_phase
                nv["end"] = now()
        _save_task(s, task_id, tb, rec["id"])
        rc.append_event(s, task_id, action, "root", note or tb["summary"]["headline_reason"])
        return tb

    if action == "reconcile":
        if tb["phase"] != "needs_reconcile":
            tb["_reconcile"] = dict(status="noop", reconciled=False, collected_count=0, unresolved_attempts=[])
            return tb
        drifts = _check_frozen_locks(plan_body)
        require(not drifts, "冻结锁已变化，无法恢复旧任务，请修订计划", 409)
        require(tb["budget"]["expires_at"] > now(), "授权已过期，无法恢复", 403)
        atts = rc.list_attempts(s.sql, s.owner, task_id)
        pending = [a for a in atts if a["state"] in ("unknown", "reserved")]
        collected = []
        unresolved = []
        for att in pending:
            ver_rec = rc.find_verified_receipt(s.sql, s.owner, att, plan_body=plan_body, task_body=tb)
            if ver_rec is not None:
                collected.append((att, ver_rec))
            else:
                unresolved.append(dict(id=att["id"], node=att["node"], tool=att["tool"], state=att["state"]))
        if unresolved:
            msg = f"未找到 {len(unresolved)} 个未知尝试的已核验回执，保持待对账状态（禁止盲目重发；如需放弃请取消或基于此计划创建新修订）"
            rc.append_event(s, task_id, "reconcile_unresolved", "root", msg, payload={"unresolved": unresolved})
            tb["_reconcile"] = dict(
                status="unresolved",
                reconciled=False,
                collected_count=0,
                unresolved_attempts=unresolved,
                message=msg,
            )
            return tb
        for att, ver_rec in collected:
            final_state = _apply_collected_receipt(tb, att, ver_rec)
            rc.finish_attempt(
                s, att["id"], state=final_state,
                output_digest=ver_rec["output_digest"],
                receipt_hash=ver_rec["receipt_hash"],
                elapsed_ms=0.0,
                error="" if final_state == "succeeded" else "已核验回执报告未通过",
            )
        if isinstance(tb.get("summary"), dict):
            tb["summary"] = dict(tb["summary"], needs_reconcile=False)
        tb["phase"] = "active"
        tb["paused"] = False
        tb["pause_requested"] = False
        tb["terminal_reason"] = None
        tb["updated_at"] = now()
        _save_task(s, task_id, tb, rec["id"])
        msg = f"对账完成：仅收集 {len(collected)} 个已核验回执，未重发任何调用或重置预算"
        rc.append_event(s, task_id, "reconcile_collected", "root", msg, payload={"collected": len(collected)})
        tb["_reconcile"] = dict(
            status="collected",
            reconciled=True,
            collected_count=len(collected),
            unresolved_attempts=[],
            message=msg,
        )
        return tb
    raise Problem(422, "INVALID_ACTION", f"不支持的控制操作：{action}")


def claim_aux_task(s, task_id, node, delegate_id, key):
    """Idempotent claim of an approved auxiliary node by a bound R3 Delegate."""
    rec = s.latest(rc.TASK_KIND, task_id)
    require(rec is not None, "未找到 R3 任务", 404)
    tb = dict(rec["body"])
    require(tb["phase"] == "active" and not tb.get("paused"), "任务已结束或处于暂停中，不接受领取", 409)
    require(tb["budget"]["expires_at"] > now(), "任务授权已过期", 403)
    n = tb["nodes"].get(node)
    require(n is not None and node == "aux_route", "仅允许领取已批准的辅助核对节点", 403)
    require(n["state"] in ("waiting_external", "running_external"), "当前辅助节点未处于待领取状态", 409)
    claim = tb.get("aux_claim")
    if claim is not None:
        if claim["delegate_id"] == delegate_id and claim["idempotency_key"] == key:
            return dict(status="claimed_replay", task_id=task_id, node=node, brief=claim["brief"], menu=claim["menu"])
        raise Problem(409, "DELEGATE_ALREADY_CLAIMED", "该辅助任务已被领取")
    plan_body = s.latest(rc.PLAN_KIND, tb["plan_id"])["body"]
    brief = _build_observation_brief(plan_body, tb)
    menu = rc.aux_menu_for(plan_body["method_kind"])
    tb["aux_claim"] = dict(delegate_id=delegate_id, idempotency_key=key, at=now(), brief=brief, menu=menu)
    n["state"] = "running_external"
    n["attempts"] = n.get("attempts", 0) + 1
    tb["updated_at"] = now()
    _save_task(s, task_id, tb, rec["id"])
    rc.append_event(s, task_id, "aux_claimed", node, f"外部受托客户端领取辅助选择（{delegate_id[:8]}）")
    return dict(status="claimed", task_id=task_id, node=node, brief=brief, menu=menu)


def submit_aux_choice(s, task_id, node, delegate_id, tool, reason, key):
    """Idempotent submission of an external choice ONLY; host still executes the chosen tool in Stage 3b!"""
    rec = s.latest(rc.TASK_KIND, task_id)
    require(rec is not None, "未找到 R3 任务", 404)
    tb = dict(rec["body"])
    plan_body = s.latest(rc.PLAN_KIND, tb["plan_id"])["body"]
    allowed_menu = rc.aux_menu_for(plan_body["method_kind"])
    sub = tb.get("aux_submission")
    if sub is not None:
        if sub["delegate_id"] == delegate_id and sub["idempotency_key"] == key:
            if sub["tool"] == tool and sub["reason"] == reason:
                return dict(status="accepted_replay", task_id=task_id, node=node, tool=tool, receipt_hash=sub["receipt_hash"])
            raise Problem(409, "IDEMPOTENCY_CONFLICT", "同一幂等键提交了不同工具或内容")
        raise Problem(409, "ALREADY_SUBMITTED", "该辅助节点已完成选择，拒绝迟到或重复提交")
    require(tb["phase"] == "active" and not tb.get("paused"), "任务已结束或暂停中，拒绝接收回执", 409)
    require(tb["budget"]["expires_at"] > now(), "任务授权已过期，拒绝接收回执", 403)
    n = tb["nodes"].get(node)
    require(n is not None and node == "aux_route", "仅允许提交至已批准辅助节点", 403)
    require(n["state"] == "running_external", "辅助节点未处于待提交状态", 409)
    claim = tb.get("aux_claim")
    require(claim is not None and claim["delegate_id"] == delegate_id, "仅领取该节点的委托主体可提交", 403)
    require(tool in allowed_menu, f"提交了未获准的辅助工具：{tool}", 422)

    brief = _build_observation_brief(plan_body, tb)
    r_hash = digest({"task_id": task_id, "node": node, "delegate_id": delegate_id, "tool": tool, "reason": reason, "brief": brief})
    dec = dict(
        decision_kind="external_mcp",
        source="external_delegate",
        delegate_id=delegate_id,
        selected_tool=tool,
        reason=str(reason or "")[:160],
        available=allowed_menu,
        input_brief=brief,
        receipt_hash=r_hash,
        fallback_reason=None,
    )
    tb["aux_submission"] = dict(delegate_id=delegate_id, idempotency_key=key, tool=tool, reason=reason, receipt_hash=r_hash, at=now())
    tb["aux_decision"] = dec
    if isinstance(tb.get("summary"), dict):
        tb["summary"] = dict(tb["summary"], aux_decision=dec)
    # Mark strictly as 'selected' — host MUST still execute the chosen read-only tool in Stage 3b!
    n.update(state="selected", decision_kind="external_mcp", output={"selected_tool": tool, "source": "external_delegate", "receipt_hash": r_hash})
    tb["updated_at"] = now()
    _save_task(s, task_id, tb, rec["id"])
    rc.append_event(s, task_id, "aux_tool_selected", node, f"外部受托客户端已选择工具（待宿主实际执行）：{tool}",
                    payload={"source": "external_delegate", "tool": tool, "receipt_hash": r_hash})
    return dict(status="selected_pending_host_exec", task_id=task_id, node=node, tool=tool, receipt_hash=r_hash)


def _build_observation_brief(plan_body, task_body):
    smp = ((task_body.get("summary") or {}).get("sample") or {})
    brief = dict(
        method_kind=plan_body.get("method_kind"),
        final_n=smp.get("N", smp.get("valid_obs")),
    )
    if plan_body.get("method_kind") == "twfe":
        brief.update(
            complete=smp.get("complete"),
            missing_dropped=smp.get("missing_dropped"),
            singleton_dropped=smp.get("singleton_dropped"),
            final_g=smp.get("G"),
        )
    else:
        n_val = smp.get("valid_obs") or 0
        pairs_val = smp.get("pairs") or 0
        possible = n_val * (n_val - 1) // 2 if n_val >= 2 else 0
        brief.update(
            valid_obs=n_val,
            pairs=pairs_val,
            tied_x_pairs_excluded=max(0, possible - pairs_val),
        )
    return brief


def _run_parallel_preflight_checks(ledger, who, plan_body):
    """Execute TWO genuinely independent read-only checks concurrently on separate threads."""
    def _data_check():
        t0 = now()
        tid = threading.get_ident()
        try:
            with ledger.connection() as sql:
                s = Records(sql, actor_for(sql, who))
                mat = r_assets.materialize_asset_grant(
                    ledger, s, s.actor, plan_body["r2_request"]["asset"],
                    r5_admission_id=plan_body.get("r5_admission_id"),
                )
                card = plan_body["summary_card"]
                if mat["view_hash"] != card["view_hash"]:
                    return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error="授权快照摘要漂移")
                return dict(
                    state="done", start=t0, end=now(), thread_id=tid,
                    output={"snapshot_id": mat["snapshot_id"], "view_hash": mat["view_hash"], "rows": mat["count"]},
                    safe_error="",
                )
        except Exception as err:
            return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error=str(err)[:160])

    def _method_check():
        t0 = now()
        tid = threading.get_ident()
        try:
            with ledger.connection() as sql:
                s = Records(sql, actor_for(sql, who))
                sk_id = plan_body["r2_request"].get("skill")
                m_id = plan_body["r2_request"].get("method")
                if sk_id:
                    sk = s.get(sk_id, r_assets.SKILL)
                    head_sk = s.latest(r_assets.SKILL, sk["stream"])["body"]
                    if not head_sk.get("enabled", True):
                        return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error="关联 Skill 已停用")
                if m_id:
                    m = s.get(m_id, r_assets.METHOD)
                    head_m = s.latest(r_assets.METHOD, m["stream"])["body"]
                    if head_m.get("status") == "disabled" or not head_m.get("enabled", True):
                        return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error="关联方法已停用")
                drifts = _check_frozen_locks(plan_body)
                if drifts:
                    return dict(state="failed", start=t0, end=now(), thread_id=tid,
                                safe_error=f"冻结锁变化：{', '.join(sorted(drifts))}", drifts=drifts)
                return dict(
                    state="done", start=t0, end=now(), thread_id=tid,
                    output={"method_kind": plan_body["method_kind"], "r3_code_ok": True, "r2_code_ok": True},
                    safe_error="",
                )
        except Exception as err:
            return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error=str(err)[:160])

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_data = pool.submit(_data_check)
        f_meth = pool.submit(_method_check)
        return f_data.result(), f_meth.result()


def _load_r2_detail_internal(ledger, who, r2_run_id):
    with ledger.connection() as sql:
        s = Records(sql, actor_for(sql, who))
        p, b = research_flow.load(s, r2_run_id)
        attempts = [s.get(a, r_assets.ATTEMPT) for a in b.get("attempts") or []]
        results = {a["body"]["node"]: a["body"]["result"] for a in attempts}
        return dict(plan=p, state=b, results=results, attempts=attempts)


def _extract_r2_summary(plan_body, r2_detail):
    r2_state = r2_detail["state"]
    r2_summ = r2_state.get("summary") or {}
    mk = plan_body["method_kind"]
    if mk == "twfe":
        tw = r2_summ.get("asset_twfe") or {}
        st_m = (tw.get("metadata") or {}).get("stata") or {}
        est = (plan_body.get("summary_card") or {}).get("sample_estimate") or {}
        reportable = bool(r2_state["phase"] == "complete" and tw.get("match") is True and tw.get("reportable") is True and not tw.get("quarantined"))
        return dict(
            method_kind="twfe",
            reportable=reportable,
            quarantined=bool(tw.get("quarantined") or not reportable),
            main_status="verified" if reportable else "quarantined",
            aux_status="pending" if reportable else "skipped",
            headline_reason=tw.get("headline_reason") or r2_summ.get("execution"),
            difference_keys=sorted((tw.get("differences") or {}).keys()) if isinstance(tw.get("differences"), dict) else [],
            primary_engine=tw.get("primary_engine") or "Stata",
            core=tw.get("core") if reportable else None,
            direction=tw.get("direction") if reportable else None,
            significance=tw.get("significance") if reportable else None,
            significance_disagreement=bool(tw.get("significance_disagreement")) if reportable else False,
            significance_note=tw.get("significance_note") if reportable else None,
            max_abs_diff=tw.get("max_abs_diff") if reportable else None,
            skill_status=(tw.get("statuses") or {}).get("skill_status"),
            items=tw.get("items") if reportable else [],
            sample=dict(
                raw_rows=est.get("raw_rows"),
                complete=st_m.get("complete", est.get("complete")),
                missing_dropped=est.get("missing_dropped"),
                singleton_dropped=sum(st_m.get("rounds") or []) if st_m.get("rounds") is not None else est.get("singleton_dropped"),
                rounds=st_m.get("rounds", est.get("rounds")),
                N=st_m.get("N"),
                G=st_m.get("G"),
                df=st_m.get("df"),
                rank=st_m.get("rank"),
                years=st_m.get("years"),
                base=st_m.get("base"),
            ),
            warnings=[],
        )
    # Sen controlled descriptive
    dc = r2_summ.get("declarative_checks") or {}
    py_pl = ((r2_detail.get("results") or {}).get("Python") or {}).get("payload") or {}
    blocked = bool(
        r2_summ.get("slope_blocked")
        or dc.get("slope_blocked")
        or dc.get("consistency_mismatch")
        or dc.get("receipt_incomplete")
        or dc.get("pass_status") in ("检查未通过", "已阻断")
    )
    rules_passed = (dc.get("pass_status") == "检查通过")
    bound_no_rule = (dc.get("binding_status") == "已绑定" and dc.get("covered") is False and py_pl.get("slope") is not None)
    passed = bool(r2_state["phase"] == "complete" and not blocked and (rules_passed or bound_no_rule))
    slope = py_pl.get("slope") if passed else None
    valid_obs = py_pl.get("valid_obs") or (dc.get("input_verification") or {}).get("valid_obs")
    pairs = py_pl.get("pairs")
    warnings = []
    if passed and not rules_passed:
        warnings.append("无适用 Skill 声明式规则；已完成受控参数绑定与 Python Sen 计算（未宣称规则核验通过）")
    return dict(
        method_kind="sen",
        reportable=passed,
        quarantined=not passed,
        main_status="verified" if passed else "quarantined",
        aux_status="pending" if passed else "skipped",
        headline_reason=dc.get("pass_status") if passed else (r2_summ.get("contract") or dc.get("reason") or "受控检查未通过"),
        difference_keys=[],
        primary_engine="Python",
        sen_slope=slope,
        skill_status="verified" if rules_passed else "not_applicable",
        sample=dict(valid_obs=valid_obs, pairs=pairs),
        warnings=warnings,
    )


def _archive_report(s, task_id, plan_body, task_body, r2_detail=None):
    events = rc.list_events(s.sql, s.owner, task_id, 0)
    redacted_tb = rc.redact_task_for_default_api(task_body)
    rep = r3_reports.build_report(plan_body, redacted_tb, events, r2_detail=r2_detail)
    rep_id = str(uuid.uuid4())
    rep_body = dict(rep, id=rep_id, task_id=task_id, plan_id=task_body["plan_id"], schema="report.v1")
    s.append(rc.REPORT_KIND, rep_body, stream=rep_id)
    return rep_id, rep_body


def _recover_inflight_attempts(ledger, who, task_id):
    """On restart, any attempt still in 'reserved' state MUST become 'unknown' (never blindly rerun!)."""
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, who))
        atts = rc.list_attempts(sql, who, task_id)
        stuck = [a for a in atts if a["state"] == "reserved"]
        if not stuck:
            return False
        for a in stuck:
            rc.finish_attempt(s, a["id"], state="unknown", error="进程中断时状态未知，禁止盲目重发，待人工对账")
        rec = s.latest(rc.TASK_KIND, task_id)
        if rec and rec["body"]["phase"] == "active":
            t2 = dict(rec["body"])
            msg = f"检测到 {len(stuck)} 个中断时状态未知的调用，已停止并等待对账（未盲目重发）"
            t2.update(
                phase="needs_reconcile",
                terminal_reason="inflight_attempt_unknown",
                updated_at=now(),
                summary=_mark_summary_needs_reconcile(rec["body"].get("summary"), msg),
            )
            _save_task(s, task_id, t2, rec["id"])
            rc.append_event(s, task_id, "needs_reconcile", "root", msg)
        return True


def step_task(ledger, who, task_id, stop):
    """Advance an active R3 task safely; enforces expiry > drift > pause > preflight > release > aux exec > LOO > archive."""
    from .intent63 import locked
    with ledger.connection() as sql:
        s = Records(sql, actor_for(sql, who))
        if locked(s):return
        rec = s.latest(rc.TASK_KIND, task_id)
        if not rec:
            return
        tb = dict(rec["body"])
        if tb["phase"] != "active":
            return
        plan_body = s.latest(rc.PLAN_KIND, tb["plan_id"])["body"]

    # 1) EXPIRATION ALWAYS TAKES PRECEDENCE (even while paused!)
    if tb["budget"]["expires_at"] <= now():
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(rc.TASK_KIND, task_id)
            if rec and rec["body"]["phase"] == "active":
                t2 = dict(rec["body"])
                if t2.get("r2_run_id"):
                    try:
                        research_flow.change(s, {"action": "cancel", "run": t2["r2_run_id"]})
                    except Problem:
                        pass
                t2.update(
                    phase="expired", paused=False, pause_requested=False, terminal_reason="grant_expired",
                    updated_at=now(),
                    summary=dict(reportable=False, quarantined=True, main_status="expired", aux_status="skipped",
                                 headline_reason="授权已过期，任务已停止", difference_keys=[]),
                )
                rep_id, _ = _archive_report(s, task_id, plan_body, t2)
                t2["report_id"] = rep_id
                _save_task(s, task_id, t2, rec["id"])
                rc.append_event(s, task_id, "expired", "root", "授权已过期，任务已停止")
        return

    # 2) FROZEN LOCK DRIFT CHECK (stops task & forbids new research report!)
    drifts = _check_frozen_locks(plan_body)
    if drifts:
        _stop_for_drift(ledger, who, task_id, drifts)
        return

    # 3) PAUSE GATE (refresh pause_requested when R2 reaches safe point, never advance next step!)
    if tb.get("paused"):
        if tb.get("pause_requested") and tb.get("r2_run_id"):
            r2_det = _load_r2_detail_internal(ledger, who, tb["r2_run_id"])
            still_running = any(n["state"] == "running" for n in (r2_det["state"].get("nodes") or {}).values())
            if not still_running:
                with ledger.connection(write=True) as sql:
                    s = Records(sql, actor_for(sql, who))
                    rec = s.latest(rc.TASK_KIND, task_id)
                    if rec and rec["body"]["phase"] == "active" and rec["body"].get("paused"):
                        t2 = dict(rec["body"], pause_requested=False, updated_at=now())
                        _save_task(s, task_id, t2, rec["id"])
                        rc.append_event(s, task_id, "paused_safe_point", "root", "已到达安全点并暂停")
        return

    try:
        # Stage 1a: Parallel read-only preflight checks (R2 is strictly HELD with 0 engine attempts!)
        if tb["nodes"]["data_check"]["state"] == "waiting" and tb["nodes"]["method_check"]["state"] == "waiting":
            d_res, m_res = _run_parallel_preflight_checks(ledger, who, plan_body)
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.TASK_KIND, task_id)
                if not rec or rec["body"]["phase"] != "active":
                    return
                if rec["body"].get("paused"):
                    return  # Paused during preflight -> NEVER release R2!
                t2 = dict(rec["body"])
                t2["nodes"]["data_check"].update(d_res, decision_kind="agent_check", attempts=1)
                t2["nodes"]["method_check"].update(m_res, decision_kind="agent_check", attempts=1)
                if d_res["state"] != "done" or m_res["state"] != "done":
                    if m_res.get("drifts"):
                        # Handle lock drift explicitly without creating any research report
                        pass
                    else:
                        if t2.get("r2_run_id"):
                            try:
                                research_flow.change(s, {"action": "cancel", "run": t2["r2_run_id"]})
                            except Problem:
                                pass
                        err_msg = d_res.get("safe_error") or m_res.get("safe_error") or "并行只读核对未通过"
                        t2.update(
                            phase="failed", terminal_reason="preflight_failed", updated_at=now(),
                            summary=dict(reportable=False, quarantined=True, main_status="failed", aux_status="skipped",
                                         headline_reason=err_msg, difference_keys=["preflight_failed"]),
                        )
                        _save_task(s, task_id, t2, rec["id"])
                        rc.append_event(s, task_id, "preflight_failed", "data_check", err_msg)
                        return
                else:
                    t2["updated_at"] = now()
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, "parallel_checks_done", "data_check",
                                    f"并行只读核对完成（线程 {d_res['thread_id']} / {m_res['thread_id']}，R2 仍待复核放行）",
                                    payload={"data_start": d_res["start"], "data_end": d_res["end"],
                                             "method_start": m_res["start"], "method_end": m_res["end"],
                                             "data_thread": d_res["thread_id"], "method_thread": m_res["thread_id"]})
                    return
            if m_res.get("drifts"):
                _stop_for_drift(ledger, who, task_id, m_res["drifts"])
            return

        # Stage 1b: Atomic permission recheck & SINGLE release of held R2 run
        if tb["nodes"]["permission_recheck"]["state"] == "waiting":
            drifts_now = _check_frozen_locks(plan_body)
            if drifts_now:
                _stop_for_drift(ledger, who, task_id, drifts_now)
                return
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.TASK_KIND, task_id)
                if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                    return
                if rec["body"]["budget"]["expires_at"] <= now():
                    return
                t2 = dict(rec["body"])
                ts = now()
                research_flow.release_held(s, t2["r2_run_id"], ledger=ledger)
                t2["nodes"]["permission_recheck"].update(
                    state="done", decision_kind="rule", start=ts, end=ts, attempts=1,
                    output={"released_r2_run_id": t2["r2_run_id"], "r2_phase_after": "active"},
                )
                t2["updated_at"] = now()
                _save_task(s, task_id, t2, rec["id"])
                rc.append_event(s, task_id, "r2_released", "permission_recheck",
                                f"许可与冻结锁复核通过，单次放行 R2（{t2['r2_run_id'][:8]}）")
            return

        # Stage 2: Monitor single released R2 run (never re-executes R2!)
        r2_detail = _load_r2_detail_internal(ledger, who, tb["r2_run_id"])
        r2_state = r2_detail["state"]
        r2_phase = r2_state["phase"]

        if tb["nodes"]["verify_join"]["state"] != "done":
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.TASK_KIND, task_id)
                if not rec or rec["body"]["phase"] != "active":
                    return
                t2 = dict(rec["body"])
                for r2_k, r3_k in (("Stata", "estimate_stata"), ("Python", "estimate_python")):
                    if r3_k in t2["nodes"] and r2_k in (r2_state.get("nodes") or {}):
                        rn = r2_state["nodes"][r2_k]
                        t2["nodes"][r3_k].update(
                            state=rn["state"], decision_kind="engine",
                            start=rn.get("start"), end=rn.get("end"),
                            attempts=rn.get("attempt", 0),
                            safe_error=rn.get("error") or "",
                        )
                if r2_phase in ("active", "held"):
                    t2["updated_at"] = now()
                    _save_task(s, task_id, t2, rec["id"])
                    return
                if r2_phase in ("cancelled", "revoked", "expired"):
                    t2.update(phase=r2_phase, terminal_reason=f"r2_{r2_phase}", updated_at=now(),
                              summary=dict(reportable=False, quarantined=True, main_status=r2_phase, aux_status="skipped",
                                           headline_reason=f"关联 R2 运行已{r2_phase}", difference_keys=[]))
                    rep_id, _ = _archive_report(s, task_id, plan_body, t2, r2_detail=r2_detail)
                    t2["report_id"] = rep_id
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, r2_phase, "verify_join", f"R2 终态同步：{r2_phase}")
                    return

                summ = _extract_r2_summary(plan_body, r2_detail)
                t2["summary"] = summ
                if not summ["reportable"] or r2_phase != "complete":
                    t2["nodes"]["verify_join"].update(state="failed", decision_kind="rule", end=now(), attempts=1,
                                                      safe_error=summ["headline_reason"] or "核验未通过")
                    for skip_k in ("aux_route", "sensitivity_loo"):
                        if skip_k in t2["nodes"]:
                            t2["nodes"][skip_k]["state"] = "skipped"
                    t2["nodes"]["report_build"].update(state="done", decision_kind="rule", start=now(), end=now(), attempts=1)
                    t2["nodes"]["archive"].update(state="done", decision_kind="archive", start=now(), end=now(), attempts=1)
                    t2.update(phase="quarantined" if summ["quarantined"] else "failed",
                              terminal_reason="r2_verification_failed", updated_at=now())
                    rep_id, _ = _archive_report(s, task_id, plan_body, t2, r2_detail=r2_detail)
                    t2["report_id"] = rep_id
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, "quarantined", "verify_join", summ["headline_reason"] or "核验隔离，仅生成诊断记录")
                    return

                t2["nodes"]["verify_join"].update(state="done", decision_kind="rule", start=now(), end=now(), attempts=1,
                                                  output={"primary_engine": summ["primary_engine"], "main_status": "verified", "reportable": True})
                t2["updated_at"] = now()
                _save_task(s, task_id, t2, rec["id"])
                rc.append_event(s, task_id, "verified", "verify_join", f"主估计核验汇合通过（主来源：{summ['primary_engine']}）")
            return

        # Stage 3a: Auxiliary tool SELECTION (strictly separated from host execution & mandatory LOO!)
        aux_node = tb["nodes"]["aux_route"]
        if aux_node["state"] in ("waiting_external", "running_external"):
            return
        if aux_node["state"] == "waiting":
            aux_mode = plan_body.get("aux_mode") or "builtin"
            menu = rc.aux_menu_for(plan_body["method_kind"])
            brief = _build_observation_brief(plan_body, tb)
            if aux_mode == "external_mcp":
                with ledger.connection(write=True) as sql:
                    s = Records(sql, actor_for(sql, who))
                    rec = s.latest(rc.TASK_KIND, task_id)
                    if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                        return
                    t2 = dict(rec["body"])
                    t2["nodes"]["aux_route"].update(state="waiting_external", start=now(), decision_kind="external_mcp")
                    t2["updated_at"] = now()
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, "waiting_external", "aux_route", "等待绑定 R3 委托（SDK/MCP）领取并提交受限选择")
                return

            # Pre-check prior attempts, expiry, and model budget BEFORE reserving or entering any model call!
            att_id = None
            brief_digest = digest(brief)
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.TASK_KIND, task_id)
                if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                    return
                if rec["body"]["budget"]["expires_at"] <= now():
                    return
                t2 = dict(rec["body"])
                aux_sel_atts = [
                    a for a in rc.list_attempts(sql, who, task_id)
                    if a["node"] == "aux_route" and str(a["tool"]).startswith("select:")
                ]
                if any(a["state"] in ("reserved", "unknown") for a in aux_sel_atts):
                    msg = "检测到在途或未知的辅助选择尝试，已停止并等待对账（未重发）"
                    t2.update(
                        phase="needs_reconcile",
                        terminal_reason="inflight_attempt_unknown",
                        updated_at=now(),
                        summary=_mark_summary_needs_reconcile(rec["body"].get("summary"), msg),
                    )
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, "needs_reconcile", "aux_route", msg)
                    return
                if any(a["state"] == "succeeded" for a in aux_sel_atts):
                    return

                if aux_mode == "qwen_local":
                    budget_exhausted = (
                        t2["budget"].get("model_calls_used", 0) >= t2["budget"].get("model_calls_limit", 0)
                    )
                    prior_qwen = [a for a in aux_sel_atts if a["tool"] == "select:qwen_local"]
                    # HARD GUARD: when model budget is exhausted OR prior model call already ran, NEVER enter select_aux_tool!
                    if budget_exhausted or prior_qwen:
                        if plan_body.get("allow_rule_fallback", True):
                            opts = list(menu.keys())
                            pick = opts[0] if (brief.get("missing_dropped") or brief.get("singleton_dropped") or brief.get("tied_x_pairs_excluded")) else opts[-1]
                            fb_reason = "model_budget_exhausted" if budget_exhausted else "prior_model_attempt_failed"
                            dec_fb = dict(
                                decision_kind="rule_fallback", source="rule_fallback", selected_tool=pick,
                                available=menu, input_brief=brief, fallback_reason=fb_reason, model_lock=None,
                                start=now(), end=now(),
                                receipt_hash=digest({"selected": pick, "brief": brief, "source": "rule_fallback", "reason": fb_reason}),
                            )
                            fb_att_id, _ = rc.reserve_attempt(
                                s, task_id, "aux_route", "select:rule_fallback",
                                attempt_no=1, budget_field=None, input_digest=brief_digest,
                            )
                            rc.record_receipt(
                                s, task_id, "aux_route", "select:rule_fallback",
                                attempt_id=fb_att_id, input_digest=brief_digest,
                                output_digest=digest(pick), receipt_hash=dec_fb["receipt_hash"],
                                payload=dec_fb, receipt_type="aux_selection",
                            )
                            rc.finish_attempt(
                                s, fb_att_id, state="succeeded",
                                output_digest=digest(pick), receipt_hash=dec_fb["receipt_hash"], elapsed_ms=0.0,
                            )
                            t2["aux_decision"] = dec_fb
                            t2["summary"] = dict(t2["summary"], aux_decision=dec_fb)
                            t2["nodes"]["aux_route"].update(
                                state="selected", decision_kind="rule_fallback",
                                start=dec_fb["start"], attempts=len(aux_sel_atts) + 1,
                                output={"phase": "selected", "selected_tool": pick, "source": "rule_fallback",
                                        "receipt_hash": dec_fb["receipt_hash"], "fallback_reason": fb_reason},
                            )
                            t2["updated_at"] = now()
                            _save_task(s, task_id, t2, rec["id"])
                            rc.append_event(
                                s, task_id, "aux_tool_selected", "aux_route",
                                f"模型额度已用尽或前次失败，由纯规则独立接管选择：{pick}（未再次调用模型）",
                                payload={"source": "rule_fallback", "decision_kind": "rule_fallback",
                                         "tool": pick, "receipt_hash": dec_fb["receipt_hash"], "fallback_reason": fb_reason},
                            )
                            return
                        warn_msg = "模型调用预算已用尽且未允许规则接管（主结果已核验保留）"
                        t2["summary"] = dict(t2["summary"], aux_status="failed",
                                             warnings=[*(t2["summary"].get("warnings") or []), warn_msg])
                        t2["nodes"]["aux_route"].update(state="failed", end=now(), safe_error=warn_msg)
                        t2["updated_at"] = now()
                        _save_task(s, task_id, t2, rec["id"])
                        rc.append_event(s, task_id, "aux_tool_failed", "aux_route", warn_msg)
                        return
                    t2["budget"]["model_calls_used"] = t2["budget"].get("model_calls_used", 0) + 1
                att_id, _ = rc.reserve_attempt(
                    s, task_id, "aux_route", f"select:{aux_mode}",
                    attempt_no=1, budget_field="model_calls_used" if aux_mode == "qwen_local" else None,
                    input_digest=brief_digest,
                )
                t2["updated_at"] = now()
                _save_task(s, task_id, t2, rec["id"])

            t_sel0 = time.monotonic()
            try:
                if aux_mode == "qwen_local":
                    dec = r3_local_model.select_aux_tool(
                        brief, menu, cancel=stop.is_set,
                        allow_rule_fallback=bool(plan_body.get("allow_rule_fallback", True)),
                        expected_lock=plan_body.get("local_model_lock"),
                    )
                elif aux_mode == "managed":
                    dec = r3_managed_client.run_managed_aux_client(brief, menu)
                else:
                    opts = list(menu.keys())
                    pick = opts[0] if (brief.get("missing_dropped") or brief.get("singleton_dropped") or brief.get("tied_x_pairs_excluded")) else opts[-1]
                    dec = dict(
                        decision_kind="rule", source="builtin_rule", selected_tool=pick,
                        available=menu, input_brief=brief, fallback_reason=None, model_lock=None,
                        start=now(), end=now(),
                        receipt_hash=digest({"selected": pick, "brief": brief, "source": "builtin_rule"}),
                    )
                sel_ms = round((time.monotonic() - t_sel0) * 1000, 1)
                with ledger.connection(write=True) as sql:
                    s = Records(sql, actor_for(sql, who))
                    rc.record_receipt(
                        s, task_id, "aux_route", f"select:{aux_mode}",
                        attempt_id=att_id, input_digest=brief_digest,
                        output_digest=digest(dec["selected_tool"]), receipt_hash=dec["receipt_hash"],
                        payload=dec, receipt_type="aux_selection",
                    )
                    rc.finish_attempt(s, att_id, state="succeeded", output_digest=digest(dec["selected_tool"]),
                                      receipt_hash=dec["receipt_hash"], elapsed_ms=sel_ms)
                    rec = s.latest(rc.TASK_KIND, task_id)
                    if not rec or rec["body"]["phase"] != "active":
                        return
                    t2 = dict(rec["body"])
                    t2["aux_decision"] = dec
                    t2["summary"] = dict(t2["summary"], aux_decision=dec)
                    t2["nodes"]["aux_route"].update(
                        state="selected", decision_kind=dec["decision_kind"],
                        start=dec.get("start") or now(), attempts=1,
                        output={"phase": "selected", "selected_tool": dec["selected_tool"], "source": dec["source"],
                                "receipt_hash": dec["receipt_hash"]},
                    )
                    t2["updated_at"] = now()
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, "aux_tool_selected", "aux_route",
                                    f"已选择辅助核对（{dec['source']} · {dec['decision_kind']}）：{dec['selected_tool']}（待宿主执行）",
                                    payload={"source": dec["source"], "decision_kind": dec["decision_kind"],
                                             "tool": dec["selected_tool"], "receipt_hash": dec["receipt_hash"],
                                             "fallback_reason": dec.get("fallback_reason")})
            except Exception as err:
                sel_ms = round((time.monotonic() - t_sel0) * 1000, 1)
                with ledger.connection(write=True) as sql:
                    s = Records(sql, actor_for(sql, who))
                    rc.finish_attempt(s, att_id, state="failed", elapsed_ms=sel_ms, error=str(err))
                    rec = s.latest(rc.TASK_KIND, task_id)
                    if not rec or rec["body"]["phase"] != "active":
                        return
                    t2 = dict(rec["body"])
                    warn_msg = f"辅助选择失败（主结果已核验保留）：{str(err)[:120]}"
                    t2["summary"] = dict(t2["summary"], aux_status="failed",
                                         warnings=[*(t2["summary"].get("warnings") or []), warn_msg])
                    t2["nodes"]["aux_route"].update(state="failed", end=now(), attempts=1, safe_error=warn_msg)
                    t2["updated_at"] = now()
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, "aux_tool_failed", "aux_route", warn_msg)
            return

        # Stage 3b: HOST EXECUTION + INDEPENDENT RECEIPT VERIFICATION of selected auxiliary tool!
        if aux_node["state"] == "selected":
            dec = tb.get("aux_decision") or {}
            chosen_tool = dec.get("selected_tool")
            exec_tool_key = f"exec:{chosen_tool}"
            exec_in_dig = r3_aux_tools.expected_input_digest(
                plan_body["method_kind"], chosen_tool,
                plan_body["summary_card"]["view_hash"], tb["r2_run_id"],
            )
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.TASK_KIND, task_id)
                if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                    return
                if rec["body"]["budget"]["expires_at"] <= now():
                    return
                existing_exec = [
                    a for a in rc.list_attempts(sql, who, task_id)
                    if a["node"] == "aux_route" and a["tool"] == exec_tool_key
                ]
                if any(a["state"] in ("reserved", "unknown") for a in existing_exec):
                    t2 = dict(rec["body"])
                    msg = "检测到在途或未知的辅助工具执行尝试，已停止并等待对账（未重投）"
                    t2.update(
                        phase="needs_reconcile", terminal_reason="inflight_attempt_unknown", updated_at=now(),
                        summary=_mark_summary_needs_reconcile(rec["body"].get("summary"), msg),
                    )
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, "needs_reconcile", "aux_route", msg)
                    return
                if any(a["state"] == "succeeded" for a in existing_exec):
                    return
                att_id, _ = rc.reserve_attempt(
                    s, task_id, "aux_route", exec_tool_key,
                    attempt_no=1, input_digest=exec_in_dig,
                )
            exec_ctx = dict(
                view_hash=plan_body["summary_card"]["view_hash"],
                r2_run_id=tb["r2_run_id"],
                r2_detail=r2_detail,
                summary=tb["summary"],
            )
            with ledger.connection() as sql:
                s = Records(sql, actor_for(sql, who))
                mat = r_assets.materialize_asset_grant(
                    ledger, s, s.actor, plan_body["r2_request"]["asset"],
                    r5_admission_id=plan_body.get("r5_admission_id"),
                )
                if plan_body["method_kind"] == "twfe":
                    tw_spec = r2_detail["plan"]["asset_twfe"]
                    canon_bytes, _, _ = asset_twfe.build_engine_projection(
                        mat["payload_bytes"], tw_spec["field_mapping"],
                        r2_detail["plan"]["asset"]["key_fields"], r2_detail["plan"]["asset"]["key_types"],
                        frozen_entity_map=tw_spec["entity_map"],
                    )
                    require(sha(canon_bytes) == tw_spec["canonical_input_sha256"], "辅助核对前规范化投影摘要漂移")
                    exec_ctx["canon_bytes"] = canon_bytes
                else:
                    exec_ctx["payload_bytes"] = mat["payload_bytes"]
                    exec_ctx["outcome"] = plan_body["summary_card"]["outcome_source"]
                    exec_ctx["exposure"] = plan_body["summary_card"]["exposure_source"]
                    exec_ctx["sample_filter"] = plan_body["summary_card"].get("sample_filter") or ""
            try:
                exec_rec = r3_aux_tools.execute_aux_tool(plan_body["method_kind"], chosen_tool, exec_ctx)
                v_ok, v_reason, _v_det = r3_aux_tools.verify_aux_execution_receipt(
                    exec_rec,
                    expected_method_kind=plan_body["method_kind"],
                    expected_tool=chosen_tool,
                    expected_view_hash=plan_body["summary_card"]["view_hash"],
                    expected_r2_run_id=tb["r2_run_id"],
                )
                with ledger.connection(write=True) as sql:
                    s = Records(sql, actor_for(sql, who))
                    rec = s.latest(rc.TASK_KIND, task_id)
                    if not v_ok:
                        err_msg = f"辅助执行回执独立核验失败：{v_reason}"
                        rc.finish_attempt(
                            s, att_id, state="failed",
                            output_digest=None, receipt_hash=None,
                            elapsed_ms=exec_rec.get("elapsed_ms") if isinstance(exec_rec, dict) else None,
                            error=err_msg,
                        )
                        if not rec or rec["body"]["phase"] != "active":
                            return
                        t2 = dict(rec["body"])
                        t2["aux_execution"] = None
                        t2["aux_verification_error"] = v_reason
                        warn_msg = f"辅助回执核验失败（{chosen_tool}，主结果已独立保留）：{v_reason}"
                        t2["summary"] = dict(
                            t2["summary"],
                            aux_execution=None,
                            aux_verification_error=v_reason,
                            aux_status="failed",
                            warnings=[*(t2["summary"].get("warnings") or []), warn_msg],
                        )
                        t2["nodes"]["aux_route"].update(
                            state="failed",
                            end=now(),
                            output={
                                "phase": "receipt_verification_failed",
                                "selected_tool": chosen_tool,
                                "source": dec.get("source"),
                                "verification_error": v_reason,
                                "rejected_receipt_hash": str(exec_rec.get("receipt_hash") or "")[:16] if isinstance(exec_rec, dict) else None,
                            },
                            safe_error=err_msg,
                        )
                        t2["updated_at"] = now()
                        _save_task(s, task_id, t2, rec["id"])
                        rc.append_event(
                            s, task_id, "aux_receipt_rejected", "aux_route", warn_msg,
                            payload={"tool": chosen_tool, "reason": v_reason,
                                     "rejected_receipt_hash": str(exec_rec.get("receipt_hash") or "")[:16] if isinstance(exec_rec, dict) else None},
                        )
                        return

                    ok_exec = (exec_rec["status"] == "succeeded" and exec_rec["verdict"] == "ok")
                    rc.record_receipt(
                        s, task_id, "aux_route", exec_tool_key,
                        attempt_id=att_id, input_digest=exec_in_dig,
                        output_digest=exec_rec["output_digest"], receipt_hash=exec_rec["receipt_hash"],
                        payload=exec_rec, receipt_type="aux_execution",
                    )
                    rc.finish_attempt(
                        s, att_id, state="succeeded" if ok_exec else "failed",
                        output_digest=exec_rec["output_digest"], receipt_hash=exec_rec["receipt_hash"],
                        elapsed_ms=exec_rec["elapsed_ms"], error="" if ok_exec else (exec_rec.get("safe_summary") or ""),
                    )
                    if not rec or rec["body"]["phase"] != "active":
                        return
                    t2 = dict(rec["body"])
                    t2["aux_execution"] = exec_rec
                    t2["aux_verification_error"] = None
                    new_warnings = list(t2["summary"].get("warnings") or [])
                    if not ok_exec:
                        new_warnings.append(f"辅助核对发现差异（{exec_rec['tool']}，主结果保持独立核验）")
                    t2["summary"] = dict(
                        t2["summary"],
                        aux_execution=exec_rec,
                        aux_verification_error=None,
                        aux_status="succeeded" if ok_exec else "failed",
                        warnings=new_warnings,
                    )
                    t2["nodes"]["aux_route"].update(
                        state="done" if ok_exec else "failed",
                        end=exec_rec["end"],
                        output={
                            "phase": "executed" if ok_exec else "exec_failed",
                            "selected_tool": exec_rec["tool"],
                            "source": dec.get("source"),
                            "verdict": exec_rec["verdict"],
                            "elapsed_ms": exec_rec["elapsed_ms"],
                            "receipt_hash": exec_rec["receipt_hash"],
                            "evidence_id": exec_rec["evidence_id"],
                        },
                        safe_error="" if ok_exec else (exec_rec.get("safe_summary") or "辅助核对未通过"),
                    )
                    t2["updated_at"] = now()
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(
                        s, task_id, "aux_tool_executed" if ok_exec else "aux_tool_failed", "aux_route",
                        exec_rec["safe_summary"] or f"辅助核对已执行：{exec_rec['tool']}",
                        payload={"tool": exec_rec["tool"], "status": exec_rec["status"], "verdict": exec_rec["verdict"],
                                 "elapsed_ms": exec_rec["elapsed_ms"], "receipt_hash": exec_rec["receipt_hash"],
                                 "evidence_id": exec_rec["evidence_id"]},
                    )
            except Exception as err:
                with ledger.connection(write=True) as sql:
                    s = Records(sql, actor_for(sql, who))
                    rc.finish_attempt(s, att_id, state="failed", error=str(err))
                    rec = s.latest(rc.TASK_KIND, task_id)
                    if not rec or rec["body"]["phase"] != "active":
                        return
                    t2 = dict(rec["body"])
                    warn_msg = f"辅助工具执行异常（主结果已核验保留）：{str(err)[:120]}"
                    t2["summary"] = dict(t2["summary"], aux_status="failed",
                                         warnings=[*(t2["summary"].get("warnings") or []), warn_msg])
                    t2["nodes"]["aux_route"].update(state="failed", end=now(), safe_error=warn_msg)
                    t2["updated_at"] = now()
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, "aux_tool_failed", "aux_route", warn_msg)
            return

        # Stage 4: Pre-registered Leave-One-Entity-Out batch (EXACTLY as approved, independent of aux tool choice!)
        if "sensitivity_loo" in tb["nodes"] and tb["nodes"]["sensitivity_loo"]["state"] == "waiting":
            loo_start_ts = now()
            r2_plan_obj = r2_detail["plan"]
            tw_spec = r2_plan_obj["asset_twfe"]
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.TASK_KIND, task_id)
                if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                    return
                if rec["body"]["budget"]["expires_at"] <= now():
                    return
                prior_loo = [
                    a for a in rc.list_attempts(sql, who, task_id)
                    if a["node"] == "sensitivity_loo" and a["tool"] == "loo.twfe.v1"
                ]
                if any(a["state"] in ("reserved", "unknown") for a in prior_loo):
                    t2 = dict(rec["body"])
                    msg = "检测到在途或未知的留一诊断批次，已停止并等待对账（未重投）"
                    t2.update(
                        phase="needs_reconcile", terminal_reason="inflight_attempt_unknown", updated_at=now(),
                        summary=_mark_summary_needs_reconcile(rec["body"].get("summary"), msg),
                    )
                    _save_task(s, task_id, t2, rec["id"])
                    rc.append_event(s, task_id, "needs_reconcile", "sensitivity_loo", msg)
                    return
                if any(a["state"] == "succeeded" for a in prior_loo):
                    return
                att_id, _ = rc.reserve_attempt(
                    s, task_id, "sensitivity_loo", "loo.twfe.v1",
                    attempt_no=1, input_digest=tw_spec["canonical_input_sha256"],
                )
            with ledger.connection() as sql:
                s = Records(sql, actor_for(sql, who))
                mat = r_assets.materialize_asset_grant(
                    ledger, s, s.actor, plan_body["r2_request"]["asset"],
                    r5_admission_id=plan_body.get("r5_admission_id"),
                )
                canon_bytes, _, _ = asset_twfe.build_engine_projection(
                    mat["payload_bytes"], tw_spec["field_mapping"],
                    r2_plan_obj["asset"]["key_fields"], r2_plan_obj["asset"]["key_types"],
                    frozen_entity_map=tw_spec["entity_map"],
                )
                require(sha(canon_bytes) == tw_spec["canonical_input_sha256"], "留一诊断前规范化投影摘要漂移")
            st_keys = r2_detail["results"]["Stata"]["payload"]["keys"]
            main_b = tb["summary"]["core"]["b"]
            loo_cfg = plan_body["diagnostics_plan"]["leave_one_out"]
            loo_res = r3_diag.run_leave_one_entity_out(
                canon_bytes, tw_spec["entity_map"], st_keys, main_b,
                max_entities=loo_cfg["max_entities"],
                timeout_seconds=loo_cfg["budget_seconds"],
                min_disclosure_clusters=loo_cfg["disclosure_min_clusters"],
            )
            loo_end_ts = now()
            ok_loo = (loo_res["status"] == "complete")
            safe_loo = rc.sanitize_loo_summary(loo_res)
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                if loo_res.get("receipt_sha256"):
                    rc.record_receipt(
                        s, task_id, "sensitivity_loo", "loo.twfe.v1",
                        attempt_id=att_id, input_digest=tw_spec["canonical_input_sha256"],
                        output_digest=digest(safe_loo), receipt_hash=loo_res["receipt_sha256"],
                        payload=loo_res, receipt_type="loo_batch",
                    )
                rc.finish_attempt(
                    s, att_id, state="succeeded" if ok_loo else "failed",
                    output_digest=digest(safe_loo), receipt_hash=loo_res.get("receipt_sha256"),
                    elapsed_ms=loo_res.get("elapsed_ms"), error="" if ok_loo else (loo_res.get("reason") or ""),
                )
                rec = s.latest(rc.TASK_KIND, task_id)
                if not rec or rec["body"]["phase"] != "active":
                    return
                t2 = dict(rec["body"])
                t2["loo_result"] = loo_res
                new_warnings = list(t2["summary"].get("warnings") or [])
                if not ok_loo or not loo_res.get("disclosure_allowed"):
                    new_warnings.append(loo_res.get("note") or "留一诊断未完整完成或披露受限")
                t2["summary"] = dict(t2["summary"], loo=loo_res, warnings=new_warnings)
                t2["nodes"]["sensitivity_loo"].update(
                    state="done" if ok_loo else "failed",
                    decision_kind="engine", start=loo_start_ts, end=loo_end_ts, attempts=1,
                    output=safe_loo,
                    safe_error="" if ok_loo else (loo_res.get("reason") or "覆盖不完整"),
                )
                t2["updated_at"] = loo_end_ts
                _save_task(s, task_id, t2, rec["id"])
                rc.append_event(
                    s, task_id, "loo_done" if ok_loo else "loo_partial", "sensitivity_loo",
                    f"逐企业留一诊断 {loo_res['succeeded']}/{loo_res['planned_entities']}（状态：{loo_res['status']}，披露：{'允许' if loo_res['disclosure_allowed'] else '受限'}）",
                )
            return

        # Stage 5: Final drift check BEFORE report build & immutable local archival!
        drifts_end = _check_frozen_locks(plan_body)
        if drifts_end:
            _stop_for_drift(ledger, who, task_id, drifts_end, reason_prefix="归档前检测到冻结锁变化，拒绝生成新研究报告")
            return
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(rc.TASK_KIND, task_id)
            if not rec or rec["body"]["phase"] != "active":
                return
            t2 = dict(rec["body"])
            has_warnings = (
                bool(t2["summary"].get("warnings"))
                or bool(t2["summary"].get("aux_verification_error"))
                or t2["summary"].get("aux_status") == "failed"
                or (t2.get("loo_result") is not None and t2["loo_result"].get("status") != "complete")
            )
            final_phase = "complete_with_warnings" if has_warnings else "complete"
            ts = now()
            t2["summary"] = dict(t2["summary"], overall_complete=(final_phase == "complete"), needs_reconcile=False)
            t2["nodes"]["report_build"].update(state="done", decision_kind="rule", start=ts, end=ts, attempts=1)
            t2["nodes"]["archive"].update(state="done", decision_kind="archive", start=ts, end=ts, attempts=1)
            t2.update(phase=final_phase, terminal_reason=None, updated_at=ts)
            rep_id, _ = _archive_report(s, task_id, plan_body, t2, r2_detail=r2_detail)
            t2["report_id"] = rep_id
            _save_task(s, task_id, t2, rec["id"])
            rc.append_event(s, task_id, "archived", "archive", f"研究报告与证据索引已本地归档（{rep_id[:8]}）",
                            payload={"report_id": rep_id, "phase": final_phase})
    except Exception as exc:
        logging.exception("R3 task %s", task_id)
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(rc.TASK_KIND, task_id)
            if rec and rec["body"]["phase"] == "active":
                t2 = dict(rec["body"])
                reason = f"任务协调异常（{type(exc).__name__}）：{str(exc)[:120]}"
                t2.update(phase="failed", terminal_reason="coordinator_error", updated_at=now(),
                          summary=dict(reportable=False, quarantined=True, main_status="failed", aux_status="failed",
                                       headline_reason=reason, difference_keys=["coordinator_error"]))
                try:
                    rep_id, _ = _archive_report(s, task_id, plan_body, t2)
                    t2["report_id"] = rep_id
                except Exception:
                    pass
                _save_task(s, task_id, t2, rec["id"])
                rc.append_event(s, task_id, "failed", "root", reason)


def start(ledger):
    """Background R3 coordinator loop; reconciles stuck reserved attempts on startup instead of blind reruns."""
    stop = threading.Event()
    recovered = set()

    def loop():
        while not stop.wait(0.32):
            try:
                with ledger.connection() as sql:
                    rows = sql.execute(
                        """SELECT owner_id, stream FROM mixed_records e
                           WHERE kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
                           AND json_extract(body,'$.phase')='active'""",
                        (rc.TASK_KIND,),
                    ).fetchall()
                for who, task_id in rows:
                    if stop.is_set():
                        break
                    if task_id not in recovered:
                        recovered.add(task_id)
                        if _recover_inflight_attempts(ledger, who, task_id):
                            continue
                    step_task(ledger, who, task_id, stop)
            except Exception:
                logging.exception("R3 coordinator loop")

    t = threading.Thread(target=loop, daemon=True)
    t.start()

    def close():
        stop.set()
        t.join(5)

    return close
