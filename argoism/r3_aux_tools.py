"""R3-R1 Group C: Real read-only auxiliary diagnostic tool registry and shared host executor.

Strictly separated from pre-registered mandatory leave-one-entity-out (loo.twfe.v1).
All entry modes (builtin / managed / qwen_local / external_mcp) share this exact menu and executor:
selection NEVER substitutes for actual host execution, verifiable output, and receipt checking.
"""
import csv
import io
import math
import statistics
import time

from argoism.core import digest, now
from argoism import r3_contracts as rc, research_checks

TOOL_VERSION = "1.0"


def _reconcile_missing_and_singletons(canon_bytes, r2_detail, summary):
    """Independently reconcile canonical rows, missing drops, singleton pruning rounds, N, and G."""
    smp = summary.get("sample") or {}
    st_payload = ((r2_detail.get("results") or {}).get("Stata") or {}).get("payload") or {}
    st_keys = st_payload.get("keys") or []
    # Count raw rows directly from authorized canonical CSV bytes
    reader = csv.DictReader(io.StringIO(canon_bytes.decode("utf-8")))
    csv_rows = list(reader)
    raw_count = len(csv_rows)
    numeric_cols = [c for c in (reader.fieldnames or []) if c not in ("_argo_id", "_argo_year")]
    complete_count = 0
    for row in csv_rows:
        ok = True
        for c in numeric_cols:
            v = str(row.get(c) or "").strip()
            if not v:
                ok = False
                break
            try:
                if not math.isfinite(float(v)):
                    ok = False
                    break
            except ValueError:
                ok = False
                break
        if ok:
            complete_count += 1
    miss_dropped = raw_count - complete_count
    rounds = list(smp.get("rounds") or [])
    sing_dropped = sum(int(x) for x in rounds)
    reconciled_n = complete_count - sing_dropped
    unique_g = len({k[0] for k in st_keys}) if st_keys else None
    n_match = (reconciled_n == smp.get("N") and len(st_keys) == smp.get("N"))
    g_match = (unique_g == smp.get("G"))
    rounds_ok = all(isinstance(x, int) and x > 0 for x in rounds)
    verdict = "ok" if (n_match and g_match and rounds_ok) else "mismatch"
    return dict(
        raw_rows=raw_count,
        complete_rows=complete_count,
        missing_dropped=miss_dropped,
        singleton_rounds=rounds,
        singleton_dropped=sing_dropped,
        reconciled_N=reconciled_n,
        reported_N=smp.get("N"),
        unique_entities_G=unique_g,
        reported_G=smp.get("G"),
        checks=dict(n_reconciled=n_match, g_reconciled=g_match, rounds_positive=rounds_ok),
        verdict=verdict,
        conclusion=(
            f"勾稽通过：{raw_count} → 完整 {complete_count}（缺失 −{miss_dropped}）→ {len(rounds)} 轮单例（−{sing_dropped}）→ N={reconciled_n} / G={unique_g}。"
            if verdict == "ok"
            else f"勾稽存在差异：重算 N={reconciled_n} / G={unique_g}，主结果记录 N={smp.get('N')} / G={smp.get('G')}。"
        ),
    )


def _verify_dual_engine_sample_summary(r2_detail, summary):
    """Independently cross-check Stata vs Python key sets, clusters, df, years, base, and 50-item margin."""
    st_pl = ((r2_detail.get("results") or {}).get("Stata") or {}).get("payload") or {}
    py_pl = ((r2_detail.get("results") or {}).get("Python") or {}).get("payload") or {}
    st_set = {(str(k[0]), int(k[1])) for k in (st_pl.get("keys") or [])}
    py_set = {(str(k[0]), int(k[1])) for k in (py_pl.get("keys") or [])}
    st_only = len(st_set - py_set)
    py_only = len(py_set - st_set)
    st_g = len({k[0] for k in st_set})
    py_g = len({k[0] for k in py_set})
    df_val = (summary.get("sample") or {}).get("df")
    df_ok = (df_val == st_g - 1) if (df_val is not None and st_g > 0) else False
    items = summary.get("items") or []
    margins = []
    for it in items:
        sv, pv = float(it["stata"]), float(it["python"])
        diff = abs(sv - pv)
        lim = 1e-8 + 1e-6 * max(abs(sv), abs(pv))
        margins.append(diff / lim if lim > 0 else 0.0)
    max_ratio = max(margins) if margins else None
    keys_equal = (st_only == 0 and py_only == 0 and len(st_set) == len(py_set) and len(st_set) > 0)
    all_within = (max_ratio is not None and max_ratio <= 1.0)
    verdict = "ok" if (keys_equal and st_g == py_g and df_ok and all_within) else "mismatch"
    return dict(
        stata_N=len(st_set),
        python_N=len(py_set),
        stata_only_count=st_only,
        python_only_count=py_only,
        stata_G=st_g,
        python_G=py_g,
        df=df_val,
        df_equals_g_minus_1=df_ok,
        base_year=(summary.get("sample") or {}).get("base"),
        items_checked=len(items),
        max_diff_to_tolerance_ratio=round(max_ratio, 10) if max_ratio is not None else None,
        median_diff_to_tolerance_ratio=round(statistics.median(margins), 10) if margins else None,
        verdict=verdict,
        conclusion=(
            f"双引擎样本键完全一致（N={len(st_set)} / G={st_g}，df=G−1={df_val}），{len(items)} 项最大误差仅占容差 {max_ratio:.3e}。"
            if verdict == "ok"
            else f"双引擎摘要存在不一致（stata_only={st_only}, python_only={py_only}, df_ok={df_ok}）。"
        ),
    )


def _load_filtered_sen_xy(payload_bytes, outcome, exposure, sample_filter):
    flt, err = research_checks.parse_sample_filter(sample_filter or "")
    if err:
        raise ValueError(err)
    rows = list(csv.DictReader(io.StringIO(payload_bytes.decode("utf-8-sig"))))
    total_rows = len(rows)
    xs, ys = [], []
    dropped_filter = 0
    dropped_missing = 0
    for row in rows:
        if flt:
            raw_f = str(row.get(flt["column"]) or "").strip()
            if not raw_f:
                dropped_filter += 1
                continue
            try:
                fv = float(raw_f)
            except ValueError:
                dropped_filter += 1
                continue
            op, rhs = flt["op"], float(flt["value"])
            matched = (
                (op == ">=" and fv >= rhs)
                or (op == "<=" and fv <= rhs)
                or (op == ">" and fv > rhs)
                or (op == "<" and fv < rhs)
                or (op == "==" and fv == rhs)
                or (op == "!=" and fv != rhs)
            )
            if not matched:
                dropped_filter += 1
                continue
        rx = str(row.get(exposure) or "").strip()
        ry = str(row.get(outcome) or "").strip()
        if not rx or not ry:
            dropped_missing += 1
            continue
        try:
            xv, yv = float(rx), float(ry)
        except ValueError:
            dropped_missing += 1
            continue
        if not (math.isfinite(xv) and math.isfinite(yv)):
            dropped_missing += 1
            continue
        xs.append(xv)
        ys.append(yv)
    return total_rows, dropped_filter, dropped_missing, xs, ys


def _audit_sen_pair_coverage(payload_bytes, outcome, exposure, sample_filter, r2_detail):
    total_rows, dropped_filter, dropped_missing, xs, _ys = _load_filtered_sen_xy(
        payload_bytes, outcome, exposure, sample_filter,
    )
    n = len(xs)
    possible = n * (n - 1) // 2
    tied_x = 0
    for i in range(n):
        for j in range(i + 1, n):
            if xs[i] == xs[j]:
                tied_x += 1
    effective = possible - tied_x
    r2_pl = ((r2_detail.get("results") or {}).get("Python") or {}).get("payload") or {}
    r2_pairs = r2_pl.get("pairs")
    r2_valid = r2_pl.get("valid_obs")
    match_obs = (n == r2_valid)
    match_pairs = (effective == r2_pairs)
    verdict = "ok" if (match_obs and match_pairs and effective > 0) else "mismatch"
    return dict(
        total_rows=total_rows,
        dropped_by_filter=dropped_filter,
        dropped_missing=dropped_missing,
        valid_obs=n,
        possible_pairs=possible,
        tied_x_pairs_excluded=tied_x,
        effective_pairs=effective,
        reported_valid_obs=r2_valid,
        reported_pairs=r2_pairs,
        checks=dict(valid_obs_match=match_obs, pairs_match=match_pairs),
        verdict=verdict,
        conclusion=(
            f"配对覆盖一致：总行数 {total_rows} → 有效 {n} 行（筛选 −{dropped_filter}，缺失 −{dropped_missing}），总组合 {possible} 对，剔除同值 X {tied_x} 对，有效配对 {effective} 对。"
            if verdict == "ok"
            else f"配对覆盖不一致：重算 valid={n}/pairs={effective}，R2 记录 valid={r2_valid}/pairs={r2_pairs}。"
        ),
    )


def _quantile(sorted_vals, q):
    if not sorted_vals:
        return None
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return round(sorted_vals[lo], 6)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo), 6)


def _summarize_sen_distribution(payload_bytes, outcome, exposure, sample_filter):
    total_rows, dropped_filter, dropped_missing, xs, ys = _load_filtered_sen_xy(
        payload_bytes, outcome, exposure, sample_filter,
    )
    sx, sy = sorted(xs), sorted(ys)
    x_spread = (sx[-1] - sx[0]) if sx else 0.0
    y_spread = (sy[-1] - sy[0]) if sy else 0.0
    verdict = "ok" if (len(sx) >= 2 and x_spread > 0) else "mismatch"
    return dict(
        valid_obs=len(sx),
        dropped_by_filter=dropped_filter,
        dropped_missing=dropped_missing,
        exposure_stats=dict(
            min=_quantile(sx, 0.0), p25=_quantile(sx, 0.25), median=_quantile(sx, 0.5),
            p75=_quantile(sx, 0.75), max=_quantile(sx, 1.0), zero_spread=(x_spread == 0),
        ),
        outcome_stats=dict(
            min=_quantile(sy, 0.0), p25=_quantile(sy, 0.25), median=_quantile(sy, 0.5),
            p75=_quantile(sy, 0.75), max=_quantile(sy, 1.0), zero_spread=(y_spread == 0),
        ),
        verdict=verdict,
        conclusion=(
            f"匿名分布核对通过（N={len(sx)}）：X 中位数 {_quantile(sx, 0.5)} [{_quantile(sx, 0.0)}, {_quantile(sx, 1.0)}]，Y 中位数 {_quantile(sy, 0.5)} [{_quantile(sy, 0.0)}, {_quantile(sy, 1.0)}]。"
            if verdict == "ok"
            else "自变量跨度为零或有效观测不足，无法稳定计算 Sen 斜率。"
        ),
    )


def expected_input_digest(method_kind, tool_name, view_hash, r2_run_id, tool_version=TOOL_VERSION):
    """Canonical input digest shared by producer and independent receipt verifier."""
    return digest({
        "method_kind": method_kind,
        "tool": tool_name,
        "version": tool_version,
        "view_hash": view_hash,
        "r2_run_id": r2_run_id,
    })


def verify_aux_execution_receipt(
    exec_rec,
    *,
    expected_method_kind,
    expected_tool,
    expected_view_hash,
    expected_r2_run_id,
    expected_version=TOOL_VERSION,
):
    """Independently verify an auxiliary tool execution receipt against approved plan & run context.

    Never trusts self-reported status or receipt_hash. Returns (ok: bool, reason: str, details: dict).
    """
    if not isinstance(exec_rec, dict):
        return False, "回执体格式无效（非字典对象）", {"code": "invalid_type"}
    required = (
        "schema", "tool", "tool_version", "method_kind", "status",
        "verdict", "input_digest", "output_digest", "evidence_id",
        "receipt_hash", "result",
    )
    missing = [k for k in required if k not in exec_rec or exec_rec.get(k) is None or exec_rec.get(k) == ""]
    if missing:
        return False, f"回执缺少必需字段：{','.join(missing)}", {"code": "missing_fields", "missing": missing}
    if exec_rec.get("schema") != "r3_aux_execution.v1":
        return False, f"回执 schema 不匹配：{exec_rec.get('schema')}", {"code": "schema_mismatch"}
    if exec_rec.get("evidence_id") != "ev_aux_exec":
        return False, f"回执证据编号不匹配：{exec_rec.get('evidence_id')}", {"code": "evidence_id_mismatch"}
    if exec_rec.get("method_kind") != expected_method_kind:
        return False, f"回执方法与计划不一致（期望 {expected_method_kind}，实际 {exec_rec.get('method_kind')}）", {"code": "method_mismatch"}
    menu = rc.aux_menu_for(expected_method_kind)
    if exec_rec.get("tool") != expected_tool or expected_tool not in menu:
        return False, f"回执工具与已选动作不一致（期望 {expected_tool}，实际 {exec_rec.get('tool')}）", {"code": "tool_mismatch"}
    if exec_rec.get("tool_version") != expected_version:
        return False, f"回执工具版本不一致（期望 {expected_version}，实际 {exec_rec.get('tool_version')}）", {"code": "version_mismatch"}
    if not isinstance(exec_rec.get("safe_summary", ""), str):
        return False, "回执摘要说明字段类型非法", {"code": "summary_type_invalid"}

    exp_in = expected_input_digest(
        expected_method_kind, expected_tool, expected_view_hash, expected_r2_run_id, expected_version,
    )
    if exec_rec.get("input_digest") != exp_in:
        return False, "输入摘要与本次批准的运行及数据投影不符", {"code": "input_digest_mismatch", "expected": exp_in, "actual": exec_rec.get("input_digest")}

    res_obj = exec_rec.get("result")
    if not isinstance(res_obj, dict):
        return False, "回执 result 字段非有效对象", {"code": "result_invalid"}
    verdict = exec_rec.get("verdict")
    status = exec_rec.get("status")
    if res_obj.get("verdict") != verdict:
        return False, f"回执结论（{verdict}）与结果体 verdict（{res_obj.get('verdict')}）矛盾", {"code": "verdict_mismatch"}
    if not ((verdict == "ok" and status == "succeeded") or (verdict == "mismatch" and status == "failed")):
        return False, f"回执 status（{status}）与 verdict（{verdict}）对应关系非法", {"code": "status_verdict_mismatch"}

    try:
        exp_out = digest(res_obj)
    except (TypeError, ValueError):
        return False, "回执结果包含非有限数值或无法序列化的字段", {"code": "result_unserializable"}
    if exec_rec.get("output_digest") != exp_out:
        return False, "结果输出摘要重算不一致（结果体可能已变更）", {"code": "output_digest_mismatch", "expected": exp_out, "actual": exec_rec.get("output_digest")}

    exp_receipt = digest({
        "tool": expected_tool,
        "version": expected_version,
        "status": status,
        "input_digest": exp_in,
        "output_digest": exp_out,
    })
    if exec_rec.get("receipt_hash") != exp_receipt:
        return False, "回执摘要重算不一致", {"code": "receipt_hash_mismatch", "expected": exp_receipt, "actual": exec_rec.get("receipt_hash")}
    return True, "", {"input_digest": exp_in, "output_digest": exp_out, "receipt_hash": exp_receipt}


def execute_aux_tool(method_kind, tool_name, context):
    """Unified validated host execution dispatcher for approved auxiliary diagnostic tools."""
    menu = rc.aux_menu_for(method_kind)
    if tool_name not in menu:
        raise ValueError(f"未获准或与方法 {method_kind} 不匹配的辅助工具：{tool_name}")
    started = now()
    t0 = time.monotonic()
    input_digest = expected_input_digest(
        method_kind, tool_name, context.get("view_hash"), context.get("r2_run_id"), TOOL_VERSION,
    )
    if tool_name == "reconcile_missing_and_singletons":
        result = _reconcile_missing_and_singletons(context["canon_bytes"], context["r2_detail"], context["summary"])
    elif tool_name == "verify_dual_engine_sample_summary":
        result = _verify_dual_engine_sample_summary(context["r2_detail"], context["summary"])
    elif tool_name == "audit_sen_pair_coverage":
        result = _audit_sen_pair_coverage(
            context["payload_bytes"], context["outcome"], context["exposure"],
            context.get("sample_filter") or "", context["r2_detail"],
        )
    elif tool_name == "summarize_sen_distribution":
        result = _summarize_sen_distribution(
            context["payload_bytes"], context["outcome"], context["exposure"],
            context.get("sample_filter") or "",
        )
    else:
        raise ValueError(f"未知辅助工具：{tool_name}")
    elapsed_ms = round((time.monotonic() - t0) * 1000, 2)
    output_digest = digest(result)
    status = "succeeded" if result.get("verdict") == "ok" else "failed"
    rec = dict(
        schema="r3_aux_execution.v1",
        tool=tool_name,
        tool_label=rc.AUX_TOOL_LABELS.get(tool_name, tool_name),
        tool_version=TOOL_VERSION,
        method_kind=method_kind,
        status=status,
        verdict=result.get("verdict"),
        input_digest=input_digest,
        output_digest=output_digest,
        evidence_id="ev_aux_exec",
        start=started,
        end=now(),
        elapsed_ms=elapsed_ms,
        result=result,
        safe_summary=result.get("conclusion"),
    )
    rec["receipt_hash"] = digest({
        "tool": tool_name, "version": TOOL_VERSION, "status": status,
        "input_digest": input_digest, "output_digest": output_digest,
    })
    return rec
