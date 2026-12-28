"""R4-05 / R4-06: Reuse-aware intent parser, exact read-only target resolver, conflict checks & diff plan builder.

Every explicit constraint, filter, negation, variable override, version, and structured input is preserved and
verified against R3's own constraint parser and the actual executable R3/R2 plan BEFORE issuing any approvable digest.
Read-only view_only / compare_only requests NEVER fall through to execution or guess across missing/ambiguous targets.
"""
import re

from argoism.core import digest
from argoism import (
    r3_contracts as r3c,
    r3_goals,
    r4_contracts as rc,
    r4_projects,
    research_assets as r_assets,
    research_checks,
    research_flow,
)
from argoism.study_service import require

_ORDERED_REF_RE = re.compile(
    r"(?<![A-Za-z0-9])([RV])([1-9][0-9]*)(?![0-9])"
    r"|版本\s*([1-9][0-9]*)(?![0-9])"
    r"|(?<![A-Za-z0-9-])([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?![A-Za-z0-9-])",
    re.IGNORECASE,
)
_REUSE_RE = re.compile(
    r"沿用|继续上次|继续上轮|基于\s*R[1-9][0-9]*|基于上次|基于上轮|复用|同上|"
    r"上次.{0,6}(?:口径|方法|规格|设定|分析)|之前.{0,4}(?:Sen|TWFE|口径|分析)",
    re.IGNORECASE,
)
_VIEW_ONLY_RE = re.compile(r"仅查看|只查看|查看原报告|看原报告|回看|仅看原报告|只看原报告", re.IGNORECASE)
_COMPARE_ONLY_RE = re.compile(r"仅比较|只比较|对比已有|比较已有|仅对比|只对比", re.IGNORECASE)
_SWAP_XY_RE = re.compile(
    r"把\s*X\s*(?:和|与)\s*Y\s*(?:互换|对调)|X\s*(?:和|与)\s*Y\s*(?:互换|对调)|"
    r"互换\s*X\s*(?:和|与)\s*Y|交换\s*(?:自变量|解释变量|X)\s*(?:和|与)\s*(?:因变量|Y)|对调",
    re.IGNORECASE,
)
_EXPLAIN_CHANGE_RE = re.compile(
    r"解释(?:一下)?(?:结果|估计|斜率|系数)?为什么(?:发生)?变化|说明(?:结果)?(?:为什么)?变化|解释(?:跨版本|前后)?差异",
    re.IGNORECASE,
)
_META_REUSE_STRIP_RE = re.compile(
    r"(?:沿用|复用|继续)(?:上次|上轮|之前)?(?:的)?(?:研究)?(?:口径|方法|规格|设定|分析)?|"
    r"基于\s*R[1-9][0-9]*|基于(?:上次|上轮)(?:的)?(?:研究)?(?:口径|方法|规格|设定|结果)?|同上",
    re.IGNORECASE,
)
_META_VER_STRIP_RE = re.compile(
    r"(?:改用|换用|换成|切换到|切换为|使用|用)\s*(?:V[1-9][0-9]*|版本\s*[1-9][0-9]*)(?![0-9])",
    re.IGNORECASE,
)
_META_BARE_VER_RE = re.compile(r"(?<![A-Za-z0-9])V[1-9][0-9]*(?![0-9])|版本\s*[1-9][0-9]*(?![0-9])", re.IGNORECASE)
_META_FILLER_RE = re.compile(r"[\s,，。；;、：:（）()]+|^(?:并且|并|且|同时|然后|以及|和|把|将|请)+|(?:请|吗|呢)+$")
_OPT_EMPTY_STR_KEYS = ("outcome", "exposure", "project", "asset_hint", "sample_filter", "method_id", "cluster", "sensitivity")


def _clean_opt_str(val):
    if not isinstance(val, str):
        return None
    s = val.strip()
    return s or None


def _fmt_filter_num(val):
    f = float(val)
    return str(int(f)) if f.is_integer() else str(f)


def _canonicalize_filters(raw_list):
    """Canonicalize & deduplicate filter expressions; NEVER drop malformed expressions."""
    canon_list = []
    canon_keys = []
    seen = set()
    for item in raw_list or []:
        if not isinstance(item, str):
            continue
        expr = item.strip()
        if not expr:
            continue
        spec, err = research_checks.parse_sample_filter(expr)
        if spec and not err:
            key = ("parsed", spec["column"], spec["op"], float(spec["value"]))
            norm_str = f"{spec['column']} {spec['op']} {_fmt_filter_num(spec['value'])}"
        else:
            key = ("raw", re.sub(r"\s+", " ", expr))
            norm_str = expr
        if key not in seen:
            seen.add(key)
            canon_keys.append(key)
            canon_list.append(norm_str)
    return canon_list, set(canon_keys)


def _normalize_structured_defaults(raw_st):
    """Treat null, empty/whitespace string, [], and {} consistently as UNSPECIFIED (never silent clear)."""
    norm = {}
    empty_ignored = []
    for k, v in (raw_st or {}).items():
        if v is None:
            empty_ignored.append(k)
            continue
        if k in _OPT_EMPTY_STR_KEYS:
            cleaned = _clean_opt_str(v)
            if cleaned is None:
                empty_ignored.append(k)
                continue
            norm[k] = cleaned
        elif k in ("sample_filters", "fixed_effects"):
            cleaned_list = [x.strip() for x in v if isinstance(x, str) and x.strip()]
            if not cleaned_list:
                empty_ignored.append(k)
                continue
            norm[k] = cleaned_list
        elif k == "field_mapping":
            if not v:
                empty_ignored.append(k)
                continue
            norm[k] = dict(v)
        else:
            # Includes method_kind (non-None invalid "" stays present to be rejected!), dataset_version, method_version
            norm[k] = v
    raw_flt_items = []
    if norm.get("sample_filter"):
        raw_flt_items.append(norm["sample_filter"])
    if norm.get("sample_filters"):
        raw_flt_items.extend(norm["sample_filters"])
    st_filters, st_filter_keys = _canonicalize_filters(raw_flt_items)
    if st_filters:
        if len(st_filters) == 1:
            norm["sample_filter"] = st_filters[0]
            norm.pop("sample_filters", None)
        else:
            norm.pop("sample_filter", None)
            norm["sample_filters"] = st_filters
    else:
        norm.pop("sample_filter", None)
        norm.pop("sample_filters", None)
    return norm, st_filters, st_filter_keys, sorted(set(empty_ignored))


def _distinct_spec_signature(cand):
    return (
        cand.get("method_kind"),
        cand.get("exposure"),
        cand.get("outcome"),
        cand.get("sample_filter") or "",
    )


def _find_grant_created_at(sql, grant_id):
    row = sql.execute("SELECT created_at FROM data_grants WHERE id=?", (grant_id,)).fetchone()
    return row[0] if row else None


def _round_opt(cand, *, key_name="parent_round_id"):
    return {
        key_name: cand["round_id"],
        "round_id": cand["round_id"],
        "round_no": cand["round_no"],
        "phase": cand.get("phase"),
        "method_kind": cand.get("method_kind"),
        "exposure": cand.get("exposure"),
        "outcome": cand.get("outcome"),
        "sample_filter": cand.get("sample_filter") or "",
        "snapshot_version": cand.get("snapshot_version"),
        "dataset_name": cand.get("dataset_name"),
        "goal": cand.get("goal") or "",
    }


def _extract_ordered_refs(norm_text):
    """Unified ordered ref extractor: ('round', int) | ('version', int) | ('uuid', str).

    Supports R<n>, V<n>, Chinese 版本<n> / 版本 <n>, and round UUIDs in exact input order
    without touching plain data numbers (e.g., 2020) or variable names.
    """
    refs = []
    for m in _ORDERED_REF_RE.finditer(norm_text):
        if m.group(1):
            kind = "round" if m.group(1).upper() == "R" else "version"
            refs.append((kind, int(m.group(2))))
        elif m.group(3):
            refs.append(("version", int(m.group(3))))
        elif m.group(4):
            refs.append(("uuid", m.group(4).lower()))
    return refs


def _resolve_single_ref(ref, round_cands, *, require_verified=False):
    """Strictly resolve one explicit reference inside this project. Never falls back to another round."""
    kind, val = ref
    if kind == "round":
        matches = [c for c in round_cands if c.get("round_no") == val]
        label = f"R{val}"
    elif kind == "version":
        matches = [c for c in round_cands if c.get("snapshot_version") == val]
        label = f"V{val}"
    else:
        matches = [c for c in round_cands if str(c.get("round_id") or "").lower() == val]
        label = val[:8]

    if not matches:
        return None, "missing", label, []
    if require_verified:
        ver_matches = [c for c in matches if c.get("reportable") and c.get("main_status") == "verified"]
        if not ver_matches:
            return None, "unverified", label, matches
        matches = ver_matches
    if len(matches) == 1:
        return matches[0], "ok", label, matches
    # Same version pointing to multiple distinct reports (or multiple round IDs) MUST clarify!
    distinct_sigs = {
        (c.get("r3_report_sha256") or c.get("round_id")) for c in matches
    }
    if len(distinct_sigs) > 1 or kind == "version":
        return None, "ambiguous", label, matches
    return matches[0], "ok", label, matches


def _build_r4_dag(aux_mode):
    return {
        "r4_data_sample_check": dict(
            deps=[], role="r4_agent", label="R4 数据与授权核对",
            tools=["verify_grant_and_restore", "snapshot_schema_check"],
        ),
        "r4_lit_method_check": dict(
            deps=[], role="r4_agent", label="R4 文献与方法核对",
            tools=["verify_reference_digests", "verify_method_note"],
        ),
        "r4_join_release": dict(
            deps=["r4_data_sample_check", "r4_lit_method_check"], role="rule",
            label="汇合放行 R3", tools=["resume_bound_r3"],
        ),
        "r3_execute": dict(
            deps=["r4_join_release"], role="r3_engine", label="R3 唯一受权执行",
            tools=["r3_coordinator"],
        ),
        "r4_review": dict(
            deps=["r3_execute"], role="r4_review", label="协作审阅与核对",
            aux_mode=aux_mode, tools=list(rc.REVIEW_MENU.keys()),
        ),
        "r4_compare_archive": dict(
            deps=["r4_review"], role="archive", label="跨轮次比较与归档",
            tools=["r4_compare", "r4_report"],
        ),
    }


def _block(goal_info, reason, *, detail=None, suggestions=None):
    return dict(
        schema="round_plan.v1",
        status="block",
        goal=goal_info,
        reason=reason,
        detail=detail or {},
        suggestions=suggestions or ["请修订目标或补充授权后重新预演。"],
        plan=None,
        expected=None,
    )


def _clarify(goal_info, question, *, options=None, missing=None):
    return dict(
        schema="round_plan.v1",
        status="clarify",
        goal=goal_info,
        question=question,
        options=options or [],
        missing=missing or [],
        plan=None,
        expected=None,
    )


def _strip_r4_meta_clauses(norm_text):
    """Strip ONLY narrow R4 reuse/navigation/explain meta-phrases, keeping every user constraint intact!"""
    rem = _META_REUSE_STRIP_RE.sub("，", norm_text)
    rem = _META_VER_STRIP_RE.sub("，", rem)
    rem = _SWAP_XY_RE.sub("，", rem)
    rem = _EXPLAIN_CHANGE_RE.sub("，", rem)
    # Remove standalone bare V{n} tokens only inside clauses that have no variable/operator cue
    cleaned_clauses = []
    for cl in re.split(r"[,，。；;！!？?\n]+", rem):
        c = cl.strip()
        if not c:
            continue
        if _META_BARE_VER_RE.fullmatch(c):
            continue
        c2 = _META_FILLER_RE.sub("", c).strip()
        if not c2 or c2 in ("的", "了", "一下", "并", "且"):
            continue
        cleaned_clauses.append(c)
    return "，".join(cleaned_clauses)


def _handle_read_only_compare(ledger, s, goal_info, ordered_refs, round_cands, explicit_parent_id):
    """Strictly read-only compare_only resolver — NEVER falls through to execution."""
    if not ordered_refs:
        if len(round_cands) < 2:
            return _clarify(
                goal_info,
                f"当前项目仅 {len(round_cands)} 个轮次，尚无可比较的两轮已核验结果（不会创建执行计划）。",
                options=[_round_opt(c, key_name="target_round_id") for c in round_cands],
                missing=["compare_targets"],
            )
        return _clarify(
            goal_info,
            "请明确指定要比较的两轮（例如 R1 和 R2），不会自动猜测或创建新运行。",
            options=[_round_opt(c, key_name="target_round_id") for c in round_cands],
            missing=["compare_targets"],
        )
    if len(ordered_refs) != 2:
        return _clarify(
            goal_info,
            f"只读比较需要恰好指定 2 个轮次（当前识别到 {len(ordered_refs)} 个），请重新选择要比较的两轮。",
            options=[_round_opt(c, key_name="target_round_id") for c in round_cands],
            missing=["compare_targets"],
        )
    left_c, l_st, l_lbl, l_matches = _resolve_single_ref(ordered_refs[0], round_cands, require_verified=True)
    right_c, r_st, r_lbl, r_matches = _resolve_single_ref(ordered_refs[1], round_cands, require_verified=True)
    valid_opts = [_round_opt(c, key_name="target_round_id") for c in round_cands if c.get("reportable") and c.get("main_status") == "verified"]
    if l_st == "missing":
        return _clarify(goal_info, f"未在当前项目中找到要比较的 {l_lbl}（不会回退到其他轮次或创建新运行）。",
                        options=valid_opts, missing=["left_round_id"])
    if r_st == "missing":
        return _clarify(goal_info, f"未在当前项目中找到要比较的 {r_lbl}（不会回退到其他轮次或创建新运行）。",
                        options=valid_opts, missing=["right_round_id"])
    if l_st == "unverified":
        return _block(goal_info, f"{l_lbl} 主结果尚未核验或不可报告，不能参与数值比较（可单独回看其诊断记录）。")
    if r_st == "unverified":
        return _block(goal_info, f"{r_lbl} 主结果尚未核验或不可报告，不能参与数值比较（可单独回看其诊断记录）。")
    if l_st == "ambiguous":
        return _clarify(goal_info, f"{l_lbl} 对应多个不同报告，请明确选择左侧轮次。",
                        options=[_round_opt(c, key_name="left_round_id") for c in l_matches], missing=["left_round_id"])
    if r_st == "ambiguous":
        return _clarify(goal_info, f"{r_lbl} 对应多个不同报告，请明确选择右侧轮次。",
                        options=[_round_opt(c, key_name="right_round_id") for c in r_matches], missing=["right_round_id"])

    # Compute real read-only comparison right away (zero engine calls, zero budget spent!)
    from argoism import r4_coordinator
    comparison = r4_coordinator.compare_two_rounds(ledger, s, left_c["round_id"], right_c["round_id"])
    return dict(
        schema="round_plan.v1",
        status="compare_only",
        goal=goal_info,
        left_round_id=left_c["round_id"],
        right_round_id=right_c["round_id"],
        left_round_no=left_c["round_no"],
        right_round_no=right_c["round_no"],
        comparison=comparison,
        reason="仅基于已有已核验结果进行只读比较，不会调用计量引擎或消耗预算。",
        plan=None,
        expected=None,
    )


def _handle_read_only_view(goal_info, ordered_refs, ctx, round_cands):
    """Strictly read-only view_only resolver — never substitutes a missing round or guesses ambiguous version."""
    all_opts = [_round_opt(c, key_name="target_round_id") for c in round_cands]
    sel_parent = ctx.get("selected_parent")
    if len(ordered_refs) > 1:
        return _clarify(
            goal_info,
            "回看请求指定了多个轮次引用，请只选择一个要查看的轮次。",
            options=all_opts,
            missing=["target_round_id"],
        )
    if ordered_refs:
        target, st, lbl, matches = _resolve_single_ref(ordered_refs[0], round_cands, require_verified=False)
        if st == "missing":
            return _clarify(
                goal_info,
                f"未在当前项目中找到 {lbl} 对应的历史轮次（不会回退到其他轮次或创建新运行）。",
                options=all_opts,
                missing=["target_round_id"],
            )
        if st == "ambiguous":
            return _clarify(
                goal_info,
                f"{lbl} 在当前项目内对应 {len(matches)} 份历史轮次报告，请明确选择要回看哪一轮。",
                options=[_round_opt(c, key_name="target_round_id") for c in matches],
                missing=["target_round_id"],
            )
        if sel_parent and sel_parent["round_id"] != target["round_id"]:
            return _clarify(
                goal_info,
                f"文本指定 {lbl}（R{target['round_no']}）与下拉所选轮次 R{sel_parent['round_no']} 不一致，请只保留一个。",
                options=[_round_opt(target, key_name="target_round_id"), _round_opt(sel_parent, key_name="target_round_id")],
                missing=["target_round_id"],
            )
    elif sel_parent:
        target = sel_parent
    elif len(round_cands) == 1:
        target = round_cands[0]
    else:
        return _clarify(goal_info, "请选择要回看的历史轮次。", options=all_opts, missing=["target_round_id"])
    return dict(
        schema="round_plan.v1",
        status="view_only",
        goal=goal_info,
        target_round_id=target["round_id"],
        target_round_no=target["round_no"],
        r3_task_id=target["r3_task_id"],
        reason="仅回看既有不可变报告，不会调用任何计量引擎或消耗预算。",
        plan=None,
        expected=None,
    )


def build_round_plan_preview(ledger, s, project_id, body):
    """Build read-only R4 diff plan preview reusing R3 parser & preview as single execution validator.

    Zero estimates, zero model calls, zero budget spent, zero new R3/R2 runs.
    """
    require(s.actor.kind == "owner", "仅研究空间所有者可预演研究轮次", 403)
    proj_h = s.latest(rc.PROJECT_KIND, project_id)
    require(proj_h is not None, "未找到研究项目", 404)
    proj = proj_h["body"]
    body = body if isinstance(body, dict) else {}
    raw_goal = str(body.get("goal") or "").strip()
    require(0 < len(raw_goal) <= 600, "请输入研究目标（1–600 字）")

    norm_goal = r3_goals._normalize_text(raw_goal)
    raw_st, st_errors = r3_goals._validate_structured(body.get("structured"))
    ordered_refs = _extract_ordered_refs(norm_goal)
    versions = sorted({val for kind, val in ordered_refs if kind == "version"})
    round_refs = sorted({val for kind, val in ordered_refs if kind == "round"})
    is_reuse = bool(_REUSE_RE.search(norm_goal))
    is_view_only = bool(_VIEW_ONLY_RE.search(norm_goal))
    is_compare_only = bool(_COMPARE_ONLY_RE.search(norm_goal))
    swap_xy = bool(_SWAP_XY_RE.search(norm_goal))
    explicit_parent_id = str(body.get("parent_round_id") or "").strip() or None
    aux_mode = str(body.get("aux_mode") or "builtin").strip()
    require(aux_mode in ("builtin", "qwen_local", "managed", "external_mcp", "deepseek_sim"), "不支持的协作审阅入口")
    allow_rule_fallback = bool(body.get("allow_rule_fallback", True))

    ctx = r4_projects.retrieve_project_context(
        ledger, s, project_id, raw_goal, explicit_parent_round_id=explicit_parent_id,
    )
    round_cands = ctx["round_candidates"]
    goal_info = dict(
        raw_goal=raw_goal,
        is_reuse=is_reuse,
        is_view_only=is_view_only,
        is_compare_only=is_compare_only,
        swap_xy=swap_xy,
        requested_versions=versions,
        round_refs=round_refs,
    )

    # 1) Read-only compare-only intent (ALWAYS returns inside read-only branch!)
    if is_compare_only:
        return _handle_read_only_compare(ledger, s, goal_info, ordered_refs, round_cands, explicit_parent_id)

    # 2) Read-only view-only intent (NEVER guesses missing round or ambiguous version!)
    if is_view_only:
        return _handle_read_only_view(goal_info, ordered_refs, ctx, round_cands)

    # Validate structured input early (zero silent ignoring of unknown keys or bad types!)
    if st_errors:
        return _block(goal_info, r3_goals._explain_unsupported(st_errors), detail={"unsupported": st_errors})

    # Normalize empty defaults (null / "" / whitespace / [] / {}) -> UNSPECIFIED (NEVER silent clear!)
    norm_st, st_filters, st_filter_keys, empty_default_keys = _normalize_structured_defaults(raw_st)
    st_asset_hint = norm_st.get("asset_hint")

    # 3) Check explicit multi-version mixing & text-vs-structured version conflicts BEFORE any branch
    if len(versions) > 1:
        return _block(
            goal_info,
            f"单轮次计划不支持同时混合估计多个数据版本（{', '.join(f'V{v}' for v in versions)}）；请一次仅指定一个目标版本。",
            detail={"requested_versions": versions},
        )
    nl_version = versions[0] if versions else None
    st_version = norm_st.get("dataset_version")
    if nl_version is not None and st_version is not None and nl_version != st_version:
        return _clarify(
            goal_info,
            f"文本指定版本 V{nl_version} 与结构化 dataset_version={st_version} 冲突；不会静默覆盖，请保留单一版本。",
            missing=["dataset_version"],
        )

    # 4) Resolve parent round strictly for reuse / explicit parent requests
    parent_cand = ctx["selected_parent"]
    if round_refs:
        if len(round_refs) > 1:
            return _clarify(
                goal_info,
                f"执行请求引用了多个父轮次（{', '.join(f'R{n}' for n in round_refs)}），请只保留一个要沿用的源轮次。",
                options=[_round_opt(c) for c in round_cands if c.get("round_no") in round_refs],
                missing=["parent_round_id"],
            )
        ref_matches = [c for c in round_cands if c.get("round_no") == round_refs[0]]
        if not ref_matches:
            return _clarify(
                goal_info,
                f"未在当前项目中找到指定的源轮次 R{round_refs[0]}（不会回退到其他轮次）。",
                options=[_round_opt(c) for c in round_cands],
                missing=["parent_round_id"],
            )
        if parent_cand and parent_cand["round_id"] != ref_matches[0]["round_id"]:
            return _clarify(
                goal_info,
                f"文本指定父轮次 R{round_refs[0]} 与显式参数 R{parent_cand['round_no']} 冲突，请只保留一个。",
                options=[_round_opt(ref_matches[0]), _round_opt(parent_cand)],
                missing=["parent_round_id"],
            )
        parent_cand = ref_matches[0]
    if is_reuse and not parent_cand:
        verified_cands = [c for c in round_cands if c.get("reportable") and c.get("main_status") == "verified"]
        if not verified_cands:
            return _block(goal_info, "当前项目尚无已核验的可沿用历史轮次，请先运行首轮研究或关联历史 R3 成果。")
        distinct_specs = {}
        for vc in verified_cands:
            sig = _distinct_spec_signature(vc)
            distinct_specs.setdefault(sig, []).append(vc)
        if len(distinct_specs) > 1:
            return _clarify(
                goal_info,
                f"当前项目存在 {len(distinct_specs)} 套不同口径的已核验历史研究，无法唯一定位（不会按显著性或时间猜测），请明确选择要沿用的轮次。",
                options=[_round_opt(vc) for vc in verified_cands],
                missing=["parent_round_id"],
            )
        parent_cand = verified_cands[0]

    # 5) Unified spec resolution: parse current-round explicit clauses FIRST, use parent ONLY for unspecified defaults!
    reused_items = []
    changed_items = []
    risk_items = []
    requirement_trace = [
        dict(source="original_goal", raw=raw_goal, field="raw_goal", value=raw_goal, status="preserved", reason="原始目标受计划摘要保护"),
    ]
    if empty_default_keys:
        requirement_trace.append(dict(
            source="structured", raw=empty_default_keys, field="empty_defaults",
            value=empty_default_keys, status="ignored_as_unspecified",
            reason="null、空串、纯空白、[]、{} 均视为未提供，不会清除文本要求或父轮默认值",
        ))
    target_version = st_version if st_version is not None else nl_version
    if target_version is not None:
        requirement_trace.append(dict(
            source="structured" if st_version is not None else "text",
            raw=f"V{target_version}",
            field="dataset_version",
            value=target_version,
            status="override" if parent_cand else "extracted",
            reason="显式目标版本",
        ))
    r3_goal_text = raw_goal
    r3_structured = dict(norm_st)
    target_dataset_id = None
    target_dataset_name = None
    expected_method = None
    expected_x = None
    expected_y = None
    expected_filter = None
    expected_loo = None

    if not parent_cand:
        # Fresh request: also enforce canonical text-vs-structured filter conflict before R3 delegation
        fresh_nl_raw, _ = r3_goals._extract_filters(norm_goal, {})
        fresh_nl_list, fresh_nl_keys = _canonicalize_filters(fresh_nl_raw)
        if fresh_nl_keys and st_filter_keys and fresh_nl_keys != st_filter_keys:
            return _clarify(
                goal_info,
                f"文本样本筛选 {fresh_nl_list} 与结构化样本筛选 {st_filters} 冲突，请只保留一种。",
                missing=["sample_filter"],
            )
    else:
        p_round_h = s.latest(rc.ROUND_KIND, parent_cand["round_id"])
        p_plan = s.latest(rc.ROUND_PLAN_KIND, p_round_h["body"]["plan_id"])["body"]
        p_card = p_plan.get("r3_summary_card") or {}
        p_mk = p_plan.get("method_kind")
        p_x = p_card.get("exposure_source")
        p_y = p_card.get("outcome_source")
        p_ver = p_card.get("snapshot_version")
        p_flt = p_card.get("sample_filter") or ""
        p_loo = bool(p_card.get("sensitivity_enabled"))
        target_dataset_name = p_card.get("dataset_name")
        p_snap_id = p_card.get("snapshot_id")
        if p_snap_id:
            with ledger.connection() as sql:
                ds_row = sql.execute("SELECT dataset_id FROM dataset_snapshots WHERE id=?", (p_snap_id,)).fetchone()
                if ds_row:
                    target_dataset_id = ds_row[0]

        requirement_trace.append(dict(
            source="parent_round", raw=f"R{parent_cand['round_no']}",
            field="parent_round_id", value=parent_cand["round_id"],
            status="inherited_defaults_only", reason="仅用于填充未显式指定的默认项，不继承授权、预算或覆盖新要求",
        ))

        residual = _strip_r4_meta_clauses(norm_goal)
        res_goal = None
        if residual:
            res_raw_check = r3_goals.parse_goal(residual, None)
            has_own_method = bool(res_raw_check.get("method_kind")) or ("no_panel_regression" in (res_raw_check.get("explicit_negations") or []))
            if not has_own_method and not norm_st.get("method_kind"):
                anchor = "使用 Sen 斜率，" if p_mk == "sen" else "企业×年份双向固定效应，"
                res_goal = r3_goals.parse_goal(anchor + residual, None)
            else:
                res_goal = res_raw_check
            if res_goal["unsupported_requirements"]:
                return _block(
                    goal_info,
                    r3_goals._explain_unsupported(res_goal["unsupported_requirements"]),
                    detail={"unsupported": res_goal["unsupported_requirements"], "residual": residual},
                )
            if res_goal["causal_warning"]:
                return _clarify(goal_info, res_goal["causal_warning"], missing=["revision_to_associational"])
            if res_goal["conflicts"]:
                return _clarify(goal_info, "；".join(res_goal["conflicts"]), missing=["resolve_conflicts"])
            if res_goal.get("unmapped_clauses"):
                cl_txt = "、".join(f"「{c}」" for c in res_goal["unmapped_clauses"])
                return _clarify(
                    goal_info,
                    f"以下续做要求未能映射到当前可执行口径：{cl_txt}；不会静默忽略，请修订或移除后再生成计划。",
                    missing=["unmapped_constraints"],
                )
            if "no_panel_regression" in (res_goal.get("explicit_negations") or []) and p_mk == "twfe" and norm_st.get("method_kind") != "sen":
                return _clarify(goal_info, "续做文本明确排除固定效应/面板回归，与父轮 TWFE 冲突，请明确新方法。", missing=["method_kind"])

        # Resolve method_kind (explicit override vs inherited)
        st_mk = norm_st.get("method_kind")
        nl_mk = res_goal.get("method_kind") if (res_goal and (r3_goals._SEN_RE.search(residual) or r3_goals._TWFE_RE.search(residual))) else None
        if st_mk and nl_mk and st_mk != nl_mk:
            return _clarify(goal_info, f"文本要求方法 {nl_mk} 与结构化 method_kind={st_mk} 冲突。", missing=["method_kind"])
        mk = st_mk or nl_mk or p_mk
        expected_method = mk
        if mk != p_mk:
            changed_items.append(f"方法口径：{p_mk} → {mk}")
        elif mk == "sen":
            reused_items.append("方法口径：受控单变量 Sen 斜率（无固定效应、无置信区间）")
        else:
            reused_items.append("方法口径：企业×年份双向固定效应（企业聚类 CR1，Stata 主估计 + Python 独立复算）")

        # Validate non-empty structured sensitivity enum strictly (empty already normalized away!)
        st_sens = norm_st.get("sensitivity")
        if st_sens is not None and st_sens not in ("leave_one_out", "none"):
            return _block(goal_info, f"不支持的 sensitivity 参数值：{st_sens}（仅支持 leave_one_out / none）。")

        # Resolve X and Y (explicit text/structured ALWAYS overrides parent default; conflicts rejected!)
        nl_x = res_goal.get("requested_exposure") if res_goal else None
        nl_y = res_goal.get("requested_outcome") if res_goal else None
        st_x = norm_st.get("exposure")
        st_y = norm_st.get("outcome")
        if nl_x and st_x and not r3_goals._same_var(nl_x, st_x, "x"):
            return _clarify(goal_info, f"文本解释变量「{nl_x}」与结构化 exposure「{st_x}」冲突。", missing=["exposure"])
        if nl_y and st_y and not r3_goals._same_var(nl_y, st_y, "y"):
            return _clarify(goal_info, f"文本因变量「{nl_y}」与结构化 outcome「{st_y}」冲突。", missing=["outcome"])

        if swap_xy:
            if not (p_x and p_y):
                return _clarify(goal_info, "父轮缺少完整 X/Y 变量信息，无法执行互换。", missing=["exposure", "outcome"])
            if (nl_x or st_x) and (nl_x or st_x) != p_y:
                return _clarify(goal_info, "同时要求 X/Y 互换与不同的显式解释变量，存在冲突。", missing=["exposure"])
            if (nl_y or st_y) and (nl_y or st_y) != p_x:
                return _clarify(goal_info, "同时要求 X/Y 互换与不同的显式因变量，存在冲突。", missing=["outcome"])
            new_x, new_y = p_y, p_x
            changed_items.append(f"X 与 Y 互换：{p_x}→{p_y} 改为 {new_x}→{new_y}")
            risk_items.append("变量方向互换后，本轮结果不可与上轮直接作差（系统将标记为不可比）。")
            requirement_trace.append(dict(source="text", raw="X/Y 互换", field="exposure/outcome", value=f"{new_x}->{new_y}", status="override", reason="互换父轮方向"))
        else:
            new_x = st_x or nl_x or p_x
            new_y = st_y or nl_y or p_y
            if new_x != p_x or new_y != p_y:
                changed_items.append(f"变量与方向：{p_x}→{p_y} 改为 {new_x}→{new_y}")
                requirement_trace.append(dict(
                    source="structured" if (st_x or st_y) else "text",
                    raw=residual or raw_goal, field="exposure/outcome",
                    value=f"{new_x}->{new_y}", status="override", reason="显式变量变更覆盖父轮默认值",
                ))
            else:
                reused_items.append(f"变量与方向：{new_x} → {new_y}")
        expected_x, expected_y = new_x, new_y

        # Resolve dataset version
        if target_version is not None and target_version != p_ver:
            changed_items.append(f"数据版本：V{p_ver} → V{target_version}（须独立拥有 V{target_version} compute 授权）")
        elif target_version is None and p_ver is not None:
            target_version = p_ver
            reused_items.append(f"数据版本：沿用 V{p_ver}")
            requirement_trace.append(dict(source="parent_round", raw=f"V{p_ver}", field="dataset_version", value=p_ver, status="inherited", reason="沿用父轮数据版本"))

        # Check explicit filters AFTER normalization (empty defaults NEVER override text or parent filter!)
        nl_raw_filters = (res_goal.get("sample_filters") or []) if res_goal else []
        nl_filters, nl_filter_keys = _canonicalize_filters(nl_raw_filters)
        if nl_filter_keys and st_filter_keys and nl_filter_keys != st_filter_keys:
            return _clarify(
                goal_info,
                f"文本样本筛选 {nl_filters} 与结构化样本筛选 {st_filters} 冲突，请只保留一种。",
                missing=["sample_filter"],
            )
        explicit_filters = st_filters if st_filter_keys else nl_filters
        flt_explicit_src = "structured" if st_filter_keys else ("text" if nl_filter_keys else None)
        if mk == "sen":
            if len(explicit_filters) > 1:
                return _block(goal_info, f"受控 Sen 模板最多支持 1 个单列筛选条件，不支持多条件组合（{'; '.join(explicit_filters)}）。")
            if explicit_filters:
                use_flt = explicit_filters[0]
                flt_src = flt_explicit_src
            else:
                use_flt = p_flt
                flt_src = "parent_round"
            expected_filter = use_flt
            if use_flt != p_flt:
                changed_items.append(f"样本筛选：'{p_flt or '无'}' → '{use_flt or '无'}'")
                risk_items.append("样本筛选变化，比较时将标记为仅能有限比较。")
                requirement_trace.append(dict(source=flt_src, raw=use_flt or "无筛选", field="sample_filter", value=use_flt, status="override", reason="显式样本筛选覆盖父轮默认"))
            else:
                reused_items.append(f"样本筛选：{use_flt or '无附加筛选'}")
                requirement_trace.append(dict(source=flt_src, raw=use_flt or "无筛选", field="sample_filter", value=use_flt, status="inherited" if flt_src == "parent_round" else "confirmed", reason="沿用或确认样本筛选"))
            r3_structured["method_kind"] = "sen"
            r3_structured["exposure"] = new_x
            r3_structured["outcome"] = new_y
            r3_structured["sample_filter"] = use_flt
            r3_structured.pop("sample_filters", None)
            if target_version is not None:
                r3_structured["dataset_version"] = target_version
            if target_dataset_name and not st_asset_hint:
                r3_structured["asset_hint"] = target_dataset_name
            r3_goal_text = f"仅描述 {new_x} 与 {new_y} 的关系，使用 Sen 斜率"
            if use_flt:
                r3_goal_text += f"，只看 {use_flt}"
            r3_goal_text += "。"
        else:
            if explicit_filters:
                return _block(goal_info, f"当前固定 TWFE（asset_twfe.v1）不支持附加行级筛选（{'; '.join(explicit_filters)}）；如需子样本估计请在授权切片中预先限定。")
            st_cl = norm_st.get("cluster")
            if st_cl and r3_goals._normalize_cluster(st_cl) != "entity":
                return _block(goal_info, f"当前固定 TWFE 仅支持按企业键聚类，不支持按「{st_cl}」聚类。")
            if res_goal and res_goal.get("requested_cluster") and r3_goals._normalize_cluster(res_goal["requested_cluster"]) != "entity":
                return _block(goal_info, f"当前固定 TWFE 仅支持按企业键聚类，不支持按「{res_goal['requested_cluster']}」聚类。")
            st_fe = norm_st.get("fixed_effects")
            if st_fe is not None and sorted({r3_goals._norm_token(x) for x in st_fe}) != ["entity", "year"]:
                return _block(goal_info, f"当前固定 TWFE 仅支持企业×年份双向固定效应，不支持请求设定（{', '.join(st_fe)}）。")
            has_no_loo = bool(res_goal and "no_loo" in (res_goal.get("explicit_negations") or []))
            has_pos_loo = bool(res_goal and res_goal.get("sensitivity") == "leave_one_out" and not has_no_loo)
            if has_no_loo and st_sens == "leave_one_out":
                return _clarify(goal_info, "文本明确要求不做留一诊断，但结构化 sensitivity=leave_one_out 冲突。", missing=["sensitivity"])
            if has_pos_loo and st_sens == "none":
                return _clarify(goal_info, "文本明确要求做留一诊断，但结构化 sensitivity=none 冲突。", missing=["sensitivity"])
            if st_sens in ("leave_one_out", "none"):
                use_loo = (st_sens == "leave_one_out")
                loo_src = "structured"
            elif has_no_loo:
                use_loo = False
                loo_src = "text"
            elif has_pos_loo:
                use_loo = True
                loo_src = "text"
            else:
                use_loo = p_loo
                loo_src = "parent_round"
            expected_loo = use_loo
            if use_loo != p_loo:
                changed_items.append(f"逐企业留一诊断：{'启用' if p_loo else '未启用'} → {'启用' if use_loo else '未启用'}")
                requirement_trace.append(dict(source=loo_src, raw="leave_one_out" if use_loo else "none", field="sensitivity", value=("leave_one_out" if use_loo else "none"), status="override", reason="显式留一开关覆盖父轮默认"))
            else:
                reused_items.append(f"逐企业留一诊断：{'启用' if use_loo else '未启用'}")
                requirement_trace.append(dict(source=loo_src, raw="leave_one_out" if use_loo else "none", field="sensitivity", value=("leave_one_out" if use_loo else "none"), status="inherited" if loo_src == "parent_round" else "confirmed", reason="沿用或确认留一开关"))
            r3_structured["method_kind"] = "twfe"
            r3_structured["sensitivity"] = "leave_one_out" if use_loo else "none"
            if new_x:
                r3_structured["exposure"] = new_x
            if new_y:
                r3_structured["outcome"] = new_y
            if target_version is not None:
                r3_structured["dataset_version"] = target_version
            if target_dataset_name and not st_asset_hint:
                r3_structured["asset_hint"] = target_dataset_name
            r3_goal_text = "用已授权企业面板分析数字化转型与全要素生产率的关系，企业和年份固定效应，按企业聚类。"
            r3_goal_text += "做逐企业留一检查。" if use_loo else "不做留一。"
        reused_items.append(f"父轮次：R{parent_cand['round_no']}（仅沿用口径，不继承旧授权或预算）")
        if _EXPLAIN_CHANGE_RE.search(norm_goal):
            risk_items.append("跨轮次解释仅陈述有证据的数据/样本变化；未证实的现实经济机制将明确留空。")

    # 6) Check target version live compute grant & dataset_id identity BEFORE calling R3 preview!
    if target_version is not None:
        all_src = r_assets.list_authorized_sources(ledger, s)
        if target_dataset_id and not st_asset_hint and not body.get("grant_id"):
            ver_matches = [x for x in all_src if x.get("version") == target_version and x.get("dataset_id") == target_dataset_id]
        else:
            ver_matches = [x for x in all_src if x.get("version") == target_version and (not target_dataset_name or target_dataset_name in x.get("dataset_name", ""))]
        elig_ver = [x for x in ver_matches if x.get("eligible")]
        if not elig_ver:
            return _block(
                goal_info,
                f"未找到目标资产版本 V{target_version} 的独立本机 compute 计算授权（禁止冒用旧版本或其他同名资产授权，不会启动新估计）。",
                detail={"missing_version": target_version, "missing_compute_grant": True, "dataset_id": target_dataset_id},
                suggestions=[f"请先在「会话与委托」为 V{target_version} 独立授予本机 compute 权限后再重新预演。"],
            )
        with ledger.connection() as sql:
            g_created = _find_grant_created_at(sql, elig_ver[0]["grant_id"])
        ok_rest, rest_msg = rc.require_post_restore_grant(ledger, g_created)
        if not ok_rest:
            return _block(goal_info, rest_msg, detail={"requires_regrant_after_restore": True})

    # 7) Delegate strictly to R3's single-source preview validator!
    # Keep R3's internal aux_mode deterministic ('builtin') so R4's own r4_review node owns the chosen entry.
    r3_req = dict(goal=r3_goal_text, aux_mode="builtin", allow_rule_fallback=allow_rule_fallback)
    if r3_structured:
        r3_req["structured"] = r3_structured
    if body.get("grant_id"):
        r3_req["grant_id"] = body["grant_id"]
    elif parent_cand and target_dataset_id and not st_asset_hint:
        # Pin grant strictly to the SAME dataset_id when uniquely eligible (never match a different same-named dataset!)
        all_src = r_assets.list_authorized_sources(ledger, s)
        exact_ds = [x for x in all_src if x.get("eligible") and x.get("dataset_id") == target_dataset_id and (target_version is None or x.get("version") == target_version)]
        if len(exact_ds) == 1:
            r3_req["grant_id"] = exact_ds[0]["grant_id"]

    r3_pv = r3_goals.build_plan_preview(ledger, s, r3_req)
    if r3_pv["status"] == "block":
        return _block(goal_info, r3_pv.get("reason") or "R3 预演阻止执行", detail=r3_pv.get("detail"))
    if r3_pv["status"] == "clarify":
        return _clarify(goal_info, r3_pv.get("question") or "请补充研究信息", options=r3_pv.get("options"), missing=r3_pv.get("missing"))
    if r3_pv["status"] != "preview":
        return _block(goal_info, r3_pv.get("reason") or "当前目标暂不适用于 R4 研究流程")

    # 8) Post-preview contract consistency check (ZERO drift between resolved requirements and executable card!)
    r3_card = r3_pv["plan"]["summary_card"]
    chosen_gid = r3_pv["plan"]["r2_request"]["asset"]["grant_id"]
    chosen_snap = r3_card["snapshot_id"]
    with ledger.connection() as sql:
        g_created = _find_grant_created_at(sql, chosen_gid)
        chosen_ds_row = sql.execute("SELECT dataset_id FROM dataset_snapshots WHERE id=?", (chosen_snap,)).fetchone()
    chosen_ds_id = chosen_ds_row[0] if chosen_ds_row else None
    ok_rest, rest_msg = rc.require_post_restore_grant(ledger, g_created)
    if not ok_rest:
        return _block(goal_info, rest_msg, detail={"requires_regrant_after_restore": True})

    if parent_cand and target_dataset_id and chosen_ds_id != target_dataset_id and not st_asset_hint and not body.get("grant_id"):
        return _block(goal_info, "实际匹配的授权快照不属于父轮次同一数据资产，拒绝跨资产静默替换。", detail={"expected_dataset_id": target_dataset_id, "actual_dataset_id": chosen_ds_id})
    if target_version is not None and r3_card.get("snapshot_version") != target_version:
        return _block(goal_info, f"实际执行快照版本 V{r3_card.get('snapshot_version')} 与目标版本 V{target_version} 不一致。")
    if expected_method is not None and r3_pv["plan"].get("method_kind") != expected_method:
        return _block(goal_info, f"实际执行方法 {r3_pv['plan'].get('method_kind')} 与要求方法 {expected_method} 不一致。")
    if expected_x is not None and not r3_goals._matches_role(expected_x, r3_card.get("exposure_source"), "ln数字化转型" if expected_method == "twfe" else "exposure"):
        return _block(goal_info, f"实际解释变量 {r3_card.get('exposure_source')} 与要求 {expected_x} 不一致。")
    if expected_y is not None and not r3_goals._matches_role(expected_y, r3_card.get("outcome_source"), "outcome"):
        return _block(goal_info, f"实际因变量 {r3_card.get('outcome_source')} 与要求 {expected_y} 不一致。")
    if expected_filter is not None and (r3_card.get("sample_filter") or "") != expected_filter:
        return _block(goal_info, f"实际样本筛选 '{r3_card.get('sample_filter') or ''}' 与要求 '{expected_filter}' 不一致。")
    if expected_loo is not None and bool(r3_card.get("sensitivity_enabled")) != expected_loo:
        return _block(goal_info, "实际逐企业留一开关与要求不一致。")

    # Bind active project literature/theory refs & matching method_note.v1
    mk = r3_pv["plan"]["method_kind"]
    method_notes = [
        dict(id=h["stream"], version=h["version"], name=h["body"]["name"], method_kind=h["body"]["method_kind"],
             executable_version=h["body"].get("executable_version"), lean_status=h["body"].get("lean_status"))
        for h in s.heads(rc.METHOD_NOTE_KIND)
        if h["body"].get("project_id") == project_id and h["body"].get("method_kind") == mk and h["body"].get("active", True)
    ]
    method_notes.sort(key=lambda x: -x["version"])
    frozen_method = method_notes[0] if method_notes else None
    frozen_refs = [
        {k: r.get(k) for k in ("id", "version", "role", "title", "content_sha256", "page", "paragraph", "excerpt", "extractor", "inert_source_only")}
        for r in ctx["selected_references"]
    ]
    frozen_mems = [
        {k: m.get(k) for k in ("id", "version", "memory_type", "proposition", "source_ref_id", "evidence_field", "verification_level")}
        for m in ctx["selected_memories"]
    ]
    if any(r.get("inert_source_only") for r in frozen_refs):
        risk_items.append("部分引用文献含惰性测试指令文本，已严格隔离，无权改变研究范围或授权。")
    if not parent_cand:
        changed_items.append(f"新建首轮研究：{r3_card['dataset_name']} V{r3_card['snapshot_version']} · {mk.upper()}")
    if aux_mode == "deepseek_sim":
        risk_items.append("远程 DeepSeek 默认关闭（仅离线协议模拟，零网络调用、零费用）。")

    plan_seed = dict(
        schema="round_plan.v1",
        project_id=project_id,
        project_version=proj_h["version"],
        project_title=proj["title"],
        parent_round_id=parent_cand["round_id"] if parent_cand else None,
        parent_round_no=parent_cand["round_no"] if parent_cand else None,
        raw_goal=raw_goal,
        requirement_trace=requirement_trace,
        method_kind=mk,
        aux_mode=aux_mode,
        allow_rule_fallback=allow_rule_fallback,
        reused=reused_items,
        changed=changed_items,
        risks=risk_items,
        context={k: v for k, v in ctx.items() if k != "retrieved_at"},
        frozen_refs=frozen_refs,
        frozen_memories=frozen_mems,
        frozen_method_note=frozen_method,
        r3_request=r3_req,
        r3_expected=r3_pv["expected"],
        r3_summary_card=r3_card,
        r3_goal=r3_pv["goal"],
        chosen_grant_id=chosen_gid,
        chosen_dataset_id=chosen_ds_id,
        identification_boundary=r3_card.get("identification_boundary"),
        dag=_build_r4_dag(aux_mode),
        limits=dict(
            parallel=rc.DEFAULT_PARALLEL,
            model_calls=rc.DEFAULT_MODEL_CALLS if aux_mode == "qwen_local" else 0,
            retries=rc.DEFAULT_RETRIES,
            remote_cost_usd=0.0,
            expires_at=r3_card["expires_at"],
        ),
        r4_code_digest=rc.code_digest(),
        r3_code_digest=r3c.code_digest(),
        r2_code_digest=research_flow.code(),
    )
    expected = digest(plan_seed)
    return dict(
        schema="round_plan.v1",
        status="preview",
        goal=goal_info,
        plan=plan_seed,
        expected=expected,
    )
