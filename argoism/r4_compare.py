"""R4-09 / R4-10: Strict cross-round comparability checker, factual data-change explanation, claims & report builder."""
import csv
import io
import math

from argoism.core import digest, now


def _extract_unit(mapping_detail, col_name):
    for cm in mapping_detail or []:
        if cm.get("source_col") == col_name or cm.get("name") == col_name:
            u = str(cm.get("unit") or "").strip()
            return u or None
    return None


def _round_spec_facts(round_body, plan_body, r3_detail=None):
    """Extract comparable normalized spec facts strictly from immutable round/plan/R3 records."""
    summ = (round_body or {}).get("summary") or {}
    r3_plan = (r3_detail or {}).get("plan") or {}
    card = r3_plan.get("summary_card") or (plan_body or {}).get("r3_summary_card") or {}
    mk = (plan_body or {}).get("method_kind") or r3_plan.get("method_kind") or summ.get("method_kind")
    y_col = card.get("outcome_source")
    x_col = card.get("exposure_source")
    md = card.get("mapping_detail") or []
    smp = summ.get("sample") or {}
    core = summ.get("core") or {}
    return dict(
        round_id=round_body.get("id"),
        dataset_name=card.get("dataset_name"),
        snapshot_id=card.get("snapshot_id"),
        snapshot_version=card.get("snapshot_version"),
        view_hash=card.get("view_hash"),
        method_kind=mk,
        method_name=card.get("method_name"),
        method_version=card.get("method_version"),
        primary_engine=summ.get("primary_engine") or card.get("primary_engine"),
        outcome=y_col,
        exposure=x_col,
        outcome_unit=_extract_unit(md, y_col),
        exposure_unit=_extract_unit(md, x_col),
        fixed_effects=card.get("fixed_effects_label"),
        cluster=card.get("cluster_label"),
        sample_filter=card.get("sample_filter") or "",
        key_filters=card.get("key_filters") or [],
        key_fields=card.get("key_fields") or [],
        main_status=summ.get("main_status"),
        reportable=bool(summ.get("reportable")) and not bool(summ.get("quarantined")),
        estimate_value=summ.get("sen_slope") if mk == "sen" else core.get("b"),
        estimate_key="sen_slope" if mk == "sen" else "core.b",
        sample=smp,
        r3_task_id=round_body.get("r3_task_id"),
        r2_run_id=round_body.get("r2_run_id"),
        report_id=(r3_detail or {}).get("report", {}).get("id") if isinstance((r3_detail or {}).get("report"), dict) else None,
        report_sha256=(r3_detail or {}).get("report", {}).get("report_sha256") if isinstance((r3_detail or {}).get("report"), dict) else None,
    )


def summarize_table_diff(left_bytes, right_bytes, key_fields, cols_xy):
    """Compare row keys and X/Y values across two authorized snapshot CSV bytes (zero raw row leaks!)."""
    if not left_bytes or not right_bytes or not key_fields:
        return dict(available=False, reason="缺少双方已授权快照字节或主键定义")

    def _index(raw_b):
        rows = {}
        for rec in csv.DictReader(io.StringIO(raw_b.decode("utf-8-sig"))):
            k = tuple(str(rec.get(kf) or "").strip() for kf in key_fields)
            rows[k] = {c: str(rec.get(c) or "").strip() for c in cols_xy}
        return rows

    l_rows = _index(left_bytes)
    r_rows = _index(right_bytes)
    lk, rk = set(l_rows.keys()), set(r_rows.keys())
    added = len(rk - lk)
    removed = len(lk - rk)
    common = lk & rk
    val_changed_cols = {c: 0 for c in cols_xy}
    for k in common:
        for c in cols_xy:
            if l_rows[k].get(c) != r_rows[k].get(c):
                val_changed_cols[c] += 1
    any_val_chg = any(v > 0 for v in val_changed_cols.values())
    same_keys = (added == 0 and removed == 0)
    if same_keys and any_val_chg:
        summary_code = "raw_table_keys_same_values_changed"
        changed_list = [f"{c}（{v} 行）" for c, v in val_changed_cols.items() if v > 0]
        label = f"原始表主键一致（共 {len(common)} 行，不代表最终估计样本），变量值发生变化：{', '.join(changed_list)}。"
    elif same_keys and not any_val_chg:
        summary_code = "raw_table_keys_same_values_unchanged"
        label = f"原始表主键与核心变量值均未变化（共 {len(common)} 行，不代表最终估计样本）。"
    else:
        summary_code = "raw_table_keys_changed"
        label = f"原始表主键发生变动（共有 {len(common)} 行，新增 {added} 行，移除 {removed} 行；不代表最终估计样本）。"
    return dict(
        available=True,
        scope="raw_authorized_table",
        summary_code=summary_code,
        same_raw_keys=same_keys,
        left_rows=len(lk),
        right_rows=len(rk),
        common_rows=len(common),
        added_rows=added,
        removed_rows=removed,
        changed_value_counts=val_changed_cols,
        label=label,
        left_keys_sha256=digest(sorted(list(k) for k in lk)),
        right_keys_sha256=digest(sorted(list(k) for k in rk)),
    )


def _canon_key_item(val, declared_type=None):
    """Return strictly typed comparable key component so int 1 and str '1' never collide."""
    if isinstance(val, bool) or val is None:
        raise ValueError("样本键包含非法空值或布尔值")
    if declared_type == "integer":
        if not isinstance(val, int) or isinstance(val, bool):
            raise ValueError("整数样本键类型不符")
        return (0, val)
    if declared_type == "string":
        if not isinstance(val, str):
            raise ValueError("字符串样本键类型不符")
        return (1, val)
    if isinstance(val, int):
        return (0, val)
    if isinstance(val, str):
        return (1, val)
    raise ValueError(f"不支持的样本键类型：{type(val).__name__}")


def _canonicalize_estimation_keys(keys, key_fields, key_types=None):
    if not isinstance(keys, list) or not isinstance(key_fields, list) or len(key_fields) != 2:
        raise ValueError("缺少合法的二元样本键定义或键集合")
    if key_types is not None and len(key_types) != len(key_fields):
        raise ValueError("样本键类型清单与键字段数量不一致")
    out = []
    seen = set()
    for pair in keys:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("最终估计样本键必须为二元 [实体, 时间] 对")
        t0 = _canon_key_item(pair[0], key_types[0] if key_types else None)
        t1 = _canon_key_item(pair[1], key_types[1] if key_types else None)
        kt = (t0, t1)
        if kt in seen:
            raise ValueError("最终估计样本键存在重复项")
        seen.add(kt)
        out.append((kt, [pair[0], pair[1]]))
    out.sort(key=lambda item: item[0])
    return seen, [item[1] for item in out]


def summarize_estimation_sample_diff(left_ev: dict | None, right_ev: dict | None) -> dict:
    """Compare ACTUAL verified final estimation sample keys (NEVER raw table keys, NEVER exposes raw key lists)."""
    if not isinstance(left_ev, dict) or not left_ev.get("available"):
        why = (left_ev or {}).get("reason") or "左侧缺少已核验的最终估计样本键证据"
        return dict(
            available=False, scope="final_estimation_sample",
            summary_code="sample_evidence_missing", same_sample_keys=None,
            reason=why, label=f"最终估计样本证据不足：{why}。",
        )
    if not isinstance(right_ev, dict) or not right_ev.get("available"):
        why = (right_ev or {}).get("reason") or "右侧缺少已核验的最终估计样本键证据"
        return dict(
            available=False, scope="final_estimation_sample",
            summary_code="sample_evidence_missing", same_sample_keys=None,
            reason=why, label=f"最终估计样本证据不足：{why}。",
        )
    lkf, rkf = list(left_ev.get("key_fields") or []), list(right_ev.get("key_fields") or [])
    lkt, rkt = left_ev.get("key_types"), right_ev.get("key_types")
    if lkf != rkf:
        return dict(
            available=True, scope="final_estimation_sample",
            summary_code="key_definition_mismatch", same_sample_keys=False,
            left_key_fields=lkf, right_key_fields=rkf,
            left_n=len(left_ev.get("keys") or []), right_n=len(right_ev.get("keys") or []),
            intersection_n=None, only_left_n=None, only_right_n=None,
            left_sample_sha256=left_ev.get("sample_sha256"),
            right_sample_sha256=right_ev.get("sample_sha256"),
            label=f"最终估计样本主键定义不一致（{lkf} vs {rkf}），不能认定为同样本。",
        )
    if lkt is not None and rkt is not None and list(lkt) != list(rkt):
        return dict(
            available=True, scope="final_estimation_sample",
            summary_code="key_type_mismatch", same_sample_keys=False,
            key_fields=lkf, left_key_types=list(lkt), right_key_types=list(rkt),
            left_n=len(left_ev.get("keys") or []), right_n=len(right_ev.get("keys") or []),
            intersection_n=None, only_left_n=None, only_right_n=None,
            left_sample_sha256=left_ev.get("sample_sha256"),
            right_sample_sha256=right_ev.get("sample_sha256"),
            label=f"最终估计样本主键类型不一致（{lkt} vs {rkt}），不能认定为同样本。",
        )
    try:
        l_set, l_sorted = _canonicalize_estimation_keys(left_ev.get("keys"), lkf, lkt)
        r_set, r_sorted = _canonicalize_estimation_keys(right_ev.get("keys"), rkf, rkt)
    except ValueError as err:
        return dict(
            available=False, scope="final_estimation_sample",
            summary_code="sample_evidence_invalid", same_sample_keys=None,
            reason=str(err), label=f"最终估计样本键证据校验失败：{err}。",
        )
    l_rehash, r_rehash = digest(l_sorted), digest(r_sorted)
    if left_ev.get("sample_sha256") and l_rehash != left_ev["sample_sha256"]:
        # Verify strictly against sorted canonical keys when original run stored sorted keys
        if digest(left_ev["keys"]) != left_ev["sample_sha256"]:
            return dict(
                available=False, scope="final_estimation_sample",
                summary_code="sample_evidence_hash_mismatch", same_sample_keys=None,
                reason="左侧最终样本键摘要与回执不符",
                label="最终估计样本证据校验失败：左侧样本键摘要与回执不符。",
            )
    if right_ev.get("sample_sha256") and r_rehash != right_ev["sample_sha256"]:
        if digest(right_ev["keys"]) != right_ev["sample_sha256"]:
            return dict(
                available=False, scope="final_estimation_sample",
                summary_code="sample_evidence_hash_mismatch", same_sample_keys=None,
                reason="右侧最终样本键摘要与回执不符",
                label="最终估计样本证据校验失败：右侧样本键摘要与回执不符。",
            )
    common_n = len(l_set & r_set)
    only_l = len(l_set - r_set)
    only_r = len(r_set - l_set)
    same = (only_l == 0 and only_r == 0)
    if same:
        summary_code = "same_estimation_sample"
        label = f"最终估计样本键完全一致（共 {common_n} 行；仅统计聚合核对，不泄露原始主键）。"
    else:
        summary_code = "estimation_sample_changed"
        label = (
            f"最终估计样本键发生变化（左侧 {len(l_set)} 行，右侧 {len(r_set)} 行，"
            f"交集 {common_n} 行，仅左侧 {only_l} 行，仅右侧 {only_r} 行）。"
        )
    return dict(
        available=True,
        scope="final_estimation_sample",
        summary_code=summary_code,
        same_sample_keys=same,
        key_fields=lkf,
        key_types=list(lkt) if lkt is not None else None,
        left_source=left_ev.get("source"),
        right_source=right_ev.get("source"),
        left_n=len(l_set),
        right_n=len(r_set),
        intersection_n=common_n,
        only_left_n=only_l,
        only_right_n=only_r,
        left_sample_sha256=l_rehash,
        right_sample_sha256=r_rehash,
        label=label,
    )


def compute_comparison(
    left_facts: dict,
    right_facts: dict,
    *,
    table_diff: dict | None = None,
    estimation_sample_diff: dict | None = None,
) -> dict:
    """Strictly determine comparability level using VERIFIED final estimation sample keys (never raw table keys)."""
    reasons = []
    blockers = []
    warnings = []

    if not left_facts.get("reportable") or left_facts.get("main_status") != "verified":
        blockers.append("左侧轮次主结果未核验或不可报告")
    if not right_facts.get("reportable") or right_facts.get("main_status") != "verified":
        blockers.append("右侧轮次主结果未核验或不可报告")

    if left_facts.get("method_kind") != right_facts.get("method_kind"):
        blockers.append(f"估计方法不同（{left_facts.get('method_kind')} vs {right_facts.get('method_kind')}）")
    if left_facts.get("method_version") != right_facts.get("method_version"):
        warnings.append(f"方法版本不同（{left_facts.get('method_version')} vs {right_facts.get('method_version')}）")
    if left_facts.get("exposure") != right_facts.get("exposure") or left_facts.get("outcome") != right_facts.get("outcome"):
        if (
            left_facts.get("exposure") == right_facts.get("outcome")
            and left_facts.get("outcome") == right_facts.get("exposure")
        ):
            blockers.append(f"X 与 Y 方向互换（{left_facts.get('exposure')}→{left_facts.get('outcome')} vs {right_facts.get('exposure')}→{right_facts.get('outcome')}），禁止直接作差")
        else:
            blockers.append(f"变量组合不同（{left_facts.get('exposure')}→{left_facts.get('outcome')} vs {right_facts.get('exposure')}→{right_facts.get('outcome')}）")
    if left_facts.get("exposure_unit") != right_facts.get("exposure_unit") or left_facts.get("outcome_unit") != right_facts.get("outcome_unit"):
        if left_facts.get("exposure_unit") is not None or right_facts.get("exposure_unit") is not None:
            if left_facts.get("exposure_unit") != right_facts.get("exposure_unit"):
                blockers.append(f"解释变量单位不一致（{left_facts.get('exposure_unit')} vs {right_facts.get('exposure_unit')}），禁止直接计算差值")
        if left_facts.get("outcome_unit") is not None or right_facts.get("outcome_unit") is not None:
            if left_facts.get("outcome_unit") != right_facts.get("outcome_unit"):
                blockers.append(f"因变量单位不一致（{left_facts.get('outcome_unit')} vs {right_facts.get('outcome_unit')}），禁止直接计算差值")
    if left_facts.get("fixed_effects") != right_facts.get("fixed_effects"):
        blockers.append("固定效应设定不同")
    if left_facts.get("cluster") != right_facts.get("cluster"):
        blockers.append("聚类标准误设定不同")

    sample_changed = False
    sample_evidence_verified = False
    if left_facts.get("sample_filter") != right_facts.get("sample_filter"):
        sample_changed = True
        warnings.append(f"样本筛选条件变化（'{left_facts.get('sample_filter') or '无'}' vs '{right_facts.get('sample_filter') or '无'}'）")
    if left_facts.get("key_filters") != right_facts.get("key_filters"):
        sample_changed = True
        warnings.append("授权切片筛选范围变化")
    ls, rs = left_facts.get("sample") or {}, right_facts.get("sample") or {}
    if left_facts.get("method_kind") == "sen":
        if (ls.get("valid_obs"), ls.get("pairs")) != (rs.get("valid_obs"), rs.get("pairs")):
            sample_changed = True
            warnings.append(f"有效样本或配对数变化（{ls.get('valid_obs')}/{ls.get('pairs')} vs {rs.get('valid_obs')}/{rs.get('pairs')}）")
    else:
        if (ls.get("N"), ls.get("G")) != (rs.get("N"), rs.get("G")):
            sample_changed = True
            warnings.append(f"有效样本或簇数变化（N={ls.get('N')}/G={ls.get('G')} vs N={rs.get('N')}/G={rs.get('G')}）")

    # Authoritative check: FINAL ESTIMATION SAMPLE KEYS (never infer equality from N, G, pairs, or raw table keys!)
    esd = estimation_sample_diff if isinstance(estimation_sample_diff, dict) else dict(
        available=False, scope="final_estimation_sample",
        summary_code="sample_evidence_missing", same_sample_keys=None,
        reason="未提供已核验的最终估计样本键证据",
        label="最终估计样本证据不足：无法确认两侧是否使用同一批观测行。",
    )
    if esd.get("available"):
        sample_evidence_verified = True
        reasons.append(esd["label"])
        if esd.get("same_sample_keys") is not True:
            sample_changed = True
            warnings.append(esd["label"])
    else:
        warnings.append(esd.get("label") or "缺少最终估计样本键证据，不能认定样本一致。")

    if isinstance(table_diff, dict) and table_diff.get("available"):
        reasons.append(table_diff["label"])

    if blockers:
        status = "not_comparable"
        delta = None
        formula = None
        reasons.extend(blockers)
    elif sample_changed or warnings or not sample_evidence_verified:
        status = "limited_comparable"
        lv, rv = left_facts.get("estimate_value"), right_facts.get("estimate_value")
        if lv is not None and rv is not None and math.isfinite(float(lv)) and math.isfinite(float(rv)):
            delta = round(float(rv) - float(lv), 12)
            formula = f"{right_facts.get('estimate_key')}({rv}) - {left_facts.get('estimate_key')}({lv})"
        else:
            delta, formula = None, None
        reasons.extend(warnings)
    else:
        status = "directly_comparable"
        lv, rv = left_facts.get("estimate_value"), right_facts.get("estimate_value")
        if lv is not None and rv is not None and math.isfinite(float(lv)) and math.isfinite(float(rv)):
            delta = round(float(rv) - float(lv), 12)
            formula = f"{right_facts.get('estimate_key')}({rv}) - {left_facts.get('estimate_key')}({lv})"
        else:
            delta, formula = None, None
        reasons.append("估计方法、变量方向、单位、固定效应、聚类、样本筛选与最终估计样本键均一致。")

    # Factual explanation ONLY — never fabricate mechanisms, never equate raw table keys with estimation sample!
    if status == "not_comparable":
        explanation = "两侧口径或状态不可直接比较，未计算数值差；详见阻断原因。"
    elif sample_evidence_verified and esd.get("same_sample_keys") is False:
        explanation = (
            f"结果由 {left_facts.get('estimate_value')} 变为 {right_facts.get('estimate_value')}（Δ = {delta:+}），"
            f"但{esd['label']} 即使原始表主键或样本量相同，也不可认定为同样本或归因于经济机制。"
        )
    elif not sample_evidence_verified:
        explanation = (
            f"结果由 {left_facts.get('estimate_value')} 变为 {right_facts.get('estimate_value')}（Δ = {delta:+}），"
            f"但缺少完整的最终估计样本键核验证据（诚实降级为仅能有限比较）；不能声称同样本或归因于经济机制。"
        )
    elif sample_changed:
        explanation = (
            f"结果由 {left_facts.get('estimate_value')} 变为 {right_facts.get('estimate_value')}（Δ = {delta:+}），"
            "但样本范围、筛选或有效观测数发生变化；不可将差异简单归因于经济机制。"
        )
    elif isinstance(table_diff, dict) and table_diff.get("available") and table_diff.get("summary_code") == "raw_table_keys_same_values_changed":
        explanation = (
            f"在最终估计样本键一致（共 {esd['intersection_n']} 行）与相同估计口径下，结果由 "
            f"{left_facts.get('estimate_value')} 变为 {right_facts.get('estimate_value')}（Δ = {delta:+}）。"
            f"已核实数据变化：{table_diff['label']} 现实经济机制尚未证实，明确留空。"
        )
    else:
        explanation = (
            f"两侧在最终估计样本键一致（共 {esd['intersection_n']} 行）与相同口径下核验完毕"
            f"（{left_facts.get('estimate_value')} → {right_facts.get('estimate_value')}，Δ = {delta:+}）。"
            "仅陈述数据与口径事实，未证实的现实机制明确留空。"
        )

    return dict(
        schema="comparison.v1",
        status=status,
        status_label={"directly_comparable": "可直接比较", "limited_comparable": "仅能有限比较", "not_comparable": "不可比"}[status],
        left=left_facts,
        right=right_facts,
        sample_changed=sample_changed,
        sample_evidence_verified=sample_evidence_verified,
        delta=delta,
        formula=formula,
        evidence_refs=[
            dict(side="left", round_id=left_facts.get("round_id"), field=left_facts.get("estimate_key"),
                 value=left_facts.get("estimate_value"), report_sha256=left_facts.get("report_sha256")),
            dict(side="right", round_id=right_facts.get("round_id"), field=right_facts.get("estimate_key"),
                 value=right_facts.get("estimate_value"), report_sha256=right_facts.get("report_sha256")),
        ],
        estimation_sample_diff=esd,
        table_diff=table_diff,
        reasons=reasons,
        blockers=blockers,
        warnings=warnings,
        explanation=explanation,
        mechanism_explanation=None,
        mechanism_status="unverified_留空",
        generated_at=now(),
    )


def build_r4_report(project_body, round_plan, round_body, r3_detail, comparison, refs_used, events):
    """Build deterministic R4 research report with claim-level evidence citations and strict epistemic separation."""
    summ = (round_body or {}).get("summary") or {}
    r3_rep = (r3_detail or {}).get("report") or {}
    r3_rj = r3_rep.get("research_json") or {}
    mk = (round_plan or {}).get("method_kind")
    reportable = bool(summ.get("reportable")) and not bool(summ.get("quarantined"))

    ev_index = []

    def add_ev(ev_id, kind, sha_val, label, extra=None):
        entry = dict(id=ev_id, kind=kind, sha256=sha_val, label=label)
        if extra:
            entry.update(extra)
        ev_index.append(entry)
        return ev_id

    e_plan = add_ev("ev_r4_plan", "r4_round_plan_v1", digest(round_plan or {}), "冻结 R4 轮次差异计划")
    e_r3 = add_ev("ev_r3_report", "r3_report_v1", r3_rep.get("report_sha256") or digest(r3_rj), "关联不可变 R3 报告")
    e_ev = add_ev("ev_r4_events", "r4_event_log", digest(events), f"R4 协同事件日志（{len(events)} 条）")
    e_cmp = None
    if isinstance(comparison, dict):
        e_cmp = add_ev("ev_comparison", "comparison_v1", digest(comparison), f"跨轮次比较（{comparison.get('status_label')}）")

    claims = []
    if reportable and mk == "sen":
        claims.append(dict(
            schema="claim.v1",
            id="clm_sen_slope",
            epistemic_type="empirical_fact",
            label="受控 Sen 斜率（中位数配对斜率）",
            value=summ.get("sen_slope"),
            unit="slope",
            evidence_ref=[e_r3],
            source_field="sen_slope",
            boundary="仅描述性配对斜率，不构建置信区间，不构成因果识别。",
        ))
    elif reportable and mk == "twfe":
        core = summ.get("core") or {}
        claims.append(dict(
            schema="claim.v1",
            id="clm_twfe_beta",
            epistemic_type="empirical_fact",
            label="核心系数 β（Stata 18 主估计）",
            value=core.get("b"),
            evidence_ref=[e_r3],
            source_field="core.b",
            boundary="条件关联（企业×年份双向固定效应，企业聚类 CR1），不证明因果效应；保留不显著结果。",
        ))
    if isinstance(comparison, dict) and comparison.get("delta") is not None:
        claims.append(dict(
            schema="claim.v1",
            id="clm_delta",
            epistemic_type="empirical_fact",
            label="跨轮次数值差 Δ",
            value=comparison["delta"],
            formula=comparison.get("formula"),
            evidence_ref=[e_cmp, e_r3],
            boundary=comparison.get("explanation"),
        ))

    # Literature quotes vs theory hypotheses cleanly separated!
    lit_quotes = []
    theory_notes = []
    for ref in refs_used or []:
        ev_id = add_ev(
            f"ev_ref_{ref['id'][:8]}",
            f"reference_{ref.get('role')}",
            ref.get("content_sha256"),
            f"{ref.get('title')} V{ref.get('version')}",
            extra={"page": ref.get("page"), "paragraph": ref.get("paragraph"), "extractor": ref.get("extractor")},
        )
        quote_obj = dict(
            ref_id=ref["id"],
            title=ref.get("title"),
            version=ref.get("version"),
            page=ref.get("page"),
            paragraph=ref.get("paragraph"),
            excerpt=ref.get("excerpt") or "",
            extractor=ref.get("extractor"),
            content_sha256=ref.get("content_sha256"),
            inert_source_only=bool(ref.get("inert_source_only")),
            evidence_ref=[ev_id],
        )
        if ref.get("role") == "literature":
            lit_quotes.append(dict(quote_obj, epistemic_type="literature_quote"))
        elif ref.get("role") == "theory":
            theory_notes.append(dict(quote_obj, epistemic_type="theory_hypothesis"))

    review_ex = summ.get("review_execution")
    if isinstance(review_ex, dict) and review_ex.get("receipt_hash"):
        add_ev("ev_r4_review_exec", "r4_review_execution", review_ex["receipt_hash"], f"协作审阅执行回执（{review_ex.get('tool')}）")

    lines = [
        f"# 项目轮次报告 · {project_body.get('title')} · R{round_body.get('round_no', 1)}",
        "",
        f"- **研究目标**：{(round_plan or {}).get('raw_goal') or ''}",
        f"- **轮次 / 唯一 R3 任务 / R2 运行**：`{round_body.get('id')}` / `{round_body.get('r3_task_id') or '—'}` / `{round_body.get('r2_run_id') or '—'}`",
        f"- **状态**：`{round_body.get('phase')}` · 主结果 `{summ.get('main_status')}` · 辅助 `{summ.get('aux_status')}` · 审阅 `{summ.get('review_status')}`",
        f"- **接纳状态**：未经人工正式接纳（`accepted=false`）",
        "",
    ]
    if reportable and mk == "sen":
        smp = summ.get("sample") or {}
        lines.extend([
            "## 实证事实（受控 Sen 斜率）", "",
            f"- Sen 斜率：`{summ.get('sen_slope')}` · 有效观测：`{smp.get('valid_obs')}` · 配对：`{smp.get('pairs')}`",
            "",
        ])
    elif reportable and mk == "twfe":
        core = summ.get("core") or {}
        smp = summ.get("sample") or {}
        lines.extend([
            "## 实证事实（Stata 18 主估计）", "",
            f"- 核心系数 β：`{core.get('b')}` · SE：`{core.get('se')}` · p：`{core.get('p')}`（{summ.get('direction')} · {summ.get('significance')}）",
            f"- 样本：N={smp.get('N')} / G={smp.get('G')} · 形式证明：未证明",
            "",
        ])
    else:
        lines.extend([
            "## 诊断状态（无完整可报告结论）", "",
            f"- 原因：{summ.get('headline_reason') or round_body.get('terminal_reason') or '任务未完成或结果隔离'}",
            "",
        ])
    if isinstance(comparison, dict):
        esd = comparison.get("estimation_sample_diff") or {}
        td = comparison.get("table_diff") or {}
        lines.extend([
            f"## 跨轮次比较（{comparison.get('status_label')}）", "",
            f"- 上轮：`{comparison['left'].get('estimate_value')}`（V{comparison['left'].get('snapshot_version')}） · 本轮：`{comparison['right'].get('estimate_value')}`（V{comparison['right'].get('snapshot_version')}） · Δ：`{comparison.get('delta')}`",
            f"- 公式：`{comparison.get('formula') or '不可比，未计算'}`",
            f"- 最终估计样本核对：{esd.get('label') or '最终估计样本证据不足'}",
        ])
        if td.get("available"):
            lines.append(f"- 原始授权表范围（参考）：{td.get('label')}")
        lines.extend([
            f"- 数据/口径事实：{comparison.get('explanation')}",
            f"- 现实经济机制解释：**未证实，明确留空**",
            "",
        ])
    if lit_quotes:
        lines.extend(["## 文献原话（只读来源）", ""])
        for q in lit_quotes:
            flag = "（含惰性指令文本，已忽略）" if q["inert_source_only"] else ""
            lines.append(f"- {q['title']} V{q['version']} · 第 {q['page']} 页{flag}：`{q['excerpt'][:200]}`")
        lines.append("")
    if theory_notes:
        lines.extend(["## 理论假说（待验证，非实证结论）", ""])
        for t in theory_notes:
            lines.append(f"- {t['title']} V{t['version']} · 第 {t['page']} 页第 {t['paragraph']} 段：`{t['excerpt'][:200]}`")
        lines.append("")
    lines.extend([
        "## 局限与声明", "",
        "- 仅基于本机隔离虚构 A0 资料；不推断未证实的因果或经济机制，不隐瞒负向/不显著/失败结果。",
        "- 形式证明（Lean）：未证明（未运行）。",
    ])
    report_md = "\n".join(lines) + "\n"
    research_json = dict(
        schema="r4_report.v1",
        generated_at=now(),
        project_id=project_body.get("id"),
        round_id=round_body.get("id"),
        round_no=round_body.get("round_no"),
        parent_round_id=round_body.get("parent_round_id"),
        r3_task_id=round_body.get("r3_task_id"),
        r2_run_id=round_body.get("r2_run_id"),
        phase=round_body.get("phase"),
        reportable=reportable,
        accepted=False,
        method_kind=mk,
        epistemic_layers=dict(
            empirical_facts=claims,
            literature_quotes=lit_quotes,
            theory_hypotheses=theory_notes,
            mechanism_explanation=None,
            identification_assumptions=(round_plan or {}).get("identification_boundary"),
            formal_proof="未证明",
        ),
        sample=summ.get("sample"),
        core=summ.get("core"),
        sen_slope=summ.get("sen_slope"),
        loo=summ.get("loo"),
        comparison=comparison,
        review_decision=summ.get("review_decision"),
        review_execution=review_ex,
        main_status=summ.get("main_status"),
        aux_status=summ.get("aux_status"),
        review_status=summ.get("review_status"),
        warnings=summ.get("warnings") or [],
    )
    evidence_index = dict(
        schema="r4_evidence_index.v1",
        project_id=project_body.get("id"),
        round_id=round_body.get("id"),
        entries=ev_index,
    )
    return dict(
        report_md=report_md,
        research_json=research_json,
        evidence_index=evidence_index,
        comparison=comparison,
        claims=claims,
        report_sha256=digest(research_json),
    )
