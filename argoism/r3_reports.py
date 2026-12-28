"""R3-10 / R3-R1 Group C & D: Deterministic report.md, research.json (with evidence_ref), and evidence-index.json."""
from argoism.core import digest, now
from argoism import r3_contracts as rc


def _ev_entry(idx_list, ev_id, kind, sha256_val, label, *, restricted=False):
    idx_list.append(dict(
        id=ev_id,
        kind=kind,
        sha256=sha256_val,
        label=label,
        restricted=restricted,
    ))
    return ev_id


def build_report(plan_body, task_body, events, *, r2_detail=None):
    """Build deterministic report.md, research.json, and evidence-index.json from verified facts only.

    Strictly separates aux_decision ('已选择') from aux_execution ('已执行').
    Strictly hides ALL invertible LOO batch numbers whenever ANY subset falls below min_disclosure_clusters.
    """
    summary = task_body.get("summary") or {}
    goal = plan_body.get("goal") or {}
    card = plan_body.get("summary_card") or {}
    method_kind = plan_body.get("method_kind")
    reportable = bool(summary.get("reportable")) and not bool(summary.get("quarantined"))
    report_type = "research_report" if reportable else "diagnostic_only"

    ev_index = []
    e_plan = _ev_entry(ev_index, "ev_plan", "r3_plan_v1", digest(plan_body), "冻结 R3 研究计划")
    e_r2_plan = _ev_entry(ev_index, "ev_r2_plan", "r2_plan_digest", plan_body.get("r2_expected"), "冻结 R2 执行预演摘要")
    e_events = _ev_entry(ev_index, "ev_events", "task_event_log", digest(events), f"任务事件日志（{len(events)} 条）")

    r2_plan_obj = (r2_detail or {}).get("plan") or {}
    canon_sha = (r2_plan_obj.get("asset_twfe") or {}).get("canonical_input_sha256")
    e_input = _ev_entry(ev_index, "ev_input", "canonical_input", canon_sha or card.get("view_hash"), "获准规范输入摘要")

    e_st_tbl = e_py_pl = e_skill = e_loo = e_aux = e_aux_exec = None
    if r2_detail and method_kind == "twfe":
        st_r = (r2_detail.get("results") or {}).get("Stata") or {}
        py_r = (r2_detail.get("results") or {}).get("Python") or {}
        sv = ((r2_detail.get("state") or {}).get("summary") or {}).get("skill_verification") or {}
        if st_r.get("receipt"):
            e_st_tbl = _ev_entry(ev_index, "ev_stata_primary", "stata_result", st_r["receipt"], "Stata 18 主估计产物摘要")
        if py_r.get("receipt"):
            e_py_pl = _ev_entry(ev_index, "ev_python_check", "python_result", py_r["receipt"], "Python 独立复算产物摘要")
        if sv.get("source_sha256"):
            e_skill = _ev_entry(ev_index, "ev_skill_rule", "skill_verification", sv["source_sha256"], f"Skill 规则核验（{sv.get('rule_id')}）")
    elif r2_detail and method_kind == "sen":
        py_r = (r2_detail.get("results") or {}).get("Python") or {}
        if py_r.get("receipt"):
            e_py_pl = _ev_entry(ev_index, "ev_sen_python", "python_result", py_r["receipt"], "Sen 受控计算回执摘要")

    raw_loo = summary.get("loo")
    safe_loo = rc.sanitize_loo_summary(raw_loo) if isinstance(raw_loo, dict) else None
    if safe_loo and safe_loo.get("receipt_sha256"):
        e_loo = _ev_entry(
            ev_index, "ev_loo_batch", "loo_sensitivity", safe_loo["receipt_sha256"],
            "逐企业留一诊断批量回执（低簇受限，仅存摘要）" if not safe_loo["disclosure_allowed"] else "逐企业留一诊断批量回执",
            restricted=(not safe_loo["disclosure_allowed"]),
        )
    aux_dec = summary.get("aux_decision")
    if isinstance(aux_dec, dict) and aux_dec.get("receipt_hash"):
        e_aux = _ev_entry(ev_index, "ev_aux_decision", "aux_decision", aux_dec["receipt_hash"], f"辅助工具选择（{aux_dec.get('source')}）")
    aux_err = summary.get("aux_verification_error")
    aux_exec = summary.get("aux_execution") if not aux_err else None
    aux_exec_verified = bool(
        isinstance(aux_exec, dict)
        and aux_exec.get("receipt_hash")
        and aux_exec.get("status") == "succeeded"
        and aux_exec.get("verdict") == "ok"
        and not aux_err
    )
    if aux_exec_verified:
        e_aux_exec = _ev_entry(ev_index, "ev_aux_exec", "aux_execution", aux_exec["receipt_hash"], f"辅助核对实际执行回执（{aux_exec.get('tool')}）")

    metrics = []
    if reportable and method_kind == "twfe":
        core = summary.get("core") or {}
        smp = summary.get("sample") or {}
        metrics.extend([
            dict(key="core_b", label="核心系数 β（Stata 主估计）", value=core.get("b"), evidence_ref=[e_st_tbl or e_plan]),
            dict(key="core_se", label="企业聚类标准误 SE", value=core.get("se"), evidence_ref=[e_st_tbl or e_plan]),
            dict(key="core_p", label="双侧 p 值", value=core.get("p"), evidence_ref=[e_st_tbl or e_plan]),
            dict(key="ci_lower", label="95% 区间下限", value=core.get("lower"), evidence_ref=[e_st_tbl or e_plan]),
            dict(key="ci_upper", label="95% 区间上限", value=core.get("upper"), evidence_ref=[e_st_tbl or e_plan]),
            dict(key="sample_N", label="最终有效样本 N", value=smp.get("N"), evidence_ref=[e_st_tbl or e_input, e_py_pl or e_input]),
            dict(key="sample_G", label="最终企业簇数 G", value=smp.get("G"), evidence_ref=[e_st_tbl or e_input, e_py_pl or e_input]),
            dict(key="max_abs_diff", label="50 项双引擎最大绝对差", value=summary.get("max_abs_diff"), evidence_ref=[x for x in (e_st_tbl, e_py_pl) if x]),
        ])
        if safe_loo and safe_loo["disclosure_allowed"]:
            metrics.extend([
                dict(key="loo_coverage", label="留一覆盖（成功/计划）", value=f"{safe_loo.get('succeeded')}/{safe_loo.get('planned_entities')}", evidence_ref=[e_loo or e_plan]),
                dict(key="loo_max_abs_delta", label="留一最大绝对变化", value=safe_loo.get("max_abs_delta"), evidence_ref=[e_loo or e_plan]),
                dict(key="loo_sign_changes", label="留一符号变化次数", value=safe_loo.get("sign_changes"), evidence_ref=[e_loo or e_plan]),
            ])
    elif reportable and method_kind == "sen":
        smp = summary.get("sample") or {}
        metrics.extend([
            dict(key="sen_slope", label="Sen 斜率（中位数配对斜率）", value=summary.get("sen_slope"), evidence_ref=[e_py_pl or e_plan]),
            dict(key="valid_obs", label="有效观测行数", value=smp.get("valid_obs"), evidence_ref=[e_py_pl or e_input]),
            dict(key="pairs", label="配对总数", value=smp.get("pairs"), evidence_ref=[e_py_pl or e_input]),
        ])
    if reportable and isinstance(aux_exec, dict) and e_aux_exec:
        metrics.append(dict(
            key="aux_exec_verdict",
            label=f"辅助核对执行结论（{aux_exec.get('tool_label') or aux_exec.get('tool')}）",
            value=aux_exec.get("verdict"),
            evidence_ref=[e_aux_exec],
        ))

    roles_trace = []
    for k, n in (task_body.get("nodes") or {}).items():
        roles_trace.append(dict(
            node=k,
            label=(plan_body.get("dag") or {}).get(k, {}).get("label", k),
            role=n.get("role"),
            decision_kind=n.get("decision_kind"),
            state=n.get("state"),
            start=n.get("start"),
            end=n.get("end"),
            attempts=n.get("attempts", 0),
        ))

    lines = [
        f"# {'研究报告' if reportable else '诊断记录（未通过核验）'} · {goal.get('raw_goal') or ''}",
        "",
        f"- **报告类型**：`{report_type}`（未经人工正式接纳）",
        f"- **计划（修订 R{plan_body.get('revision', 1)}）/ 任务 / R2 运行**：`{task_body['plan_id']}` / `{task_body['id']}` / `{task_body.get('r2_run_id') or '—'}`",
        f"- **数据版本与授权**：{card.get('dataset_name')} V{card.get('snapshot_version')}（只算不取，本机 `local`，快照摘要 `{str(card.get('view_hash') or '')[:16]}…`）",
        f"- **方法与来源**：{card.get('method_name')}（主引擎：{card.get('primary_engine')}；复算：{card.get('replication_engine') or '无'}；Y：`{card.get('outcome_source')}`；X：`{card.get('exposure_source')}`）",
        f"- **识别边界**：{card.get('identification_boundary')}",
        f"- **状态区分**：主结果 `{summary.get('main_status') or ('verified' if reportable else 'quarantined')}` · 辅助核对 `{summary.get('aux_status') or 'none'}`",
        "",
    ]
    if reportable and method_kind == "twfe":
        core = summary.get("core") or {}
        smp = summary.get("sample") or {}
        lines.extend([
            "## 主结果（Stata 18 主估计）",
            "",
            f"- 核心系数 β：`{core.get('b')}`（证据：`{e_st_tbl}`）",
            f"- 企业聚类 SE：`{core.get('se')}` · 双侧 p：`{core.get('p')}`（{summary.get('direction')} · {summary.get('significance')}）",
            f"- 95% 置信区间：`[{core.get('lower')}, {core.get('upper')}]`",
            f"- 样本：授权 {smp.get('raw_rows')} 行 → 完整 {smp.get('complete')} 行 → 单例轮次 {smp.get('rounds')} → 最终 **N={smp.get('N')} / G={smp.get('G')}**（基期 {smp.get('base')}）",
            f"- 独立复算：Python 50 项核对一致，最大绝对差 `{summary.get('max_abs_diff')}`（容差 `1e-8 + 1e-6 × max`）；Skill 核验：`{summary.get('skill_status')}`；Lean 证明：`未运行`。",
            "",
        ])
        if summary.get("significance_disagreement") and summary.get("significance_note"):
            lines.extend([f"> 提示：{summary['significance_note']}", ""])
        if safe_loo:
            lines.extend(["## 逐企业留一敏感性检查（预登记辅助诊断）", ""])
            lines.append(f"- 算法：`{safe_loo.get('algorithm')}` · 状态：`{safe_loo.get('status')}` · 覆盖：**{safe_loo.get('succeeded')}/{safe_loo.get('planned_entities')}**（失败 {safe_loo.get('failed')} · 受限 {safe_loo.get('restricted_count')}）")
            if safe_loo["disclosure_allowed"]:
                lines.append(f"- 估计范围：`[{safe_loo.get('min_b')}, {safe_loo.get('max_b')}]` · 相对主系数最大绝对变化：`{safe_loo.get('max_abs_delta')}` · 符号变化次数：`{safe_loo.get('sign_changes')}`")
            else:
                lines.append(f"- **披露受限**：{safe_loo.get('disclosure_reason')}（已默认隐藏范围、最大变化量、符号变化计数及派生图；主估计结果独立保留。）")
            lines.extend([f"- 限制说明：{safe_loo.get('note')}", ""])
    elif reportable and method_kind == "sen":
        smp = summary.get("sample") or {}
        lines.extend([
            "## 主结果（受控单变量 Sen 斜率）",
            "",
            f"- Sen 斜率：`{summary.get('sen_slope')}`（不构建参数置信区间，不构成回归或因果推断）",
            f"- 有效观测：`{smp.get('valid_obs')}` 行 · 配对数：`{smp.get('pairs')}` 对 · 筛选：`{card.get('sample_filter') or '无附加筛选'}`",
            "",
        ])
    else:
        lines.extend([
            "## 异常与隔离诊断",
            "",
            f"- 终态：`{task_body.get('phase')}`（原因：`{task_body.get('terminal_reason') or summary.get('headline_reason')}`）",
            f"- 本记录**不包含可报告合并估计或成功结论**，原始异常证据已按权限留存。",
            "",
        ])

    if isinstance(aux_dec, dict) or isinstance(aux_exec, dict) or aux_err:
        lines.extend(["## 决策角色与辅助核对执行闭环", ""])
        if isinstance(aux_dec, dict):
            lines.append(f"- **已选择**：`{aux_dec.get('decision_kind')}` · 来源：`{aux_dec.get('source')}` · 工具：`{aux_dec.get('selected_tool')}`（选择回执：`{str(aux_dec.get('receipt_hash') or '')[:16]}…`）")
            if aux_dec.get("fallback_reason"):
                lines.append(f"- 规则接管原因：{aux_dec['fallback_reason']}")
        if aux_err:
            lines.append(f"- **辅助核对回执核验失败**：{aux_err}（未写入有效证据索引，主结果已独立核验保留）")
        elif isinstance(aux_exec, dict):
            lines.append(f"- **实际执行**：工具 `{aux_exec.get('tool')}` v{aux_exec.get('tool_version')} · 状态：`{aux_exec.get('status')}` · 结论：`{aux_exec.get('verdict')}` · 耗时 `{aux_exec.get('elapsed_ms')}ms`（执行回执：`{str(aux_exec.get('receipt_hash') or '')[:16]}…`）")
            if aux_exec.get("safe_summary"):
                lines.append(f"- 核对摘要：{aux_exec['safe_summary']}")
        lines.append("")

    lines.extend([
        "## 局限与声明",
        "",
        "- 仅使用本机隔离虚构 A0 数据；保留负向、零与不显著结果，不以显著性筛选模型。",
        "- 本报告由确定性程序依据校验通过的产物生成，不代表人工正式接纳或因果证明。",
    ])
    report_md = "\n".join(lines) + "\n"

    research_json = dict(
        schema="report.v1",
        report_type=report_type,
        generated_at=now(),
        task_id=task_body["id"],
        plan_id=task_body["plan_id"],
        plan_revision=plan_body.get("revision", 1),
        parent_plan_id=plan_body.get("parent_plan_id"),
        r2_run_id=task_body.get("r2_run_id"),
        method_kind=method_kind,
        phase=task_body.get("phase"),
        reportable=reportable,
        quarantined=bool(summary.get("quarantined")),
        main_status=summary.get("main_status"),
        aux_status=summary.get("aux_status"),
        overall_complete=bool(summary.get("overall_complete")) if "overall_complete" in summary else (task_body.get("phase") == "complete"),
        needs_reconcile=bool(summary.get("needs_reconcile")),
        accepted=False,
        goal=goal,
        source=dict(
            dataset_name=card.get("dataset_name"),
            snapshot_version=card.get("snapshot_version"),
            view_hash=card.get("view_hash"),
            outcome_source=card.get("outcome_source"),
            exposure_source=card.get("exposure_source"),
            key_filters=card.get("key_filters") or [],
            sample_filter=card.get("sample_filter"),
        ),
        metrics=metrics,
        sample=summary.get("sample"),
        loo=safe_loo,
        aux_decision=aux_dec,
        aux_execution=aux_exec if aux_exec_verified else None,
        aux_verification_error=aux_err,
        roles_trace=roles_trace,
        budget=task_body.get("budget"),
        warnings=summary.get("warnings") or [],
        headline_reason=summary.get("headline_reason"),
    )
    evidence_index = dict(
        schema="evidence_index.v1",
        task_id=task_body["id"],
        plan_id=task_body["plan_id"],
        r2_run_id=task_body.get("r2_run_id"),
        entries=ev_index,
    )
    return dict(
        report_type=report_type,
        report_md=report_md,
        research_json=research_json,
        evidence_index=evidence_index,
        report_sha256=digest(research_json),
    )


def sanitize_report_for_delegate(report_body):
    """Strip restricted fields from report for Delegate view."""
    rj = report_body["research_json"]
    safe_loo = rc.sanitize_loo_summary(rj.get("loo")) if isinstance(rj.get("loo"), dict) else None
    safe_rj = dict(
        schema=rj["schema"],
        report_type=rj["report_type"],
        task_id=rj["task_id"],
        plan_id=rj["plan_id"],
        method_kind=rj["method_kind"],
        phase=rj["phase"],
        reportable=rj["reportable"],
        quarantined=rj["quarantined"],
        main_status=rj.get("main_status"),
        aux_status=rj.get("aux_status"),
        overall_complete=bool(rj.get("overall_complete")),
        needs_reconcile=bool(rj.get("needs_reconcile")),
        accepted=False,
        metrics=rj["metrics"] if rj["reportable"] else [],
        sample=rj["sample"] if rj["reportable"] else None,
        loo=safe_loo,
        aux_execution=(
            {k: rj["aux_execution"].get(k) for k in ("tool", "tool_version", "status", "verdict", "elapsed_ms", "receipt_hash", "evidence_id", "safe_summary")}
            if isinstance(rj.get("aux_execution"), dict) else None
        ),
        aux_verification_error=rj.get("aux_verification_error"),
        headline_reason=rj.get("headline_reason"),
    )
    return dict(
        report_type=report_body["report_type"],
        research_json=safe_rj,
        evidence_index=report_body["evidence_index"],
    )
