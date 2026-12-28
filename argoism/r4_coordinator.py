"""R4-06..10: Collaborative multi-agent round coordinator wrapping a single bound R3 task (held -> parallel checks -> resume -> review -> compare -> archive)."""
from concurrent.futures import ThreadPoolExecutor
import logging
import threading
import time
import uuid

from argoism.core import Problem, digest, now, sha
from argoism.mixed_records import Records
from argoism import (
    r3_contracts as r3c,
    r3_coordinator as r3_coord,
    r3_local_model,
    r3_managed_client,
    r4_compare,
    r4_contracts as rc,
    r4_deepseek,
    r4_goals,
    r4_projects,
    research_assets as r_assets,
    research_flow,
)
from argoism.study_service import actor_for, require


def _save_round(s, round_id, body, previous_id):
    return s.append(rc.ROUND_KIND, body, stream=round_id, previous=previous_id)


def _init_nodes(dag):
    return {
        k: dict(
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
        for k, meta in dag.items()
    }


def _check_frozen_digests(plan_body):
    drifts = {}
    cur_r4 = rc.code_digest()
    if plan_body.get("r4_code_digest") and plan_body["r4_code_digest"] != cur_r4:
        drifts["r4_code_digest"] = {"expected": plan_body["r4_code_digest"], "actual": cur_r4}
    cur_r3 = r3c.code_digest()
    if plan_body.get("r3_code_digest") and plan_body["r3_code_digest"] != cur_r3:
        drifts["r3_code_digest"] = {"expected": plan_body["r3_code_digest"], "actual": cur_r3}
    cur_r2 = research_flow.code()
    if plan_body.get("r2_code_digest") and plan_body["r2_code_digest"] != cur_r2:
        drifts["r2_code_digest"] = {"expected": plan_body["r2_code_digest"], "actual": cur_r2}
    return drifts


def _review_brief(plan_body, round_body):
    summ = round_body.get("summary") or {}
    return dict(
        method_kind=plan_body.get("method_kind"),
        has_parent=bool(plan_body.get("parent_round_id")),
        ref_count=len(plan_body.get("frozen_refs") or []),
        inert_ref_count=sum(1 for r in (plan_body.get("frozen_refs") or []) if r.get("inert_source_only")),
        main_verified=(summ.get("main_status") == "verified"),
    )


def _execute_review_tool(tool_name, plan_body, round_body, r3_detail, comparison):
    """Real deterministic read-only collaborative review tool execution with independent receipt."""
    t0 = time.monotonic()
    started = now()
    if tool_name == "verify_cross_round_consistency":
        summ = round_body.get("summary") or {}
        if isinstance(comparison, dict):
            verdict = "ok"
            msg = f"跨轮次核对完成：{comparison.get('status_label')}（Δ={comparison.get('delta')}）。"
            detail = dict(
                comparison_status=comparison.get("status"),
                sample_changed=comparison.get("sample_changed"),
                delta=comparison.get("delta"),
                blockers=comparison.get("blockers") or [],
            )
        else:
            verdict = "ok" if summ.get("main_status") == "verified" else "mismatch"
            msg = "首轮基线核对完成，无父轮次待对比。" if verdict == "ok" else "主结果尚未核验完成。"
            detail = dict(comparison_status="baseline_only", main_status=summ.get("main_status"))
    elif tool_name == "audit_citation_and_boundary_tags":
        refs = plan_body.get("frozen_refs") or []
        inert_cnt = sum(1 for r in refs if r.get("inert_source_only"))
        all_sha_ok = all(isinstance(r.get("content_sha256"), str) and len(r.get("content_sha256")) == 64 for r in refs)
        verdict = "ok" if all_sha_ok else "mismatch"
        msg = f"引文核对通过：{len(refs)} 项来源摘要完整（隔离惰性指令文本 {inert_cnt} 项），识别边界已分开标注。" if all_sha_ok else "存在缺少摘要的引用来源。"
        detail = dict(refs_checked=len(refs), inert_isolated=inert_cnt, all_sha_ok=all_sha_ok)
    else:
        raise ValueError(f"未获准的协作审阅工具：{tool_name}")

    result = dict(detail, verdict=verdict, conclusion=msg)
    in_dig = digest({
        "tool": tool_name, "version": "1.0",
        "round_id": round_body["id"], "r3_task_id": round_body.get("r3_task_id"),
    })
    out_dig = digest(result)
    status = "succeeded" if verdict == "ok" else "failed"
    r_hash = digest({"tool": tool_name, "version": "1.0", "status": status, "input_digest": in_dig, "output_digest": out_dig})
    return dict(
        schema="r4_review_execution.v1",
        tool=tool_name,
        tool_label=rc.REVIEW_TOOL_LABELS.get(tool_name, tool_name),
        tool_version="1.0",
        status=status,
        verdict=verdict,
        input_digest=in_dig,
        output_digest=out_dig,
        receipt_hash=r_hash,
        result=result,
        safe_summary=msg,
        start=started,
        end=now(),
        elapsed_ms=round((time.monotonic() - t0) * 1000, 2),
    )


def approve_round(ledger, s, project_id, body):
    """Single atomic approval binding R4 round -> unique paused R3 task -> unique HELD R2 run."""
    require(s.actor.kind == "owner", "仅研究空间所有者可批准研究轮次", 403)
    req = (body or {}).get("request")
    expected = (body or {}).get("expected")
    require(isinstance(req, dict) and isinstance(expected, str), "缺少批准参数或摘要")

    pv = r4_goals.build_round_plan_preview(ledger, s, project_id, req)
    require(pv["status"] == "preview", pv.get("reason") or pv.get("question") or "当前目标尚未达到可批准状态")
    require(pv["expected"] == expected, "研究项目、资料修订、授权或方法已变化，请重新预演计划", 409)

    plan_body = pv["plan"]
    # Approve R3 ONCE (creates HELD R2 run) then immediately pause R3 so R2 stays held with 0 attempts
    # until R4's TWO parallel collaborative check branches complete and join!
    r3_res = r3_coord.approve_plan(ledger, s, {"request": plan_body["r3_request"], "expected": plan_body["r3_expected"]})
    r3_task_id = r3_res["task_id"]
    r2_run_id = r3_res["r2_run_id"]
    r3_coord.control_task(s, r3_task_id, "pause", "等待 R4 并行数据与文献/方法核对汇合后放行")

    existing_nos = [
        h["body"].get("round_no") or 0
        for h in s.heads(rc.ROUND_KIND)
        if h["body"].get("project_id") == project_id
    ]
    round_no = max(existing_nos, default=0) + 1
    plan_id = str(uuid.uuid4())
    round_id = str(uuid.uuid4())
    ts = now()
    stored_plan = dict(plan_body, id=plan_id, approved_at=ts, round_id=round_id, r3_task_id=r3_task_id, r2_run_id=r2_run_id, expected=expected)
    s.append(rc.ROUND_PLAN_KIND, stored_plan, stream=plan_id)

    round_body = dict(
        schema="round.v1",
        id=round_id,
        project_id=project_id,
        round_no=round_no,
        origin="r4",
        parent_round_id=plan_body.get("parent_round_id"),
        plan_id=plan_id,
        r3_task_id=r3_task_id,
        r2_run_id=r2_run_id,
        goal=plan_body["raw_goal"],
        phase="active",
        paused=False,
        terminal_reason=None,
        nodes=_init_nodes(stored_plan["dag"]),
        budget=dict(
            parallel_limit=stored_plan["limits"]["parallel"],
            model_calls_limit=stored_plan["limits"]["model_calls"],
            model_calls_used=0,
            retries_limit=stored_plan["limits"]["retries"],
            retries_used=0,
            remote_cost_usd=0.0,
            expires_at=stored_plan["limits"]["expires_at"],
        ),
        summary=None,
        comparison=None,
        report=None,
        review_claim=None,
        review_submission=None,
        review_decision=None,
        review_execution=None,
        detached=False,
        created_at=ts,
        updated_at=ts,
    )
    s.append(rc.ROUND_KIND, round_body, stream=round_id)
    rc.append_event(
        s, round_id, "approved", "root",
        f"一次批准 R{round_no}（绑定 R3 {r3_task_id[:8]} / R2 {r2_run_id[:8]}，待并行核对汇合）",
        payload={"plan_id": plan_id, "r3_task_id": r3_task_id, "r2_run_id": r2_run_id, "expected": expected},
    )
    return dict(round_id=round_id, plan_id=plan_id, round_no=round_no, r3_task_id=r3_task_id, r2_run_id=r2_run_id, phase="active")


def _run_parallel_r4_checks(ledger, who, plan_body):
    """Execute TWO genuinely independent read-only collaborative agents in parallel (data/grant vs lit/method)."""
    def _data_sample_agent():
        t0 = now()
        tid = threading.get_ident()
        try:
            with ledger.connection() as sql:
                s = Records(sql, actor_for(sql, who))
                auth_all = r_assets.list_authorized_sources(ledger, s)
                chosen_gid = plan_body.get("chosen_grant_id")
                snap_id = plan_body["r3_summary_card"]["snapshot_id"]
                src = next(
                    (x for x in auth_all if x["snapshot_id"] == snap_id and x.get("eligible") and (not chosen_gid or x["grant_id"] == chosen_gid)),
                    None,
                )
                if not src:
                    return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error="未找到绑定快照的当前有效 compute 授权")
                mat = r_assets.materialize_asset_grant(ledger, s, s.actor, {
                    "snapshot_id": src["snapshot_id"], "grant_id": src["grant_id"], "session_id": src["session_id"],
                })
                if mat["view_hash"] != plan_body["r3_summary_card"]["view_hash"]:
                    return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error="授权快照投影摘要变化")
                g_row = sql.execute("SELECT created_at FROM data_grants WHERE id=?", (src["grant_id"],)).fetchone()
                ok_rest, rest_msg = rc.require_post_restore_grant(ledger, g_row[0] if g_row else None)
                if not ok_rest:
                    return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error=rest_msg)
                return dict(
                    state="done", start=t0, end=now(), thread_id=tid,
                    output={"snapshot_id": mat["snapshot_id"], "view_hash": mat["view_hash"], "rows": mat["count"]},
                    safe_error="",
                )
        except Exception as err:
            return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error=str(err)[:160])

    def _lit_method_agent():
        t0 = now()
        tid = threading.get_ident()
        try:
            with ledger.connection() as sql:
                s = Records(sql, actor_for(sql, who))
                for fref in plan_body.get("frozen_refs") or []:
                    cur = s.latest(rc.REFERENCE_KIND, fref["id"])
                    if not cur or cur["version"] != fref["version"] or cur["body"].get("content_sha256") != fref["content_sha256"]:
                        return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error=f"文献或资料版本变化（{fref.get('title')}），请重新预演")
                fm = plan_body.get("frozen_method_note")
                if fm:
                    mcur = s.latest(rc.METHOD_NOTE_KIND, fm["id"])
                    if not mcur or mcur["version"] != fm["version"] or not mcur["body"].get("active", True):
                        return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error="关联方法说明卡已变更或停用")
                drifts = _check_frozen_digests(plan_body)
                if drifts:
                    return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error=f"冻结代码摘要变化：{', '.join(sorted(drifts))}", drifts=drifts)
                return dict(
                    state="done", start=t0, end=now(), thread_id=tid,
                    output={"refs_verified": len(plan_body.get("frozen_refs") or []), "method_note_ok": bool(fm)},
                    safe_error="",
                )
        except Exception as err:
            return dict(state="failed", start=t0, end=now(), thread_id=tid, safe_error=str(err)[:160])

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_data = pool.submit(_data_sample_agent)
        f_lit = pool.submit(_lit_method_agent)
        return f_data.result(), f_lit.result()


def control_round(s, round_id, action, note=""):
    require(s.actor.kind == "owner", "仅研究空间所有者可执行轮次控制", 403)
    rec = s.latest(rc.ROUND_KIND, round_id)
    require(rec is not None, "未找到 R4 轮次", 404)
    rb = dict(rec["body"])
    r3_tid = rb.get("r3_task_id")

    if action == "pause":
        require(rb["phase"] == "active", "仅进行中轮次可暂停")
        if r3_tid:
            try:
                r3_coord.control_task(s, r3_tid, "pause", note or "R4 请求暂停")
            except Problem:
                pass
        rb["paused"] = True
        rb["updated_at"] = now()
        _save_round(s, round_id, rb, rec["id"])
        rc.append_event(s, round_id, "pause", "root", "已暂停 R4 轮次及关联 R3（不续期）")
        return rb

    if action == "resume":
        require(rb["phase"] == "active", "仅进行中轮次可恢复")
        require(rb["budget"]["expires_at"] > now(), "轮次授权已过期，无法恢复", 403)
        if r3_tid and rb["nodes"].get("r4_join_release", {}).get("state") == "done":
            try:
                r3_coord.control_task(s, r3_tid, "resume", note or "R4 恢复执行")
            except Problem:
                pass
        rb["paused"] = False
        rb["updated_at"] = now()
        _save_round(s, round_id, rb, rec["id"])
        rc.append_event(s, round_id, "resume", "root", "已恢复 R4 轮次推进")
        return rb

    if action in ("cancel", "revoke"):
        if rb["phase"] in rc.TERMINAL_PHASES and rb["phase"] != "needs_reconcile":
            return rb
        target = "cancelled" if action == "cancel" else "revoked"
        if r3_tid:
            try:
                r3_coord.control_task(s, r3_tid, action, note or f"R4 {target}")
            except Problem:
                pass
        rb["phase"] = target
        rb["paused"] = False
        rb["terminal_reason"] = f"owner_{action}"
        rb["updated_at"] = now()
        prev_s = rb.get("summary") or {}
        if prev_s.get("main_status") == "verified":
            rb["summary"] = dict(prev_s, reportable=False, quarantined=True, review_status=target, overall_complete=False,
                                 headline_reason=f"已{target}（已核验主结果保留供核对）")
        else:
            rb["summary"] = dict(reportable=False, quarantined=True, main_status=target, aux_status="skipped",
                                 review_status="skipped", overall_complete=False, headline_reason=f"已{target}")
        _save_round(s, round_id, rb, rec["id"])
        rc.append_event(s, round_id, action, "root", note or f"负责人已{target}")
        return rb

    if action == "reconcile":
        if rb["phase"] != "needs_reconcile":
            rb["_reconcile"] = dict(status="noop", reconciled=False, collected_count=0, unresolved_attempts=[])
            return rb
        require(rb["budget"]["expires_at"] > now(), "轮次授权已过期，无法对账恢复", 403)
        atts = rc.list_attempts(s.sql, s.owner, round_id)
        pending = [a for a in atts if a["state"] in ("unknown", "reserved")]
        collected, unresolved = [], []
        for att in pending:
            ver = rc.find_verified_receipt(s.sql, s.owner, att)
            if ver:
                collected.append((att, ver))
            else:
                unresolved.append(dict(id=att["id"], node=att["node"], tool=att["tool"], state=att["state"]))
        if unresolved:
            msg = f"未找到 {len(unresolved)} 个未知尝试的已核验回执，保持待对账状态（禁止重发）"
            rc.append_event(s, round_id, "reconcile_unresolved", "root", msg)
            rb["_reconcile"] = dict(status="unresolved", reconciled=False, collected_count=0,
                                    unresolved_attempts=unresolved, message=msg)
            return rb
        for att, ver in collected:
            payload = ver["payload"]
            if ver["receipt_type"] == "review_selection":
                rb["review_decision"] = payload
                rb["nodes"]["r4_review"].update(state="selected", decision_kind=payload.get("decision_kind"),
                                                output={"selected_tool": payload.get("selected_tool"), "collected": True})
            elif ver["receipt_type"] == "review_execution":
                rb["review_execution"] = payload
                ok_rx = (payload.get("status") == "succeeded")
                rb["nodes"]["r4_review"].update(state="done" if ok_rx else "failed", end=now())
            rc.finish_attempt(s, att["id"], state="succeeded", output_digest=ver["output_digest"],
                              receipt_hash=ver["receipt_hash"], elapsed_ms=0.0)
        rb["phase"] = "active"
        rb["terminal_reason"] = None
        rb["updated_at"] = now()
        _save_round(s, round_id, rb, rec["id"])
        rc.append_event(s, round_id, "reconcile_collected", "root", f"仅收集 {len(collected)} 个已核验回执")
        rb["_reconcile"] = dict(status="collected", reconciled=True, collected_count=len(collected), unresolved_attempts=[])
        return rb
    raise Problem(422, "INVALID_ACTION", f"不支持的控制动作：{action}")


def claim_review_task(s, round_id, node, delegate_id, key):
    rec = s.latest(rc.ROUND_KIND, round_id)
    require(rec is not None, "未找到 R4 轮次", 404)
    rb = dict(rec["body"])
    require(rb["phase"] == "active" and not rb.get("paused"), "轮次已结束或暂停中，拒绝领取", 409)
    require(rb["budget"]["expires_at"] > now(), "轮次授权已过期", 403)
    require(node == "r4_review", "仅允许领取协作审阅节点 r4_review", 403)
    rn = rb["nodes"]["r4_review"]
    require(rn["state"] in ("waiting_external", "running_external"), "当前节点未处于待领取状态", 409)
    claim = rb.get("review_claim")
    if claim is not None:
        if claim["delegate_id"] == delegate_id and claim["idempotency_key"] == key:
            return dict(status="claimed_replay", round_id=round_id, node=node, brief=claim["brief"], menu=claim["menu"])
        raise Problem(409, "DELEGATE_ALREADY_CLAIMED", "该审阅节点已被领取")
    pl = s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"])["body"]
    brief = _review_brief(pl, rb)
    rb["review_claim"] = dict(delegate_id=delegate_id, idempotency_key=key, at=now(), brief=brief, menu=dict(rc.REVIEW_MENU))
    rn["state"] = "running_external"
    rn["attempts"] = rn.get("attempts", 0) + 1
    rb["updated_at"] = now()
    _save_round(s, round_id, rb, rec["id"])
    rc.append_event(s, round_id, "review_claimed", node, f"外部受托客户端领取协作审阅（{delegate_id[:8]}）")
    return dict(status="claimed", round_id=round_id, node=node, brief=brief, menu=dict(rc.REVIEW_MENU))


def submit_review_choice(s, round_id, node, delegate_id, tool, reason, key):
    rec = s.latest(rc.ROUND_KIND, round_id)
    require(rec is not None, "未找到 R4 轮次", 404)
    rb = dict(rec["body"])
    sub = rb.get("review_submission")
    if sub is not None:
        if sub["delegate_id"] == delegate_id and sub["idempotency_key"] == key:
            if sub["tool"] == tool and sub["reason"] == reason:
                return dict(status="accepted_replay", round_id=round_id, node=node, tool=tool, receipt_hash=sub["receipt_hash"])
            raise Problem(409, "IDEMPOTENCY_CONFLICT", "同一幂等键提交了不同工具或理由")
        raise Problem(409, "ALREADY_SUBMITTED", "协作审阅已完成提交，拒绝重复或迟到回执")
    require(rb["phase"] == "active" and not rb.get("paused"), "轮次已结束或暂停中，拒绝接收回执", 409)
    require(rb["budget"]["expires_at"] > now(), "轮次授权已过期", 403)
    require(node == "r4_review" and rb["nodes"]["r4_review"]["state"] == "running_external", "节点未处于待提交状态", 409)
    claim = rb.get("review_claim")
    require(claim is not None and claim["delegate_id"] == delegate_id, "仅领取该节点的委托主体可提交", 403)
    require(tool in rc.REVIEW_MENU, f"未获准的审阅工具：{tool}", 422)
    pl = s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"])["body"]
    brief = _review_brief(pl, rb)
    rh = digest({"round_id": round_id, "node": node, "delegate_id": delegate_id, "tool": tool, "reason": reason, "brief": brief})
    dec = dict(
        decision_kind="external_mcp", source="external_delegate", delegate_id=delegate_id,
        selected_tool=tool, reason=str(reason or "")[:160], available=dict(rc.REVIEW_MENU),
        input_brief=brief, receipt_hash=rh, fallback_reason=None, start=now(), end=now(),
    )
    rb["review_submission"] = dict(delegate_id=delegate_id, idempotency_key=key, tool=tool, reason=reason, receipt_hash=rh, at=now())
    rb["review_decision"] = dec
    rb["nodes"]["r4_review"].update(state="selected", decision_kind="external_mcp",
                                    output={"selected_tool": tool, "source": "external_delegate", "receipt_hash": rh})
    rb["updated_at"] = now()
    _save_round(s, round_id, rb, rec["id"])
    rc.append_event(s, round_id, "review_selected", node, f"外部受托客户端已选择协作审阅：{tool}（待宿主执行）")
    return dict(status="selected_pending_host_exec", round_id=round_id, node=node, tool=tool, receipt_hash=rh)


def _extract_verified_sample_evidence(ledger, s, round_body, plan_body, r3_detail):
    """Extract ACTUAL final estimation sample key evidence from the bound immutable R2 run.

    Never widens permissions, never re-estimates, never returns raw keys to callers outside compare logic.
    """
    r2_run_id = (round_body or {}).get("r2_run_id")
    if not r2_run_id:
        return dict(available=False, reason="轮次缺少绑定的 R2 运行记录")
    r3_plan = (r3_detail or {}).get("plan") or {}
    card = r3_plan.get("summary_card") or (plan_body or {}).get("r3_summary_card") or {}
    mk = (plan_body or {}).get("method_kind") or r3_plan.get("method_kind")
    try:
        r2_detail = r3_coord._load_r2_detail_internal(ledger, s.owner, r2_run_id)
    except Exception:
        return dict(available=False, reason="无法读取该轮绑定的 R2 执行回执")
    r2_plan = r2_detail.get("plan") or {}
    r2_results = r2_detail.get("results") or {}
    r2_state = r2_detail.get("state") or {}
    if r2_state.get("phase") != "complete":
        return dict(available=False, reason="关联的 R2 运行尚未完成或未通过核验")

    if mk == "sen":
        py_r = r2_results.get("Python") or {}
        py_pl = py_r.get("payload")
        if not isinstance(py_pl, dict):
            return dict(available=False, reason="Sen 运行缺少 Python 结构化回执")
        keys = py_pl.get("valid_keys")
        sha_val = py_pl.get("sample_sha256")
        kf = py_pl.get("key_fields") or card.get("key_fields") or []
        cb = (r2_plan.get("check_binding") or {})
        kt = cb.get("key_types") or card.get("key_types")
        if not isinstance(keys, list) or not isinstance(sha_val, str) or len(kf) != 2:
            return dict(available=False, reason="Sen 回执缺少 valid_keys、sample_sha256 或二元主键定义")
        if py_pl.get("valid_obs") != len(keys) or digest(keys) != sha_val:
            return dict(available=False, reason="Sen 样本键数量或 sample_sha256 与回执不一致")
        return dict(
            available=True,
            source="r2_verified_sen_valid_keys",
            method_kind="sen",
            key_fields=list(kf),
            key_types=list(kt) if isinstance(kt, list) else None,
            keys=keys,
            n=len(keys),
            sample_sha256=sha_val,
        )

    if mk == "twfe":
        st_r = r2_results.get("Stata") or {}
        py_r = r2_results.get("Python") or {}
        st_pl = st_r.get("payload")
        py_pl = py_r.get("payload")
        if not isinstance(st_pl, dict) or not isinstance(py_pl, dict):
            return dict(available=False, reason="TWFE 运行缺少 Stata 或 Python 结构化回执")
        st_keys = st_pl.get("keys")
        py_keys = py_pl.get("keys")
        st_sha = st_pl.get("sample_sha256")
        py_sha = py_pl.get("sample_sha256")
        tw_spec = r2_plan.get("asset_twfe") or {}
        kf = tw_spec.get("key_fields") or card.get("key_fields") or []
        kt = tw_spec.get("key_types") or card.get("key_types")
        if (
            not isinstance(st_keys, list)
            or not isinstance(py_keys, list)
            or not isinstance(st_sha, str)
            or not isinstance(py_sha, str)
            or len(kf) != 2
        ):
            return dict(available=False, reason="TWFE 双引擎回执缺少完整最终样本键或摘要")
        if digest(st_keys) != st_sha or digest(py_keys) != py_sha or st_keys != py_keys or st_sha != py_sha:
            return dict(available=False, reason="TWFE Stata 与 Python 最终样本键或摘要不一致")
        if len(st_keys) != st_pl.get("N") or len({k[0] for k in st_keys}) != st_pl.get("G"):
            return dict(available=False, reason="TWFE 样本键与 N/G 元数据不一致")
        return dict(
            available=True,
            source="r2_verified_twfe_dual_engine_keys",
            method_kind="twfe",
            key_fields=list(kf),
            key_types=list(kt) if isinstance(kt, list) else None,
            keys=st_keys,
            n=len(st_keys),
            g=st_pl.get("G"),
            sample_sha256=st_sha,
        )
    return dict(available=False, reason=f"暂不支持该方法（{mk}）的最终样本键提取")


def _load_r3_bundle(s, round_body):
    if not round_body.get("r3_task_id"):
        return None
    t_rec = s.latest(r3c.TASK_KIND, round_body["r3_task_id"])
    if not t_rec:
        return None
    tb = r3c.redact_task_for_default_api(t_rec["body"])
    pl = s.latest(r3c.PLAN_KIND, tb["plan_id"])["body"]
    rep = s.latest(r3c.REPORT_KIND, tb["report_id"])["body"] if tb.get("report_id") else None
    return dict(task=tb, plan=pl, report=rep)


def _compute_parent_comparison(ledger, s, plan_body, round_body, r3_detail):
    pid = plan_body.get("parent_round_id")
    if not pid:
        return None
    p_rec = s.latest(rc.ROUND_KIND, pid)
    if not p_rec:
        return None
    p_body = p_rec["body"]
    if p_body.get("project_id") != round_body.get("project_id") or p_body.get("detached"):
        return None
    p_plan = s.latest(rc.ROUND_PLAN_KIND, p_body["plan_id"])["body"]
    p_r3_detail = _load_r3_bundle(s, p_body)
    lf = r4_compare._round_spec_facts(p_body, p_plan, p_r3_detail)
    rf = r4_compare._round_spec_facts(round_body, plan_body, r3_detail)

    # 1) Authoritative final estimation sample key comparison (from bound verified R2 receipts!)
    l_ev = _extract_verified_sample_evidence(ledger, s, p_body, p_plan, p_r3_detail)
    r_ev = _extract_verified_sample_evidence(ledger, s, round_body, plan_body, r3_detail)
    est_diff = r4_compare.summarize_estimation_sample_diff(l_ev, r_ev)

    # 2) Separate reference-only raw authorized table diff strictly on EACH round's OWN bound grant!
    table_diff = None
    l_asset = ((p_r3_detail or {}).get("plan") or {}).get("r2_request", {}).get("asset") or {}
    r_asset = ((r3_detail or {}).get("plan") or {}).get("r2_request", {}).get("asset") or {}
    if (
        lf.get("method_kind") == "sen"
        and rf.get("method_kind") == "sen"
        and l_asset.get("grant_id") and r_asset.get("grant_id")
        and l_asset.get("session_id") and r_asset.get("session_id")
        and l_asset.get("snapshot_id") and r_asset.get("snapshot_id")
        and lf.get("exposure") == rf.get("exposure")
        and lf.get("outcome") == rf.get("outcome")
    ):
        try:
            lm = r_assets.materialize_asset_grant(ledger, s, s.actor, dict(
                session_id=l_asset["session_id"], grant_id=l_asset["grant_id"], snapshot_id=l_asset["snapshot_id"],
            ))
            rm = r_assets.materialize_asset_grant(ledger, s, s.actor, dict(
                session_id=r_asset["session_id"], grant_id=r_asset["grant_id"], snapshot_id=r_asset["snapshot_id"],
            ))
            if list(lm.get("key_fields") or []) == list(rm.get("key_fields") or []):
                table_diff = r4_compare.summarize_table_diff(
                    lm["payload_bytes"], rm["payload_bytes"], list(lm["key_fields"]),
                    [rf["exposure"], rf["outcome"]],
                )
        except Exception:
            table_diff = dict(available=False, scope="raw_authorized_table", reason="原绑定授权已不可读，未比对原始授权表")
    return r4_compare.compute_comparison(lf, rf, table_diff=table_diff, estimation_sample_diff=est_diff)


def compare_two_rounds(ledger, s, left_round_id, right_round_id):
    """Strictly read-only same-project comparison preserving exact (left -> right) direction."""
    r_left = s.latest(rc.ROUND_KIND, left_round_id)
    r_right = s.latest(rc.ROUND_KIND, right_round_id)
    require(r_left is not None and not r_left["body"].get("detached"), "未找到左侧轮次或已撤回", 404)
    require(r_right is not None and not r_right["body"].get("detached"), "未找到右侧轮次或已撤回", 404)
    require(r_left["body"].get("project_id") == r_right["body"].get("project_id"), "禁止跨项目隐式比较轮次", 403)
    pl_right = s.latest(rc.ROUND_PLAN_KIND, r_right["body"]["plan_id"])["body"]
    r3_detail_r = _load_r3_bundle(s, r_right["body"])
    fake_plan = dict(pl_right, parent_round_id=left_round_id)
    return _compute_parent_comparison(ledger, s, fake_plan, r_right["body"], r3_detail_r)


def _recover_inflight(ledger, who, round_id):
    with ledger.connection(write=True) as sql:
        s = Records(sql, actor_for(sql, who))
        stuck = [a for a in rc.list_attempts(sql, who, round_id) if a["state"] == "reserved"]
        if not stuck:
            return False
        for a in stuck:
            rc.finish_attempt(s, a["id"], state="unknown", error="进程中断时状态未知，禁止盲目重发，待人工对账")
        rec = s.latest(rc.ROUND_KIND, round_id)
        if rec and rec["body"]["phase"] == "active":
            rb = dict(rec["body"], phase="needs_reconcile", terminal_reason="inflight_attempt_unknown", updated_at=now())
            prev_s = dict(rb.get("summary") or {})
            prev_s.update(review_status="unknown", overall_complete=False,
                          headline_reason=f"检测到 {len(stuck)} 个中断时状态未知的 R4 调用，等待对账（未重发）")
            rb["summary"] = prev_s
            _save_round(s, round_id, rb, rec["id"])
            rc.append_event(s, round_id, "needs_reconcile", "root", prev_s["headline_reason"])
        return True


def step_round(ledger, who, round_id, stop):
    from .intent63 import locked
    with ledger.connection() as sql:
        s = Records(sql, actor_for(sql, who))
        if locked(s):return
        rec = s.latest(rc.ROUND_KIND, round_id)
        if not rec or rec["body"]["phase"] != "active":
            return
        rb = dict(rec["body"])
        plan_body = s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"])["body"]

    # 1) Expiry precedence
    if rb["budget"]["expires_at"] <= now():
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(rc.ROUND_KIND, round_id)
            if rec and rec["body"]["phase"] == "active":
                if rec["body"].get("r3_task_id"):
                    try:
                        r3_coord.control_task(s, rec["body"]["r3_task_id"], "cancel", "R4 授权过期")
                    except Problem:
                        pass
                rb2 = dict(rec["body"], phase="expired", paused=False, terminal_reason="grant_expired", updated_at=now(),
                           summary=dict(reportable=False, quarantined=True, main_status="expired", aux_status="skipped",
                                        review_status="skipped", overall_complete=False, headline_reason="轮次授权已过期"))
                _save_round(s, round_id, rb2, rec["id"])
                rc.append_event(s, round_id, "expired", "root", "轮次授权已过期，已停止")
        return

    # 2) Frozen digest drift check
    drifts = _check_frozen_digests(plan_body)
    if drifts:
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(rc.ROUND_KIND, round_id)
            if rec and rec["body"]["phase"] == "active":
                if rec["body"].get("r3_task_id"):
                    try:
                        r3_coord.control_task(s, rec["body"]["r3_task_id"], "cancel", "冻结程序变化")
                    except Problem:
                        pass
                rb2 = dict(rec["body"], phase="stopped_drift", paused=False, terminal_reason="frozen_lock_drift",
                           updated_at=now(), summary=dict(reportable=False, quarantined=True, main_status="stopped_drift",
                           aux_status="skipped", review_status="skipped", overall_complete=False,
                           headline_reason=f"检测到冻结程序变化（{', '.join(sorted(drifts))}），已停止"))
                _save_round(s, round_id, rb2, rec["id"])
                rc.append_event(s, round_id, "drift_stopped", "root", rb2["summary"]["headline_reason"])
        return

    if rb.get("paused"):
        return

    try:
        # Stage 1: TWO parallel independent read-only collaborative checks (R2 strictly HELD with 0 attempts!)
        if rb["nodes"]["r4_data_sample_check"]["state"] == "waiting" and rb["nodes"]["r4_lit_method_check"]["state"] == "waiting":
            d_res, l_res = _run_parallel_r4_checks(ledger, who, plan_body)
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.ROUND_KIND, round_id)
                if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                    return
                rb2 = dict(rec["body"])
                rb2["nodes"]["r4_data_sample_check"].update(d_res, decision_kind="r4_agent", attempts=1)
                rb2["nodes"]["r4_lit_method_check"].update(l_res, decision_kind="r4_agent", attempts=1)
                if d_res["state"] != "done" or l_res["state"] != "done":
                    if rb2.get("r3_task_id"):
                        try:
                            r3_coord.control_task(s, rb2["r3_task_id"], "cancel", "R4 并行核对未通过")
                        except Problem:
                            pass
                    err_msg = d_res.get("safe_error") or l_res.get("safe_error") or "R4 并行核对未通过"
                    rb2.update(phase="failed", terminal_reason="r4_preflight_failed", updated_at=now(),
                               summary=dict(reportable=False, quarantined=True, main_status="failed",
                                            aux_status="skipped", review_status="skipped", overall_complete=False,
                                            headline_reason=err_msg))
                    _save_round(s, round_id, rb2, rec["id"])
                    rc.append_event(s, round_id, "r4_preflight_failed", "r4_data_sample_check", err_msg)
                    return
                rb2["updated_at"] = now()
                _save_round(s, round_id, rb2, rec["id"])
                rc.append_event(
                    s, round_id, "r4_parallel_checks_done", "r4_join_release",
                    f"R4 并行核对完成（线程 {d_res['thread_id']} / {l_res['thread_id']}）",
                    payload={"data_start": d_res["start"], "data_end": d_res["end"],
                             "lit_start": l_res["start"], "lit_end": l_res["end"],
                             "data_thread": d_res["thread_id"], "lit_thread": l_res["thread_id"]},
                )
            return

        # Stage 2: Join & single resume of the unique bound R3 task!
        if rb["nodes"]["r4_join_release"]["state"] == "waiting":
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.ROUND_KIND, round_id)
                if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                    return
                rb2 = dict(rec["body"])
                ts = now()
                r3_coord.control_task(s, rb2["r3_task_id"], "resume", "R4 并行核对已汇合，放行 R3 唯一执行")
                rb2["nodes"]["r4_join_release"].update(state="done", decision_kind="rule", start=ts, end=ts, attempts=1,
                                                       output={"released_r3_task_id": rb2["r3_task_id"]})
                rb2["nodes"]["r3_execute"].update(state="running", decision_kind="r3_engine", start=ts, attempts=1)
                rb2["updated_at"] = ts
                _save_round(s, round_id, rb2, rec["id"])
                rc.append_event(s, round_id, "r3_resumed", "r4_join_release", f"已放行唯一绑定 R3 任务（{rb2['r3_task_id'][:8]}）")
            return

        # Stage 3: Wait for single bound R3 task to reach terminal/needs_reconcile phase (zero re-execution!)
        if rb["nodes"]["r3_execute"]["state"] != "done":
            with ledger.connection() as sql:
                s = Records(sql, actor_for(sql, who))
                r3_t = s.latest(r3c.TASK_KIND, rb["r3_task_id"])
                r3_tb = r3c.redact_task_for_default_api(r3_t["body"]) if r3_t else None
                r3_pl = s.latest(r3c.PLAN_KIND, r3_tb["plan_id"])["body"] if r3_tb else None
                r3_rep = s.latest(r3c.REPORT_KIND, r3_tb["report_id"])["body"] if (r3_tb and r3_tb.get("report_id")) else None
            if not r3_tb or r3_tb["phase"] == "active":
                return
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.ROUND_KIND, round_id)
                if not rec or rec["body"]["phase"] != "active":
                    return
                rb2 = dict(rec["body"])
                summ = dict(r3_tb.get("summary") or {})
                summ["snapshot_version"] = (r3_pl or {}).get("summary_card", {}).get("snapshot_version")
                summ["dataset_name"] = (r3_pl or {}).get("summary_card", {}).get("dataset_name")
                summ.setdefault("review_status", "pending")
                rb2["summary"] = summ
                rb2["r3_report_id"] = r3_tb.get("report_id")
                rb2["r3_report_sha256"] = (r3_rep or {}).get("report_sha256")
                r3_ok = r3_tb["phase"] in ("complete", "complete_with_warnings") and bool(summ.get("reportable"))
                rb2["nodes"]["r3_execute"].update(
                    state="done" if r3_ok else "failed",
                    end=now(),
                    output={"r3_phase": r3_tb["phase"], "main_status": summ.get("main_status"),
                            "aux_status": summ.get("aux_status"), "r3_report_sha256": rb2["r3_report_sha256"]},
                    safe_error="" if r3_ok else (summ.get("headline_reason") or r3_tb["phase"]),
                )
                if r3_tb["phase"] == "needs_reconcile":
                    rb2["phase"] = "needs_reconcile"
                    rb2["terminal_reason"] = "r3_needs_reconcile"
                    _save_round(s, round_id, rb2, rec["id"])
                    rc.append_event(s, round_id, "r3_needs_reconcile", "r3_execute", "底层 R3 待对账（主结果按原状态保留）")
                    return
                if not r3_ok:
                    rb2["nodes"]["r4_review"]["state"] = "skipped"
                    rb2["nodes"]["r4_compare_archive"].update(state="done", start=now(), end=now(), attempts=1)
                    rb2["phase"] = r3_tb["phase"] if r3_tb["phase"] in rc.TERMINAL_PHASES else "failed"
                    rb2["terminal_reason"] = r3_tb.get("terminal_reason") or "r3_not_reportable"
                    rb2["summary"] = dict(summ, review_status="skipped", overall_complete=False)
                    proj_b = s.latest(rc.PROJECT_KIND, rb2["project_id"])["body"]
                    ev_list = rc.list_events(sql, who, round_id, 0)
                    rb2["report"] = r4_compare.build_r4_report(proj_b, plan_body, rb2, dict(task=r3_tb, plan=r3_pl, report=r3_rep), None, plan_body.get("frozen_refs") or [], ev_list)
                    r4_projects.auto_record_round_memories(s, rb2["project_id"], rb2, rb2.get("r3_report_sha256"))
                    _save_round(s, round_id, rb2, rec["id"])
                    rc.append_event(s, round_id, "r3_finished_nonreportable", "r3_execute", f"R3 终态 {rb2['phase']}（已记录失败诊断经验）")
                    return
                rb2["updated_at"] = now()
                _save_round(s, round_id, rb2, rec["id"])
                rc.append_event(s, round_id, "r3_completed", "r3_execute", f"R3 执行完成（{r3_tb['phase']}）")
            return

        # Load R3 detail + compute parent comparison for Stage 4/5
        with ledger.connection() as sql:
            s = Records(sql, actor_for(sql, who))
            r3_t = s.latest(r3c.TASK_KIND, rb["r3_task_id"])
            r3_tb = r3c.redact_task_for_default_api(r3_t["body"])
            r3_pl = s.latest(r3c.PLAN_KIND, r3_tb["plan_id"])["body"]
            r3_rep = s.latest(r3c.REPORT_KIND, r3_tb["report_id"])["body"] if r3_tb.get("report_id") else None
            r3_detail = dict(task=r3_tb, plan=r3_pl, report=r3_rep)
            comparison = _compute_parent_comparison(ledger, s, plan_body, rb, r3_detail)

        # Stage 4a: Collaborative review SELECTION (builtin / qwen_local / managed / external_mcp / deepseek_sim)
        rv_node = rb["nodes"]["r4_review"]
        if rv_node["state"] in ("waiting_external", "running_external"):
            return
        if rv_node["state"] == "waiting":
            aux_mode = plan_body.get("aux_mode") or "builtin"
            brief = _review_brief(plan_body, rb)
            if aux_mode == "external_mcp":
                with ledger.connection(write=True) as sql:
                    s = Records(sql, actor_for(sql, who))
                    rec = s.latest(rc.ROUND_KIND, round_id)
                    if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                        return
                    rb2 = dict(rec["body"])
                    rb2["nodes"]["r4_review"].update(state="waiting_external", start=now(), decision_kind="external_mcp")
                    rb2["updated_at"] = now()
                    _save_round(s, round_id, rb2, rec["id"])
                    rc.append_event(s, round_id, "review_waiting_external", "r4_review", "等待绑定 R4 委托（MCP/SDK）领取并提交审阅工具")
                return

            brief_dig = digest(brief)
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rec = s.latest(rc.ROUND_KIND, round_id)
                if not rec or rec["body"]["phase"] != "active" or rec["body"].get("paused") or locked(s):
                    return
                rb2 = dict(rec["body"])
                if aux_mode == "qwen_local":
                    if rb2["budget"].get("model_calls_used", 0) >= rb2["budget"].get("model_calls_limit", 0):
                        opts = list(rc.REVIEW_MENU.keys())
                        pick = opts[0] if brief.get("has_parent") else opts[1]
                        dec_fb = dict(decision_kind="rule_fallback", source="rule_fallback", selected_tool=pick,
                                      available=dict(rc.REVIEW_MENU), input_brief=brief, fallback_reason="model_budget_exhausted",
                                      receipt_hash=digest({"selected": pick, "brief": brief, "source": "rule_fallback"}), start=now(), end=now())
                        rb2["review_decision"] = dec_fb
                        rb2["nodes"]["r4_review"].update(state="selected", decision_kind="rule_fallback", start=now(), attempts=1,
                                                         output={"selected_tool": pick, "source": "rule_fallback"})
                        _save_round(s, round_id, rb2, rec["id"])
                        return
                    rb2["budget"]["model_calls_used"] = rb2["budget"].get("model_calls_used", 0) + 1
                att_id, _ = rc.reserve_attempt(
                    s, round_id, "r4_review", f"select:{aux_mode}",
                    attempt_no=1, budget_field="model_calls_used" if aux_mode == "qwen_local" else None,
                    input_digest=brief_dig,
                )
                _save_round(s, round_id, rb2, rec["id"])

            t_s0 = time.monotonic()
            try:
                if aux_mode == "qwen_local":
                    dec = r3_local_model.select_aux_tool(
                        brief, dict(rc.REVIEW_MENU), cancel=stop.is_set,
                        allow_rule_fallback=bool(plan_body.get("allow_rule_fallback", True)),
                    )
                elif aux_mode == "managed":
                    dec = r3_managed_client.run_managed_aux_client(brief, dict(rc.REVIEW_MENU))
                elif aux_mode == "deepseek_sim":
                    ds_res = r4_deepseek.select_constrained_action(brief, dict(rc.REVIEW_MENU), allow_remote=False)
                    # Always offline-disabled by default -> explicit rule fallback labeled clearly!
                    opts = list(rc.REVIEW_MENU.keys())
                    pick = opts[0] if brief.get("has_parent") else opts[1]
                    dec = dict(
                        decision_kind="rule_fallback", source="deepseek_disabled_fallback", selected_tool=pick,
                        available=dict(rc.REVIEW_MENU), input_brief=brief, fallback_reason=ds_res.get("status"),
                        receipt_hash=digest({"selected": pick, "brief": brief, "source": "deepseek_disabled_fallback"}),
                        start=ds_res["start"], end=now(),
                    )
                else:
                    opts = list(rc.REVIEW_MENU.keys())
                    pick = opts[0] if brief.get("has_parent") else opts[1]
                    dec = dict(
                        decision_kind="rule", source="builtin_rule", selected_tool=pick,
                        available=dict(rc.REVIEW_MENU), input_brief=brief, fallback_reason=None,
                        receipt_hash=digest({"selected": pick, "brief": brief, "source": "builtin_rule"}),
                        start=now(), end=now(),
                    )
                sel_ms = round((time.monotonic() - t_s0) * 1000, 1)
                with ledger.connection(write=True) as sql:
                    s = Records(sql, actor_for(sql, who))
                    rc.record_receipt(s, round_id, "r4_review", f"select:{aux_mode}", attempt_id=att_id,
                                      input_digest=brief_dig, output_digest=digest(dec["selected_tool"]),
                                      receipt_hash=dec["receipt_hash"], payload=dec, receipt_type="review_selection")
                    rc.finish_attempt(s, att_id, state="succeeded", output_digest=digest(dec["selected_tool"]),
                                      receipt_hash=dec["receipt_hash"], elapsed_ms=sel_ms)
                    rec = s.latest(rc.ROUND_KIND, round_id)
                    if not rec or rec["body"]["phase"] != "active":
                        return
                    rb2 = dict(rec["body"])
                    rb2["review_decision"] = dec
                    rb2["nodes"]["r4_review"].update(
                        state="selected", decision_kind=dec["decision_kind"], start=dec.get("start") or now(), attempts=1,
                        output={"selected_tool": dec["selected_tool"], "source": dec["source"], "receipt_hash": dec["receipt_hash"]},
                    )
                    rb2["updated_at"] = now()
                    _save_round(s, round_id, rb2, rec["id"])
                    rc.append_event(s, round_id, "review_selected", "r4_review", f"已选择审阅核对：{dec['selected_tool']}（{dec['source']}）")
            except Exception as err:
                with ledger.connection(write=True) as sql:
                    s = Records(sql, actor_for(sql, who))
                    rc.finish_attempt(s, att_id, state="failed", error=str(err))
                    rec = s.latest(rc.ROUND_KIND, round_id)
                    if rec and rec["body"]["phase"] == "active":
                        rb2 = dict(rec["body"])
                        rb2["summary"] = dict(rb2["summary"], review_status="failed")
                        rb2["nodes"]["r4_review"].update(state="failed", end=now(), safe_error=str(err)[:160])
                        _save_round(s, round_id, rb2, rec["id"])
                        rc.append_event(s, round_id, "review_failed", "r4_review", f"协作审阅选择失败：{str(err)[:120]}")
            return

        # Stage 4b: Host execution + receipt persistence of selected collaborative review tool
        if rv_node["state"] == "selected":
            dec = rb.get("review_decision") or {}
            tool_name = dec.get("selected_tool")
            in_dig = digest({"tool": tool_name, "version": "1.0", "round_id": round_id, "r3_task_id": rb.get("r3_task_id")})
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                att_id, _ = rc.reserve_attempt(s, round_id, "r4_review", f"exec:{tool_name}", attempt_no=1, input_digest=in_dig)
            exec_rec = _execute_review_tool(tool_name, plan_body, rb, r3_detail, comparison)
            ok_ex = (exec_rec["status"] == "succeeded")
            with ledger.connection(write=True) as sql:
                s = Records(sql, actor_for(sql, who))
                rc.record_receipt(s, round_id, "r4_review", f"exec:{tool_name}", attempt_id=att_id,
                                  input_digest=in_dig, output_digest=exec_rec["output_digest"],
                                  receipt_hash=exec_rec["receipt_hash"], payload=exec_rec, receipt_type="review_execution")
                rc.finish_attempt(s, att_id, state="succeeded" if ok_ex else "failed",
                                  output_digest=exec_rec["output_digest"], receipt_hash=exec_rec["receipt_hash"],
                                  elapsed_ms=exec_rec["elapsed_ms"])
                rec = s.latest(rc.ROUND_KIND, round_id)
                if not rec or rec["body"]["phase"] != "active":
                    return
                rb2 = dict(rec["body"])
                rb2["review_execution"] = exec_rec
                rb2["summary"] = dict(rb2["summary"], review_decision=dec, review_execution=exec_rec,
                                      review_status="succeeded" if ok_ex else "failed")
                rb2["nodes"]["r4_review"].update(
                    state="done" if ok_ex else "failed", end=exec_rec["end"],
                    output={"tool": tool_name, "verdict": exec_rec["verdict"], "elapsed_ms": exec_rec["elapsed_ms"],
                            "receipt_hash": exec_rec["receipt_hash"]},
                )
                rb2["updated_at"] = now()
                _save_round(s, round_id, rb2, rec["id"])
                rc.append_event(s, round_id, "review_executed", "r4_review", exec_rec["safe_summary"])
            return

        # Stage 5: Cross-round comparison, deterministic report, memory recording & archive!
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(rc.ROUND_KIND, round_id)
            if not rec or rec["body"]["phase"] != "active":
                return
            rb2 = dict(rec["body"])
            proj_b = s.latest(rc.PROJECT_KIND, rb2["project_id"])["body"]
            ev_list = rc.list_events(sql, who, round_id, 0)
            has_warn = (
                bool((rb2.get("summary") or {}).get("warnings"))
                or (rb2.get("summary") or {}).get("aux_status") == "failed"
                or (rb2.get("summary") or {}).get("review_status") == "failed"
            )
            final_phase = "complete_with_warnings" if has_warn else "complete"
            ts = now()
            rb2["comparison"] = comparison
            rb2["summary"] = dict(rb2["summary"], overall_complete=(final_phase == "complete"))
            rb2["phase"] = final_phase
            rb2["nodes"]["r4_compare_archive"].update(
                state="done", decision_kind="archive", start=ts, end=ts, attempts=1,
                output={"comparison_status": comparison["status"] if comparison else "baseline_only"},
            )
            rb2["report"] = r4_compare.build_r4_report(
                proj_b, plan_body, rb2, r3_detail, comparison, plan_body.get("frozen_refs") or [], ev_list,
            )
            r4_projects.auto_record_round_memories(s, rb2["project_id"], rb2, rb2.get("r3_report_sha256"))
            rb2["updated_at"] = ts
            _save_round(s, round_id, rb2, rec["id"])
            rc.append_event(s, round_id, "r4_archived", "r4_compare_archive",
                            f"R4 轮次报告与比较归档完成（{final_phase}）",
                            payload={"report_sha256": rb2["report"]["report_sha256"]})
    except Exception as exc:
        logging.exception("R4 round %s", round_id)
        with ledger.connection(write=True) as sql:
            s = Records(sql, actor_for(sql, who))
            rec = s.latest(rc.ROUND_KIND, round_id)
            if rec and rec["body"]["phase"] == "active":
                rb2 = dict(rec["body"], phase="failed", terminal_reason="r4_coordinator_error", updated_at=now(),
                           summary=dict(reportable=False, quarantined=True, main_status="failed",
                                        aux_status="failed", review_status="failed", overall_complete=False,
                                        headline_reason=f"R4 协调异常（{type(exc).__name__}）：{str(exc)[:120]}"))
                _save_round(s, round_id, rb2, rec["id"])
                rc.append_event(s, round_id, "failed", "root", rb2["summary"]["headline_reason"])


def start(ledger):
    """Background R4 coordinator loop; recovers stuck reserved attempts cleanly instead of blind reruns."""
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
                        (rc.ROUND_KIND,),
                    ).fetchall()
                for who, rid in rows:
                    if stop.is_set():
                        break
                    if rid not in recovered:
                        recovered.add(rid)
                        if _recover_inflight(ledger, who, rid):
                            continue
                    step_round(ledger, who, rid, stop)
            except Exception:
                logging.exception("R4 coordinator loop")

    t = threading.Thread(target=loop, daemon=True)
    t.start()

    def close():
        stop.set()
        t.join(5)

    return close
