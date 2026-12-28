"""Host-implemented deterministic sample selection and declarative checks for A0 research workflows.

Strictly prohibits loading or executing code from Skill/extension text files.
"""
from collections import Counter
import csv
import io
import json
import math
import re
import statistics

from argoism.core import digest

VALIDATOR_VERSION = "checks.v2.1"
VALIDATOR_SCOPE = "受控探索（Sen 斜率 1.0）"
CONTROLLED_TEMPLATE_ID = "a0_panel_sen_v1"
KEY_CODEC_VERSION = "r2.key_codec.v2"
NUMERIC_REVERIFY_MAX_PAIRS = 50_000
_SUPPORTED_KEY_TYPES = {"integer", "string"}
_KEY_INT_RE = re.compile(r"-?(?:0|[1-9][0-9]*)")

KNOWN_CHECKS = {"log", "missing_summary", "zero_variance_guard", "xtreg", "table"}
KNOWN_RULES = {
    "log-verification-protocol:no-log-no-claim",
    "panel-data:xtset-xtreg-fe",
    "stata-gotchas:missing-plus-infinity",
    "example:panel-missing-check",
    "example:zero-variance-guard",
}
ALLOWED_CONTROLLED_ESTIMATORS = {
    "Sen slope": ("sen_slope", "1.0"),
    "Sen 斜率": ("sen_slope", "1.0"),
    "sen_slope": ("sen_slope", "1.0"),
}

# Bounded single-pass pairwise Sen limits (~48 B/pair, <= 2M pairs within 45s/memory budget; no silent subsampling)
MAX_SEN_OBS = 2000
MAX_SEN_PAIRS = 2_000_000

_MISSING_TOKENS = {"", ".", "na", "nan", "null", "none", "inf", "-inf"}
_EMPTY_FILTER_TOKENS = {"", "全部观测", "全部非缺失观测", "无过滤"}
_COL_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff.-]+$")
_SINGLE_NUM_FILTER_RE = re.compile(
    r"^\s*([A-Za-z0-9_\u4e00-\u9fff.-]+)\s*(>=|<=|!=|==|>|<)\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*$"
)


def normalize_eol(src):
    if not isinstance(src, str):
        return ""
    return src.replace("\r\n", "\n").replace("\r", "\n")


def canonical_estimator(estimator):
    """Return (estimator_id, estimator_version) if supported by controlled A0 template, else raise ValueError."""
    est = str(estimator or "").strip()
    if est not in ALLOWED_CONTROLLED_ESTIMATORS:
        raise ValueError(
            f"首版受控研究模板仅支持单变量 Sen slope（Sen 斜率 v1.0），不支持「{est or '空'}」；"
            "若需使用其他方法请在高级自由模式自行编写并按未核验运行"
        )
    return ALLOWED_CONTROLLED_ESTIMATORS[est]


def _try_float(val):
    if val is None or isinstance(val, bool):
        return False, None
    s = str(val).strip()
    if s.lower() in _MISSING_TOKENS:
        return False, None
    try:
        num = float(s)
    except ValueError:
        return False, None
    if not math.isfinite(num):
        return False, None
    return True, num


def canonical_sample_label(sample_filter):
    """Single canonical descriptive label derived solely from structured sample_filter."""
    flt = str(sample_filter or "").strip()
    if flt in _EMPTY_FILTER_TOKENS:
        return "全获准范围"
    return f"按条件筛选 ({flt})"


def _is_num_real(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _is_int_exact(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _parse_key_val(raw, ktype=None):
    s = "" if raw is None else str(raw).strip()
    if not s:
        raise ValueError("主键字段存在空值")
    if ktype == "string":
        return str(raw)
    if ktype == "integer":
        if _KEY_INT_RE.fullmatch(s) and len(s) <= 18:
            return int(s)
        raise ValueError(f"整数主键格式无效（不允许前导零或非整数）：{s}")
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    return s


def _validate_key_types(key_fields, key_types):
    if key_types is None:
        return None, None
    if not key_fields or len(key_types) != len(key_fields):
        return None, "主键类型清单与主键数量不一致"
    clean = [str(t).strip() for t in key_types]
    bad = [f"{kf}({kt})" for kf, kt in zip(key_fields, clean) if kt not in _SUPPORTED_KEY_TYPES]
    if bad:
        return None, f"受控研究不支持的主键类型：{'、'.join(bad)}"
    return clean, None


def parse_sample_filter(sample_filter):
    """Strictly parse empty or single-column finite numeric comparison; reject compound/suffix/eval syntax."""
    if sample_filter is None:
        return None, None
    if isinstance(sample_filter, dict):
        allowed_keys = {"column", "op", "value"}
        if not set(sample_filter) <= allowed_keys:
            return None, "结构化样本过滤条件包含未知键"
        col = str(sample_filter.get("column") or "").strip()
        op = str(sample_filter.get("op") or "").strip()
        val = sample_filter.get("value")
        if not col or not _COL_RE.fullmatch(col) or op not in (">=", "<=", ">", "<", "==", "!="):
            return None, "结构化样本过滤条件仅支持单列与 >=, <=, >, <, ==, != 比较"
        ok, num = _try_float(val)
        if not ok:
            return None, "结构化样本过滤值必须为有限数值"
        return dict(column=col, op=op, value=num), None
    if not isinstance(sample_filter, str):
        return None, "样本筛选条件格式无效，请使用字符串比较式或留空"
    text = sample_filter.strip()
    if text in _EMPTY_FILTER_TOKENS:
        return None, None
    m = _SINGLE_NUM_FILTER_RE.match(text)
    if not m:
        return None, (
            f"样本筛选表达式不支持或语法无效：「{text}」。"
            "仅支持单列单条件有限数值比较（示例：period >= 2020 或 year == 2022），"
            "不支持复合逻辑（and/or/&&）、括号、单位后缀或非有限数值。"
        )
    col, op, raw_num = m.group(1), m.group(2), m.group(3)
    ok, num = _try_float(raw_num)
    if not ok or not _COL_RE.fullmatch(col):
        return None, f"样本筛选字段名或数值无效：「{text}」"
    return dict(column=col, op=op, value=num), None


def _matches_filter(row, spec):
    if spec is None:
        return True
    ok_c, num_c = _try_float(row.get(spec["column"]))
    ok_t, num_t = _try_float(spec["value"])
    if not ok_c or not ok_t:
        return False
    op = spec["op"]
    if op == ">=":
        return num_c >= num_t
    if op == "<=":
        return num_c <= num_t
    if op == ">":
        return num_c > num_t
    if op == "<":
        return num_c < num_t
    if op == "==":
        return num_c == num_t
    return num_c != num_t


def _resolve_key_fields(fieldnames, key_fields):
    if key_fields is not None:
        kf = [str(k).strip() for k in key_fields if str(k).strip()]
        return kf, len(kf) != 2 or any(k not in fieldnames for k in kf)
    if all(k in fieldnames for k in ("code", "year")):
        return ["code", "year"], False
    return [], False


def _exposure_pair_stats(valid_rows, exposure):
    """Compute distinct exposure count and exact pair decomposition once in O(n) with normalized finite float semantics."""
    obs = len(valid_rows)
    total_comb = obs * (obs - 1) // 2
    if obs == 0 or not exposure:
        return dict(
            distinct_exposure=0,
            total_combinations=total_comb,
            equal_x_pairs=0,
            valid_pairs=0,
            variance=None,
        )
    xs = [0.0 if v == 0.0 else float(v) for r in valid_rows for v in (r[exposure],)]
    freq = Counter(xs)
    distinct = len(freq)
    equal_x = sum(cnt * (cnt - 1) // 2 for cnt in freq.values())
    valid_pairs = total_comb - equal_x
    var = 0.0 if distinct <= 1 else statistics.pvariance(xs)
    return dict(
        distinct_exposure=distinct,
        total_combinations=total_comb,
        equal_x_pairs=equal_x,
        valid_pairs=valid_pairs,
        variance=var,
    )


def _get_pair_stats(sample):
    """Return cached pair statistics on host sample dict, computing once only if absent."""
    ps = sample.get("pair_stats")
    if isinstance(ps, dict):
        return ps
    ps = _exposure_pair_stats(sample.get("valid_rows") or [], sample.get("exposure"))
    sample["pair_stats"] = ps
    return ps


def select_valid_sample(raw_csv, *, outcome, exposure, controls=None, sample_filter=None, key_fields=None, key_types=None):
    """Single deterministic sample-filter, typed-key identity, and complete-case selection."""
    text = raw_csv.decode("utf-8-sig") if isinstance(raw_csv, (bytes, bytearray)) else str(raw_csv or "")
    reader = csv.DictReader(io.StringIO(text))
    fieldnames = list(reader.fieldnames or [])
    if not fieldnames:
        return dict(ok=False, error="empty_csv", reason="输入 CSV 缺少表头或为空", fieldnames=[],
                    required_cols=[], outcome=outcome, exposure=exposure, controls=[],
                    key_fields=list(key_fields or []), key_types=list(key_types) if key_types is not None else None,
                    sample_filter=sample_filter, raw_rows=0,
                    filtered_rows=0, valid_obs=0, dropped_missing_rows=0, per_column_missing={},
                    valid_rows=[], valid_keys=[], sample_sha256=None)

    ctrl_list = [str(c).strip() for c in (controls or []) if str(c).strip()]
    req_cols = list(dict.fromkeys([str(c).strip() for c in (outcome, exposure, *ctrl_list) if c and str(c).strip()]))
    f_spec, f_err = parse_sample_filter(sample_filter)
    if f_err:
        return dict(ok=False, error="invalid_filter", reason=f_err, fieldnames=fieldnames,
                    required_cols=req_cols, outcome=outcome, exposure=exposure, controls=ctrl_list,
                    key_fields=list(key_fields or []), key_types=list(key_types) if key_types is not None else None,
                    sample_filter=sample_filter, raw_rows=0,
                    filtered_rows=0, valid_obs=0, dropped_missing_rows=0, per_column_missing={},
                    valid_rows=[], valid_keys=[], sample_sha256=None)

    resolved_keys, keys_bad = _resolve_key_fields(fieldnames, key_fields)
    if keys_bad:
        missing_k = [k for k in (key_fields or []) if k not in fieldnames]
        return dict(ok=False, error="invalid_keys", missing_columns=missing_k,
                    reason=f"双主键定义无效或输入投影缺少主键字段：{'、'.join(missing_k) or key_fields}",
                    fieldnames=fieldnames, required_cols=req_cols, outcome=outcome, exposure=exposure,
                    controls=ctrl_list, key_fields=list(key_fields or []),
                    key_types=list(key_types) if key_types is not None else None, sample_filter=sample_filter,
                    raw_rows=0, filtered_rows=0, valid_obs=0, dropped_missing_rows=0,
                    per_column_missing={}, valid_rows=[], valid_keys=[], sample_sha256=None)

    resolved_types, kt_err = _validate_key_types(resolved_keys, key_types)
    if kt_err:
        return dict(ok=False, error="unsupported_key_type", reason=kt_err, fieldnames=fieldnames,
                    required_cols=req_cols, outcome=outcome, exposure=exposure, controls=ctrl_list,
                    key_fields=resolved_keys, key_types=list(key_types) if key_types is not None else None,
                    sample_filter=sample_filter, raw_rows=0, filtered_rows=0, valid_obs=0,
                    dropped_missing_rows=0, per_column_missing={}, valid_rows=[], valid_keys=[], sample_sha256=None)

    needed_headers = list(dict.fromkeys([*req_cols, *resolved_keys, *([f_spec["column"]] if f_spec else [])]))
    missing_cols = [c for c in needed_headers if c not in fieldnames]
    if missing_cols:
        return dict(ok=False, error="missing_columns", missing_columns=missing_cols,
                    reason=f"输入数据缺少绑定字段：{'、'.join(missing_cols)}", fieldnames=fieldnames,
                    required_cols=req_cols, outcome=outcome, exposure=exposure, controls=ctrl_list,
                    key_fields=resolved_keys, key_types=resolved_types, sample_filter=sample_filter, raw_rows=0, filtered_rows=0,
                    valid_obs=0, dropped_missing_rows=0, per_column_missing={},
                    valid_rows=[], valid_keys=[], sample_sha256=None)

    raw_rows = 0
    filtered_rows = 0
    dropped_missing_rows = 0
    per_col_missing = {c: 0 for c in req_cols}
    valid_rows = []
    valid_keys = []
    seen_keys = set()

    for idx, row in enumerate(reader, 1):
        raw_rows += 1
        if resolved_keys:
            try:
                k_pair = [
                    _parse_key_val(row.get(resolved_keys[0]), resolved_types[0] if resolved_types else None),
                    _parse_key_val(row.get(resolved_keys[1]), resolved_types[1] if resolved_types else None),
                ]
            except ValueError as err:
                return dict(ok=False, error="invalid_keys", reason=str(err),
                            fieldnames=fieldnames, required_cols=req_cols, outcome=outcome,
                            exposure=exposure, controls=ctrl_list, key_fields=resolved_keys, key_types=resolved_types,
                            sample_filter=sample_filter, raw_rows=raw_rows, filtered_rows=filtered_rows,
                            valid_obs=0, dropped_missing_rows=0, per_column_missing=per_col_missing,
                            valid_rows=[], valid_keys=[], sample_sha256=None)
            k_tuple = tuple(k_pair)
            if k_tuple in seen_keys:
                return dict(ok=False, error="duplicate_key", reason=f"检测到重复面板主键：{k_pair}",
                            fieldnames=fieldnames, required_cols=req_cols, outcome=outcome,
                            exposure=exposure, controls=ctrl_list, key_fields=resolved_keys, key_types=resolved_types,
                            sample_filter=sample_filter, raw_rows=raw_rows, filtered_rows=filtered_rows,
                            valid_obs=0, dropped_missing_rows=0, per_column_missing=per_col_missing,
                            valid_rows=[], valid_keys=[], sample_sha256=None)
            seen_keys.add(k_tuple)
        else:
            k_pair = [idx]

        if not _matches_filter(row, f_spec):
            continue
        filtered_rows += 1
        parsed = {}
        row_has_missing = False
        for col in req_cols:
            ok_num, num = _try_float(row.get(col))
            if not ok_num:
                per_col_missing[col] += 1
                row_has_missing = True
            else:
                parsed[col] = num
        if row_has_missing:
            # Drop the row ONCE even if multiple required columns are missing on this row.
            dropped_missing_rows += 1
            continue
        valid_rows.append(parsed)
        valid_keys.append(k_pair)

    if resolved_keys:
        paired = sorted(zip(valid_keys, valid_rows), key=lambda item: tuple((0, x) if isinstance(x, int) and not isinstance(x, bool) else (1, str(x)) for x in item[0]))
        valid_keys = [k for k, _ in paired]
        valid_rows = [r for _, r in paired]
    valid_obs = len(valid_rows)
    pair_stats = _exposure_pair_stats(valid_rows, exposure)
    return dict(
        ok=True,
        error=None,
        reason=None,
        fieldnames=fieldnames,
        required_cols=req_cols,
        outcome=outcome,
        exposure=exposure,
        controls=ctrl_list,
        key_fields=resolved_keys,
        key_types=resolved_types,
        sample_filter=sample_filter,
        filter_spec=f_spec,
        raw_rows=raw_rows,
        filtered_rows=filtered_rows,
        valid_obs=valid_obs,
        dropped_missing_rows=dropped_missing_rows,
        per_column_missing=per_col_missing,
        valid_rows=valid_rows,
        valid_keys=valid_keys,
        pair_stats=pair_stats,
        sample_sha256=digest(valid_keys),
    )


def check_missing_summary(sample):
    """Evaluate `missing_summary` strictly from shared `select_valid_sample` output."""
    if not sample.get("ok"):
        return dict(
            check="missing_summary",
            status="failed",
            code=sample.get("error") or "invalid_input",
            reason=sample.get("reason") or "样本前置校验失败",
            metrics=dict(raw_rows=0, filtered_rows=0, valid_obs=0, dropped_missing_rows=0, per_column_missing={}),
        )
    metrics = dict(
        raw_rows=sample["raw_rows"],
        filtered_rows=sample["filtered_rows"],
        valid_obs=sample["valid_obs"],
        dropped_missing_rows=sample["dropped_missing_rows"],
        per_column_missing=dict(sample["per_column_missing"]),
        sample_sha256=sample["sample_sha256"],
    )
    if sample["filtered_rows"] == 0 or sample["valid_obs"] == 0:
        return dict(
            check="missing_summary",
            status="failed",
            code="zero_obs",
            reason=(
                f"有效观测为空 (0 条)：当前条件下匹配行 {sample['filtered_rows']} 条，"
                f"因缺失值剔除 {sample['dropped_missing_rows']} 行，不能报告检查通过"
            ),
            metrics=metrics,
        )
    return dict(
        check="missing_summary",
        status="passed",
        code="ok",
        reason=f"共 {sample['filtered_rows']} 条匹配观测，按行剔除缺失 {sample['dropped_missing_rows']} 行（多列同缺失不重复扣减），保留完整案例 {sample['valid_obs']} 条",
        metrics=metrics,
    )


def check_zero_variance_guard(sample):
    """Evaluate `zero_variance_guard` strictly from shared `select_valid_sample` output."""
    if not sample.get("ok"):
        return dict(
            check="zero_variance_guard",
            status="failed",
            code=sample.get("error") or "invalid_input",
            slope_blocked=True,
            reason=sample.get("reason") or "样本前置校验失败",
            metrics=dict(valid_obs=0, distinct_exposure=0, variance=None),
        )
    exp_col = sample.get("exposure")
    if not exp_col:
        return dict(
            check="zero_variance_guard",
            status="failed",
            code="missing_exposure",
            slope_blocked=True,
            reason="未指定解释变量 exposure，无法检验有效变异边界",
            metrics=dict(valid_obs=sample["valid_obs"], distinct_exposure=0, variance=None),
        )
    obs = sample["valid_obs"]
    if obs == 0:
        return dict(
            check="zero_variance_guard",
            status="failed",
            code="zero_obs",
            slope_blocked=True,
            reason="有效观测为空（0 条），无法检验解释变量变异或计算斜率",
            remediation="当前筛选条件或完整案例下无任何可用观测，请放宽样本筛选或更换缺失率更低的变量。",
            metrics=dict(valid_obs=0, distinct_exposure=0, variance=None),
        )
    ps = _get_pair_stats(sample)
    distinct = ps["distinct_exposure"]
    var = ps["variance"]
    if obs == 1:
        return dict(
            check="zero_variance_guard",
            status="failed",
            code="insufficient_obs",
            slope_blocked=True,
            reason=f"有效观测不足（仅 1 条完整观测，至少需要 2 条观测才可构造配对斜率；不同取值数 {distinct}）",
            remediation="当前条件下仅余 1 条观测（属于有效观测不足，非多行常量零变异），请放宽样本过滤条件后重新运行。",
            metrics=dict(valid_obs=obs, distinct_exposure=distinct, variance=0.0,
                         total_combinations=0, equal_x_pairs=0, valid_pairs=0),
        )
    if distinct <= 1:
        return dict(
            check="zero_variance_guard",
            status="failed",
            code="zero_variance",
            slope_blocked=True,
            reason=f"解释变量零变异：字段 {exp_col} 在 {obs} 条完整观测中取值恒定（不同取值数=1，方差=0），Sen 斜率不可识别",
            remediation=f"解释变量 {exp_col} 在所选样本内为零变异（所有有效行取值相同），请更换解释变量或放宽筛选范围后重新运行。",
            metrics=dict(valid_obs=obs, distinct_exposure=distinct, variance=0.0,
                         total_combinations=ps["total_combinations"], equal_x_pairs=ps["equal_x_pairs"], valid_pairs=0),
        )
    total_comb = ps["total_combinations"]
    equal_x = ps["equal_x_pairs"]
    valid_pairs = ps["valid_pairs"]
    return dict(
        check="zero_variance_guard",
        status="passed",
        code="ok",
        slope_blocked=False,
        reason=f"通过：解释变量 {exp_col} 在 {obs} 条完整观测中有 {distinct} 个不同取值（{total_comb} 组中剔除相同 X 配对 {equal_x} 组，有效计算 {valid_pairs} 对）",
        metrics=dict(valid_obs=obs, distinct_exposure=distinct, variance=var,
                     total_combinations=total_comb, equal_x_pairs=equal_x, valid_pairs=valid_pairs),
    )


def run_checks_on_sample(checks, sample, *, result=None):
    """Run deterministic host checks against a shared `select_valid_sample` output."""
    out = []
    for chk in checks:
        if chk == "missing_summary":
            out.append(check_missing_summary(sample))
        elif chk == "zero_variance_guard":
            out.append(check_zero_variance_guard(sample))
        elif chk == "log":
            res = result or {}
            has_log = bool((res.get("log") or "").strip())
            ok = bool(has_log and res.get("exit") == 0 and res.get("success") is True and res.get("receipt"))
            out.append(dict(
                check="log",
                status="passed" if ok else "failed",
                code="ok" if ok else "missing_or_failed_log",
                reason="已留存可执行标准输出日志、退出码与产物回执" if ok else "缺少有效执行日志或运行未成功返回回执",
                metrics=dict(has_log=has_log, exit=res.get("exit"), receipt=res.get("receipt")),
            ))
        elif chk in ("xtreg", "table"):
            out.append(dict(
                check=chk,
                status="not_applicable",
                code="not_applicable",
                reason=f"仅适用于 Stata xtreg 回归分支，当前探索分支不套用 {chk}",
                metrics={},
            ))
        else:
            out.append(dict(
                check=chk,
                status="unsupported",
                code="unknown_check",
                reason=f"未知检查项 {chk}：宿主未实现对应声明式校验器",
                metrics={},
            ))
    return out


def estimate_sen_resources(raw_csv, *, outcome, exposure, controls=None, sample_filter=None, key_fields=None, key_types=None):
    """Estimate pairwise Sen sample size/pairs on bounded input projection before queueing compute."""
    sample = select_valid_sample(
        raw_csv, outcome=outcome, exposure=exposure, controls=controls,
        sample_filter=sample_filter, key_fields=key_fields, key_types=key_types,
    )
    if not sample.get("ok"):
        return dict(ok=False, error=sample.get("error"), reason=sample.get("reason"))
    valid_obs = sample["valid_obs"]
    max_pairs = _get_pair_stats(sample)["total_combinations"]
    exceeds = valid_obs > MAX_SEN_OBS or max_pairs > MAX_SEN_PAIRS
    est = dict(
        ok=not exceeds,
        raw_rows=sample["raw_rows"],
        filtered_rows=sample["filtered_rows"],
        valid_obs=valid_obs,
        dropped_missing_rows=sample["dropped_missing_rows"],
        max_pairs=max_pairs,
        max_obs_limit=MAX_SEN_OBS,
        max_pairs_limit=MAX_SEN_PAIRS,
        estimated_memory_mb=round((max_pairs * 48) / (1024 * 1024), 2),
        basis=f"O(N²) 全配对无抽样上限（单次最多 {MAX_SEN_OBS} 条完整观测 / {MAX_SEN_PAIRS:,} 对）",
    )
    if exceeds:
        est["reason"] = (
            f"受控 Sen 斜率计算规模超限：当前样本将产生 {valid_obs} 条完整观测与 {max_pairs:,} 组配对，"
            f"超过安全执行上限（{MAX_SEN_OBS} 条 / {MAX_SEN_PAIRS:,} 对）。禁止静默抽样或截取，"
            "请缩小样本筛选条件或限定授权时间范围后重试。"
        )
    return est


def controlled_a0_program(*, outcome, exposure, controls=None, sample_filter=None,
                          estimator="Sen slope", key_fields=None, key_types=None, spec_digest=None):
    """Generate host-controlled deterministic A0 Python exploratory script from canonical spec."""
    est_id, est_ver = canonical_estimator(estimator)
    out_col = str(outcome or "").strip()
    exp_col = str(exposure or "").strip()
    if not out_col or not exp_col or out_col == exp_col:
        raise ValueError("因变量与解释变量须均已指定且不能为同一字段")
    f_spec, f_err = parse_sample_filter(sample_filter)
    if f_err:
        raise ValueError(f_err)
    ctrl_list = [str(c).strip() for c in (controls or []) if str(c).strip()]
    kf_list = [str(k).strip() for k in (key_fields or []) if str(k).strip()]
    kt_list, kt_err = _validate_key_types(kf_list, key_types)
    if kt_err:
        raise ValueError(kt_err)
    for col in [out_col, exp_col, *ctrl_list, *kf_list]:
        if not col or not _COL_RE.fullmatch(col):
            raise ValueError(f"无效字段名：{col}")
    cfg = dict(
        template=CONTROLLED_TEMPLATE_ID,
        estimator_id=est_id,
        estimator_version=est_ver,
        outcome=out_col,
        exposure=exp_col,
        controls=ctrl_list,
        key_fields=kf_list,
        key_types=kt_list,
        key_codec=KEY_CODEC_VERSION if kt_list else None,
        filter_spec=f_spec,
        spec_digest=spec_digest,
    )
    cfg_json = json.dumps(cfg, ensure_ascii=False, sort_keys=True)
    return (
        "# Argoism 受控 A0 Python 探索分析模板 (" + CONTROLLED_TEMPLATE_ID + " · " + est_id + "@" + est_ver + ")\n"
        "import csv, hashlib, itertools, json, math, re, statistics\n"
        f"CFG = json.loads({json.dumps(cfg_json, ensure_ascii=False)})\n"
        "MISSING = {'', '.', 'na', 'nan', 'null', 'none', 'inf', '-inf'}\n"
        "KEY_INT_RE = re.compile(r'-?(?:0|[1-9][0-9]*)')\n"
        "def to_num(v):\n"
        "    if v is None: return False, None\n"
        "    s = str(v).strip()\n"
        "    if s.lower() in MISSING: return False, None\n"
        "    try:\n"
        "        x = float(s)\n"
        "        return math.isfinite(x), x\n"
        "    except ValueError:\n"
        "        return False, None\n"
        "def parse_key(raw, kt=None):\n"
        "    s = '' if raw is None else str(raw).strip()\n"
        "    if not s: raise ValueError('empty_key')\n"
        "    if kt == 'string': return str(raw)\n"
        "    if kt == 'integer':\n"
        "        if KEY_INT_RE.fullmatch(s) and len(s) <= 18: return int(s)\n"
        "        raise ValueError('invalid_integer_key')\n"
        "    return int(s) if re.fullmatch(r'[+-]?\\d+', s) else s\n"
        "def match_filter(row, f):\n"
        "    if not f: return True\n"
        "    ok_c, nc = to_num(row.get(f['column']))\n"
        "    ok_t, nt = to_num(f['value'])\n"
        "    if not ok_c or not ok_t: return False\n"
        "    op = f['op']\n"
        "    return nc >= nt if op == '>=' else nc <= nt if op == '<=' else nc > nt if op == '>' else nc < nt if op == '<' else nc == nt if op == '==' else nc != nt\n"
        "req_cols = list(dict.fromkeys([CFG['outcome'], CFG['exposure'], *CFG['controls']]))\n"
        "kf = CFG['key_fields']\n"
        "kt = CFG.get('key_types')\n"
        "raw_rows = filtered_rows = dropped_missing = 0\n"
        "per_col_missing = {c: 0 for c in req_cols}\n"
        "valid_items = []\n"
        "seen_keys = set()\n"
        "input_cols = []\n"
        "with open('../input.csv', encoding='utf-8-sig') as fh:\n"
        "    reader = csv.DictReader(fh)\n"
        "    input_cols = list(reader.fieldnames or [])\n"
        "    if not kf and 'code' in input_cols and 'year' in input_cols:\n"
        "        kf = ['code', 'year']\n"
        "    for idx, row in enumerate(reader, 1):\n"
        "        raw_rows += 1\n"
        "        if len(kf) == 2:\n"
        "            k_pair = [parse_key(row.get(kf[0]), kt[0] if kt else None), parse_key(row.get(kf[1]), kt[1] if kt else None)]\n"
        "            ktuple = tuple(k_pair)\n"
        "            if ktuple in seen_keys: raise ValueError('duplicate_key')\n"
        "            seen_keys.add(ktuple)\n"
        "        else:\n"
        "            k_pair = [idx]\n"
        "        if not match_filter(row, CFG['filter_spec']): continue\n"
        "        filtered_rows += 1\n"
        "        vals = {}\n"
        "        miss = False\n"
        "        for c in req_cols:\n"
        "            ok, num = to_num(row.get(c))\n"
        "            if not ok:\n"
        "                per_col_missing[c] += 1\n"
        "                miss = True\n"
        "            else:\n"
        "                vals[c] = num\n"
        "        if miss:\n"
        "            dropped_missing += 1\n"
        "            continue\n"
        "        valid_items.append((k_pair, vals[CFG['exposure']], vals[CFG['outcome']]))\n"
        "if len(kf) == 2:\n"
        "    valid_items.sort(key=lambda it: tuple((0, x) if isinstance(x, int) and not isinstance(x, bool) else (1, str(x)) for x in it[0]))\n"
        "valid_keys = [it[0] for it in valid_items]\n"
        "valid_pts = [(it[1], it[2]) for it in valid_items]\n"
        "sample_sha = hashlib.sha256(json.dumps(valid_keys, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()\n"
        "xs = [p[0] for p in valid_pts]\n"
        "distinct_x = len(set(xs))\n"
        "total_comb = len(valid_pts) * (len(valid_pts) - 1) // 2\n"
        "base_out = dict(template=CFG['template'], spec_digest=CFG['spec_digest'], estimator_id=CFG['estimator_id'], estimator_version=CFG['estimator_version'], outcome=CFG['outcome'], exposure=CFG['exposure'], key_fields=kf, input_columns_received=input_cols, raw_rows=raw_rows, filtered_rows=filtered_rows, valid_obs=len(valid_pts), dropped_missing_rows=dropped_missing, per_column_missing=per_col_missing, distinct_exposure=distinct_x, total_combinations=total_comb, valid_keys=valid_keys, sample_sha256=sample_sha)\n"
        "if len(valid_pts) == 0:\n"
        "    print(json.dumps(dict(base_out, equal_x_pairs=0, pairs=0, slope=None, diagnostic='zero_obs'), ensure_ascii=False))\n"
        "elif len(valid_pts) < 2:\n"
        "    print(json.dumps(dict(base_out, equal_x_pairs=0, pairs=0, slope=None, diagnostic='insufficient_obs'), ensure_ascii=False))\n"
        "elif distinct_x <= 1 or min(xs) == max(xs):\n"
        "    print(json.dumps(dict(base_out, equal_x_pairs=total_comb, pairs=0, slope=None, diagnostic='zero_variance'), ensure_ascii=False))\n"
        "else:\n"
        "    slopes = [(d - b) / (c - a) for (a, b), (c, d) in itertools.combinations(valid_pts, 2) if c != a]\n"
        "    equal_x = total_comb - len(slopes)\n"
        "    med = statistics.median(slopes) if slopes else None\n"
        "    print(json.dumps(dict(base_out, equal_x_pairs=equal_x, pairs=len(slopes), slope=med, diagnostic='ok' if slopes else 'zero_variance'), ensure_ascii=False))\n"
    )


def _legacy_controlled_a0_program(*, outcome, exposure, controls=None, sample_filter=None, estimator="Sen slope"):
    """Match pre-R2 normalized source strictly when inspecting immutable legacy 506a3b9 runs read-only."""
    f_spec, _ = parse_sample_filter(sample_filter)
    ctrl_list = [str(c).strip() for c in (controls or []) if str(c).strip()]
    cfg = dict(template=CONTROLLED_TEMPLATE_ID, outcome=str(outcome).strip(), exposure=str(exposure).strip(),
               controls=ctrl_list, filter_spec=f_spec, estimator=str(estimator or "Sen slope").strip())
    cfg_json = json.dumps(cfg, ensure_ascii=False, sort_keys=True)
    return f"CFG = json.loads({json.dumps(cfg_json, ensure_ascii=False)})"


def detect_spec_contradictions(p, results=None):
    """Detect any mismatch across design, check_binding, canonical_spec, estimator, or executed payload without mutating DB."""
    contradictions = []
    if p.get("pilot"):
        return contradictions
    design = p.get("design") or {}
    cb = p.get("check_binding") or {}
    spec = p.get("canonical_spec") or {}
    py_pl = ((results or {}).get("Python") or {}).get("payload")
    d_out = str(design.get("outcome") or "").strip()
    d_exp = str(design.get("exposure") or "").strip()
    d_ctrls = list(design.get("controls") or [])
    d_flt = str(design.get("sample_filter") or "").strip()
    d_est = str(design.get("estimator") or "").strip()
    d_sample = str(design.get("sample") or "").strip()

    if cb:
        cb_out = str(cb.get("outcome") or "").strip()
        cb_exp = str(cb.get("exposure") or "").strip()
        cb_ctrls = list(cb.get("controls") or [])
        cb_flt = str(cb.get("sample_filter") or "").strip()
        cb_est = str(cb.get("estimator") or "").strip()
        if d_out != cb_out:
            contradictions.append(f"声明因变量「{d_out}」与检查绑定「{cb_out}」不一致")
        if d_exp and d_exp != cb_exp:
            contradictions.append(f"声明解释变量「{d_exp}」与检查绑定「{cb_exp}」不一致")
        if d_ctrls != cb_ctrls:
            contradictions.append("声明控制字段与检查绑定控制字段不一致")
        if d_flt != cb_flt:
            contradictions.append(f"声明筛选条件「{d_flt}」与检查绑定「{cb_flt}」不一致")
        if cb.get("mode") == "controlled_a0":
            for lbl, est in (("声明", d_est), ("绑定", cb_est)):
                if est and est not in ALLOWED_CONTROLLED_ESTIMATORS:
                    contradictions.append(f"{lbl}估计器「{est}」不在受控模板支持范围内（仅支持 Sen 斜率 1.0）")
            if design.get("estimator_id") is not None and design.get("estimator_id") != "sen_slope":
                contradictions.append(f"声明方法 ID「{design.get('estimator_id')}」与 Sen 斜率 1.0 不一致")
            if design.get("estimator_version") is not None and str(design.get("estimator_version")) != "1.0":
                contradictions.append(f"声明方法版本「{design.get('estimator_version')}」与 Sen 斜率 1.0 不一致")
            if cb.get("estimator_id") is not None and cb.get("estimator_id") != "sen_slope":
                contradictions.append(f"绑定方法 ID「{cb.get('estimator_id')}」与 Sen 斜率 1.0 不一致")
            if cb.get("estimator_version") is not None and str(cb.get("estimator_version")) != "1.0":
                contradictions.append(f"绑定方法版本「{cb.get('estimator_version')}」与 Sen 斜率 1.0 不一致")
            if design.get("sample_filter") is not None and not d_flt and re.search(r"(>=|<=|>|<|==|!=)", d_sample):
                contradictions.append(f"样本描述「{d_sample}」包含筛选表达式，但结构化筛选为空")
    if spec and isinstance(spec, dict):
        if design.get("estimator_id") is not None and design.get("estimator_id") != spec.get("estimator_id"):
            contradictions.append(f"声明方法 ID 与统一规格 {spec.get('estimator_id')} 不一致")
        if design.get("estimator_version") is not None and str(design.get("estimator_version")) != str(spec.get("estimator_version")):
            contradictions.append(f"声明方法版本与统一规格 {spec.get('estimator_version')} 不一致")
    if isinstance(py_pl, dict) and py_pl.get("template") == CONTROLLED_TEMPLATE_ID:
        if d_out and py_pl.get("outcome") and py_pl.get("outcome") != d_out:
            contradictions.append(f"声明因变量「{d_out}」与实际计算列「{py_pl.get('outcome')}」不符")
        if d_exp and py_pl.get("exposure") and py_pl.get("exposure") != d_exp:
            contradictions.append(f"声明解释变量「{d_exp}」与实际计算列「{py_pl.get('exposure')}」不符")
        if d_est and d_est not in ALLOWED_CONTROLLED_ESTIMATORS:
            contradictions.append(f"声明估计器「{d_est}」与受控 Sen slope 实际执行方法不符")
    raw_flt = str(d_flt or (cb.get("sample_filter") if cb else "") or "").strip()
    _, f_err = parse_sample_filter(raw_flt)
    if f_err and cb.get("mode") == "controlled_a0":
        contradictions.append(f"样本筛选条件不符合单列数值比较规范：{raw_flt}")
    return contradictions


def calc_spec_digest(*, source_kind="batch", snapshot_id=None, view_hash=None, outcome="", exposure="",
                     controls=None, key_fields=None, key_types=None, sample_filter="", estimator="Sen slope",
                     template_id=CONTROLLED_TEMPLATE_ID):
    """Deterministic digest of computational/data inputs embedded in controlled A0 script."""
    est_id, est_ver = canonical_estimator(estimator)
    ctrl_list = [str(c).strip() for c in (controls or []) if str(c).strip()]
    return digest(dict(
        source_kind=source_kind,
        snapshot_id=snapshot_id,
        view_hash=view_hash,
        outcome=str(outcome or "").strip(),
        exposure=str(exposure or "").strip(),
        controls=ctrl_list,
        controls_role="complete_case_filter_only" if ctrl_list else "none",
        key_fields=[str(k).strip() for k in (key_fields or []) if str(k).strip()],
        key_types=[str(t).strip() for t in key_types] if key_types is not None else None,
        key_codec=KEY_CODEC_VERSION if key_types is not None else None,
        sample_filter=str(sample_filter or "").strip(),
        missing_policy="complete_case_listwise_row_dedup",
        estimator_id=est_id,
        estimator_version=est_ver,
        template_id=template_id,
    ))


def _independent_sen_recheck(sample, py_pl):
    """Host numerical verification on small bounded valid samples within explicit tolerance."""
    n = sample["valid_obs"]
    exp_col = sample["exposure"]
    out_col = sample["outcome"]
    ps = _get_pair_stats(sample)
    max_comb = ps["total_combinations"]
    distinct_x = ps["distinct_exposure"]
    host_pairs = ps["valid_pairs"]
    host_eq = ps["equal_x_pairs"]
    if n < 2 or distinct_x <= 1:
        return dict(checked=True, matched=True, status="未构成有效对（已核对阻塞口径）", tolerance=None)
    if max_comb > NUMERIC_REVERIFY_MAX_PAIRS:
        return dict(
            checked=False, matched=None, status="数值未复核",
            reason=f"样本候选配对 {max_comb:,} 对超过本机复算阈值，仅确认样本与回执一致",
        )
    pts = [(r[exp_col], r[out_col]) for r in sample["valid_rows"]]
    slopes = [(y2 - y1) / (x2 - x1) for idx, (x1, y1) in enumerate(pts) for (x2, y2) in pts[idx + 1:] if x2 != x1]
    host_slope = statistics.median(slopes) if slopes else None
    got_slope = py_pl.get("slope")
    matched = (
        len(slopes) == host_pairs
        and _is_int_exact(py_pl.get("pairs"))
        and py_pl.get("pairs") == host_pairs
        and _is_int_exact(py_pl.get("equal_x_pairs"))
        and py_pl.get("equal_x_pairs") == host_eq
        and _is_num_real(got_slope)
        and host_slope is not None
        and abs(float(got_slope) - host_slope) <= 1e-9 * max(1.0, abs(host_slope))
    )
    return dict(
        checked=True, matched=matched,
        status="数值已复核" if matched else "数值与复算不符",
        tolerance="1e-9", host_pairs=host_pairs, host_equal_x=host_eq, host_slope=host_slope,
    )


def _validate_receipt_completeness(sample, py_result, *, spec, est_id, est_ver, outcome, exposure, key_fields, allowed_fields):
    """Strictly verify outer receipt + full controlled payload fields (no missing sample_sha256 bypass)."""
    issues = []
    if not isinstance(py_result, dict) or py_result.get("success") is not True or py_result.get("exit") != 0:
        return ["执行未成功或缺少有效进程退出记录"], False, False
    py_pl = py_result.get("payload")
    if not isinstance(py_pl, dict):
        return ["执行回执缺少结构化结果对象"], False, False
    if not py_result.get("receipt") or py_result.get("receipt") != digest(py_pl):
        issues.append("执行外层摘要 (receipt) 缺失或与产物内容不匹配")

    raw_hash = py_pl.get("sample_sha256")
    sample_hash_present = isinstance(raw_hash, str) and len(raw_hash) == 64
    sample_matched = bool(
        sample_hash_present
        and raw_hash == sample["sample_sha256"]
        and py_pl.get("valid_keys") == sample["valid_keys"]
    )
    if not sample_hash_present:
        issues.append("样本证据缺失（回执缺少 sample_sha256），无法证明计算样本一致")
    elif not sample_matched:
        issues.append("执行样本主键集合或摘要与宿主重算结果不符")

    if py_pl.get("template") != CONTROLLED_TEMPLATE_ID:
        issues.append("执行回执缺少或偏离受控模板标识")
    if py_pl.get("estimator_id") != est_id or str(py_pl.get("estimator_version") or "") != est_ver:
        issues.append(f"执行回执方法版本与 {est_id}@{est_ver} 不一致")
    if py_pl.get("outcome") != outcome or py_pl.get("exposure") != exposure:
        issues.append("执行回执变量字段与声明口径不符")
    if spec.get("calc_digest") and py_pl.get("spec_digest") != spec.get("calc_digest"):
        issues.append("执行回执内嵌规格摘要与宿主统一口径不一致")
    if key_fields and py_pl.get("key_fields") != key_fields:
        issues.append("执行回执主键定义与授权数据清单不一致")
    recv_cols = py_pl.get("input_columns_received")
    if not isinstance(recv_cols, list) or not recv_cols:
        issues.append("执行回执缺少实际输入列清单")
    elif allowed_fields is not None and set(recv_cols) != set(allowed_fields):
        issues.append("运行器实际接收列集合超出或偏离授权投影列")

    n = sample["valid_obs"]
    ps = _get_pair_stats(sample)
    max_comb = ps["total_combinations"]
    distinct_x = ps["distinct_exposure"]
    host_eq = ps["equal_x_pairs"]
    host_pairs = ps["valid_pairs"]
    for fld, expected_val in (
        ("raw_rows", sample["raw_rows"]),
        ("filtered_rows", sample["filtered_rows"]),
        ("valid_obs", n),
        ("dropped_missing_rows", sample["dropped_missing_rows"]),
        ("distinct_exposure", distinct_x),
        ("total_combinations", max_comb),
        ("equal_x_pairs", host_eq),
        ("pairs", host_pairs),
    ):
        v = py_pl.get(fld)
        if not _is_int_exact(v) or v != expected_val:
            issues.append(f"回执计数 {fld} 缺失、类型无效或与宿主重算 {expected_val} 不符")
    if py_pl.get("per_column_missing") != sample["per_column_missing"]:
        issues.append("回执逐列缺失统计与宿主核对不一致")

    p_cnt, eq_cnt = py_pl.get("pairs"), py_pl.get("equal_x_pairs")
    if not _is_int_exact(p_cnt) or not _is_int_exact(eq_cnt) or p_cnt < 0 or eq_cnt < 0 or p_cnt + eq_cnt != max_comb:
        issues.append("回执有效对与同横坐标对数量不完整或加和矛盾")

    diag = py_pl.get("diagnostic")
    slope_v = py_pl.get("slope")
    if n == 0:
        if diag != "zero_obs" or p_cnt != 0 or slope_v is not None:
            issues.append("零观测场景的回执诊断字段不自洽")
    elif n < 2:
        if diag != "insufficient_obs" or p_cnt != 0 or slope_v is not None:
            issues.append("单观测不足场景的回执诊断字段不自洽")
    elif distinct_x <= 1:
        if diag != "zero_variance" or p_cnt != 0 or slope_v is not None:
            issues.append("解释变量零变异场景的回执诊断字段不自洽")
    else:
        if diag != "ok" or not _is_int_exact(p_cnt) or p_cnt <= 0 or not _is_num_real(slope_v):
            issues.append("正常样本场景缺少有效诊断、配对数或有限斜率值")

    receipt_complete = not issues
    return issues, receipt_complete, sample_matched


def evaluate_declarative_checks(p, results, *, raw_csv=None, executed_sources=None, sv=None, allowed_fields=None):
    """Distinguish Skill guidance, parameter binding, check execution, and pass outcome cleanly."""
    skill_id = p.get("skill")
    checks = list(p.get("checks") or [])
    rules = list(p.get("skill_rules") or [])
    design = p.get("design") or {}
    cb = p.get("check_binding") or {}
    tools_map = p.get("tools") or {}
    pilot = bool(p.get("pilot"))
    key_fields = p.get("key_fields")
    spec = p.get("canonical_spec") or {}
    spec_digest = p.get("canonical_spec_digest")

    guidance_status = "提供指导" if skill_id else "未绑定工作流"
    guidance_note = (
        "仅读取 Skill 声明式指导文本与规则清单，未加载或执行扩展内任何脚本或钩子"
        if skill_id else "当前运行未绑定工作流 Skill"
    )

    if pilot:
        sv_status = (sv or {}).get("status")
        unknown_checks = [c for c in checks if c not in KNOWN_CHECKS]
        unknown_rules = [r.get("id") for r in rules if r.get("id") not in KNOWN_RULES]
        exec_ok = not unknown_checks and not unknown_rules
        passed = exec_ok and sv_status == "verified"
        return dict(
            validator_version=VALIDATOR_VERSION,
            validator_scope="SPEC-01 固定双向固定效应试点与 Stata No-log-no-claim 核验",
            guidance_status=guidance_status,
            guidance_note=guidance_note,
            binding_status="已绑定",
            execution_status="检查已执行" if exec_ok else "检查未执行或不支持",
            pass_status=("检查通过" if passed else "检查未通过（已拦截）") if exec_ok else "仅人工核对 / 规则未覆盖（检查未执行或不支持）",
            slope_blocked=not passed if exec_ok else False,
            covered=exec_ok,
            unknown_checks=unknown_checks,
            unknown_rules=unknown_rules,
            bound_params=dict(outcome=design.get("outcome"), exposure=design.get("exposure"),
                              controls=design.get("controls") or [], sample_filter=""),
            results=[],
            remediation=None if passed else (sv or {}).get("reason"),
            reason=(sv or {}).get("reason") or "已完成 Stata xtreg 日志及结果表核验",
        )

    outcome = str(design.get("outcome") or cb.get("outcome") or "").strip()
    exposure = str(design.get("exposure") or cb.get("exposure") or "").strip()
    controls = list(design.get("controls") if "controls" in design else (cb.get("controls") or []))
    sample_filter = design.get("sample_filter") if "sample_filter" in design else cb.get("sample_filter")
    estimator = str(design.get("estimator") or cb.get("estimator") or "").strip()

    contradictions = detect_spec_contradictions(p, results)
    f_spec, f_err = parse_sample_filter(sample_filter)
    cols_ok = bool(outcome and exposure and outcome != exposure)
    if cols_ok and allowed_fields is not None:
        needed = [outcome, exposure, *controls, *([f_spec["column"]] if f_spec else [])]
        if any(c not in allowed_fields for c in needed if c):
            cols_ok = False
    binding_ok = bool(cols_ok and not f_err and not contradictions and (cb.get("mode") == "controlled_a0" or design.get("exposure")))
    binding_status = "已绑定" if (cols_ok and not contradictions) else "未绑定或口径矛盾"

    unknown_checks = [c for c in checks if c not in KNOWN_CHECKS]
    unknown_rules = [r.get("id") for r in rules if r.get("id") not in KNOWN_RULES]

    if contradictions:
        return dict(
            validator_version=VALIDATOR_VERSION,
            validator_scope=VALIDATOR_SCOPE,
            guidance_status=guidance_status,
            guidance_note=guidance_note,
            binding_status="口径矛盾",
            execution_status="检查已执行（发现矛盾）",
            pass_status="检查未通过（声明与执行口径矛盾）",
            consistency_mismatch=True,
            contradictions=contradictions,
            slope_blocked=True,
            covered=False,
            unknown_checks=unknown_checks,
            unknown_rules=unknown_rules,
            bound_params=dict(outcome=outcome or None, exposure=exposure or None, controls=controls,
                              sample_filter=sample_filter, estimator=estimator),
            results=[],
            remediation="检测到研究声明、检查绑定、估计方法或实算产物互相矛盾；已拦截本次结论，请重建一致规格后重跑。",
            reason="；".join(contradictions),
        )

    sources = dict(executed_sources or {})
    if not sources and isinstance(p.get("programs"), dict):
        sources = dict(p["programs"])
    py_src = sources.get("Python")
    script_controlled = False
    est_id, est_ver = None, None
    key_types = spec.get("key_types") if spec else cb.get("key_types")
    if binding_ok and list(tools_map.keys()) == ["Python"] and isinstance(py_src, str) and py_src.strip():
        try:
            est_id, est_ver = canonical_estimator(estimator)
            kf_eff = key_fields or spec.get("key_fields")
            calc_dig = spec.get("calc_digest") if spec else None
            expected_src = controlled_a0_program(
                outcome=outcome, exposure=exposure, controls=controls,
                sample_filter=sample_filter, estimator=estimator,
                key_fields=kf_eff, key_types=key_types,
                spec_digest=calc_dig,
            )
            script_controlled = (normalize_eol(py_src) == normalize_eol(expected_src))
        except ValueError:
            script_controlled = False

    has_known_declarative = any(c in ("missing_summary", "zero_variance_guard") for c in checks)
    unsupported_reason = None
    if not skill_id:
        unsupported_reason = "未绑定工作流 Skill，探索脚本需研究者自行核对"
    elif unknown_checks or unknown_rules:
        unsupported_reason = (
            "Skill 包含宿主尚未覆盖的声明式检查或规则（"
            + "、".join([*unknown_checks, *[str(u) for u in unknown_rules]])
            + "），不得虚假宣称检查通过"
        )
    elif not checks:
        unsupported_reason = "所选工作流未声明可执行的宿主检查项，仅提供文本指导"
    elif f_err:
        unsupported_reason = f_err
    elif not cols_ok or not binding_ok:
        unsupported_reason = "未绑定明确的研究变量与单列数值筛选口径，仅人工核对 / 规则未覆盖（检查未执行或不支持）"
    elif not script_controlled:
        unsupported_reason = "用户自由编写或修改后的探索脚本未纳入受控模板边界，仅人工核对 / 规则未覆盖（检查未执行或不支持）"
    elif raw_csv is None:
        unsupported_reason = "缺少已授权原始输入数据，无法执行宿主声明式样本检查"
    elif not has_known_declarative and list(tools_map.keys()) != ["Stata"]:
        unsupported_reason = "当前工作流仅含 Stata 日志/回归类检查或未绑定受控规则，对本脚本仅人工核对"

    if unsupported_reason is not None:
        return dict(
            validator_version=VALIDATOR_VERSION,
            validator_scope=VALIDATOR_SCOPE,
            guidance_status=guidance_status,
            guidance_note=guidance_note,
            binding_status="已绑定" if cols_ok and not f_err else "未绑定参数",
            execution_status="检查未执行或不支持",
            pass_status="仅人工核对 / 规则未覆盖（检查未执行或不支持）",
            slope_blocked=False,
            covered=False,
            unknown_checks=unknown_checks,
            unknown_rules=unknown_rules,
            bound_params=dict(outcome=outcome or None, exposure=exposure or None, controls=controls,
                              sample_filter=sample_filter, estimator=estimator or None),
            results=[],
            remediation=None,
            reason=unsupported_reason,
        )

    sample = select_valid_sample(
        raw_csv, outcome=outcome, exposure=exposure, controls=controls,
        sample_filter=sample_filter, key_fields=key_fields or spec.get("key_fields"),
        key_types=key_types,
    )
    py_result = results.get("Python") or {}
    py_pl = py_result.get("payload") if isinstance(py_result, dict) else None
    check_results = run_checks_on_sample(checks, sample, result=py_result)
    failed = [item for item in check_results if item["status"] == "failed"]

    eff_key_fields = sample.get("key_fields") or (key_fields or spec.get("key_fields"))
    receipt_issues, receipt_complete, sample_matched = ([], True, True)
    if sample.get("ok"):
        receipt_issues, receipt_complete, sample_matched = _validate_receipt_completeness(
            sample, py_result,
            spec=spec, est_id=est_id, est_ver=est_ver,
            outcome=outcome, exposure=exposure,
            key_fields=eff_key_fields, allowed_fields=allowed_fields,
        )

    if receipt_issues:
        controls_role = "complete_case_filter_only" if controls else "none"
        status_title = "样本证据缺失，结果已隔离" if not sample_matched else "回执不完整或与样本核对不符，结果已隔离"
        in_ver_fail = dict(
            status="未通过" if not sample_matched else "通过",
            raw_rows=sample.get("raw_rows", 0),
            filtered_rows=sample.get("filtered_rows", 0),
            valid_obs=sample.get("valid_obs", 0),
            dropped_missing_rows=sample.get("dropped_missing_rows", 0),
            per_column_missing=sample.get("per_column_missing", {}),
            key_fields=sample.get("key_fields", []),
            sample_sha256=sample.get("sample_sha256"),
            allowed_columns=list(allowed_fields) if allowed_fields is not None else None,
            received_columns=py_pl.get("input_columns_received") if isinstance(py_pl, dict) else None,
        )
        ex_ver_fail = dict(
            status="回执不完整" if not receipt_complete else "核验不通过",
            template_id=CONTROLLED_TEMPLATE_ID,
            estimator_id=est_id,
            estimator_version=est_ver,
            validator_version=VALIDATOR_VERSION,
            validator_scope=VALIDATOR_SCOPE,
            script_controlled=True,
            receipt_complete=False,
            sample_digest_matched=sample_matched,
            numeric_verified=False,
            numeric_status="数值未复核",
        )
        st_con_fail = dict(
            status="已阻止（未输出可信斜率）",
            outcome=outcome,
            exposure=exposure,
            controls=controls,
            controls_role=controls_role,
            estimator="Sen 斜率 1.0",
            valid_obs=sample.get("valid_obs", 0),
            pairs=None,
            equal_x_pairs=None,
            slope=None,
            numeric_verified=False,
            numeric_status="数值未复核",
            diagnostic="incomplete_receipt",
            note="执行回执不完整或与宿主重算样本冲突，已隔离结果。",
        )
        return dict(
            validator_version=VALIDATOR_VERSION,
            validator_scope=VALIDATOR_SCOPE,
            guidance_status=guidance_status,
            guidance_note=guidance_note,
            binding_status="已绑定",
            execution_status="检查已执行（回执或证据缺失）",
            pass_status=status_title,
            consistency_mismatch=True,
            receipt_incomplete=True,
            contradictions=receipt_issues,
            slope_blocked=True,
            covered=True,
            unknown_checks=[],
            unknown_rules=[],
            controls_role=controls_role,
            bound_params=dict(outcome=outcome, exposure=exposure, controls=controls,
                              sample_filter=sample_filter, estimator=estimator,
                              estimator_version=est_ver, key_fields=sample.get("key_fields", [])),
            sample_summary=dict(
                raw_rows=sample["raw_rows"], filtered_rows=sample["filtered_rows"],
                valid_obs=sample["valid_obs"], dropped_missing_rows=sample["dropped_missing_rows"],
                per_column_missing=sample["per_column_missing"], key_fields=sample["key_fields"],
                valid_keys=sample["valid_keys"], sample_sha256=sample["sample_sha256"],
            ) if sample.get("ok") else {},
            input_verification=in_ver_fail,
            execution_verification=ex_ver_fail,
            statistical_conclusion=st_con_fail,
            results=check_results,
            remediation="执行回执或样本摘要缺失，请重新运行受控计算并留存完整产物。",
            reason="；".join(receipt_issues),
        )

    slope_blocked = any(item.get("slope_blocked") or item.get("code") in ("zero_obs", "insufficient_obs", "zero_variance") for item in failed)
    recheck = _independent_sen_recheck(sample, py_pl) if (sample.get("ok") and not slope_blocked and isinstance(py_pl, dict)) else dict(
        checked=False, matched=None, status="已拦截" if slope_blocked else "数值未复核"
    )
    if recheck.get("matched") is False:
        controls_role = "complete_case_filter_only" if controls else "none"
        num_err = (
            f"运行器输出（pairs={py_pl.get('pairs')}, slope={py_pl.get('slope')}）与宿主独立重算"
            f"（pairs={recheck['host_pairs']}, slope={recheck['host_slope']}）在容差 {recheck['tolerance']} 内不符"
        )
        return dict(
            validator_version=VALIDATOR_VERSION,
            validator_scope=VALIDATOR_SCOPE,
            guidance_status=guidance_status,
            guidance_note=guidance_note,
            binding_status="已绑定",
            execution_status="检查已执行（数值与复算不符）",
            pass_status="数值与独立复算不符，结果已隔离",
            consistency_mismatch=True,
            contradictions=[num_err],
            slope_blocked=True,
            covered=True,
            unknown_checks=[],
            unknown_rules=[],
            controls_role=controls_role,
            bound_params=dict(outcome=outcome, exposure=exposure, controls=controls,
                              sample_filter=sample_filter, estimator=estimator,
                              estimator_version=est_ver, key_fields=sample.get("key_fields", [])),
            sample_summary=dict(
                raw_rows=sample["raw_rows"], filtered_rows=sample["filtered_rows"],
                valid_obs=sample["valid_obs"], dropped_missing_rows=sample["dropped_missing_rows"],
                per_column_missing=sample["per_column_missing"], key_fields=sample["key_fields"],
                valid_keys=sample["valid_keys"], sample_sha256=sample["sample_sha256"],
            ),
            input_verification=dict(
                status="通过",
                raw_rows=sample["raw_rows"], filtered_rows=sample["filtered_rows"],
                valid_obs=sample["valid_obs"], dropped_missing_rows=sample["dropped_missing_rows"],
                per_column_missing=sample["per_column_missing"], key_fields=sample["key_fields"],
                sample_sha256=sample["sample_sha256"],
                allowed_columns=list(allowed_fields) if allowed_fields is not None else None,
                received_columns=py_pl.get("input_columns_received"),
            ),
            execution_verification=dict(
                status="数值核验不通过",
                template_id=CONTROLLED_TEMPLATE_ID, estimator_id=est_id, estimator_version=est_ver,
                validator_version=VALIDATOR_VERSION, validator_scope=VALIDATOR_SCOPE,
                script_controlled=True, receipt_complete=True, sample_digest_matched=sample_matched,
                numeric_verified=False, numeric_status="数值核验不通过",
            ),
            statistical_conclusion=dict(
                status="已阻止（数值与独立复算不符）", outcome=outcome, exposure=exposure,
                controls=controls, controls_role=controls_role, estimator="Sen 斜率 1.0",
                valid_obs=sample["valid_obs"], pairs=None, equal_x_pairs=None, slope=None,
                numeric_verified=False, numeric_status="数值核验不通过",
                diagnostic="numeric_mismatch",
                note="宿主独立重算与运行器产出不一致，已隔离输出。",
            ),
            results=check_results,
            remediation="运行器结果与独立重算不一致，已隔离结果，请核查计算脚本与输入。",
            reason=num_err,
        )

    remediation = next((item.get("remediation") for item in failed if item.get("remediation")), None)
    if slope_blocked and not remediation:
        remediation = "有效样本或变异不满足估计条件，请修改研究规格中的变量或样本过滤条件后重新运行。"
    summary_reason = (
        "；".join(item["reason"] for item in failed)
        if failed else "；".join(item["reason"] for item in check_results if item["status"] == "passed")
    )
    ps = _get_pair_stats(sample) if sample.get("ok") else dict(
        distinct_exposure=0, total_combinations=0, equal_x_pairs=0, valid_pairs=0, variance=None
    )
    controls_role = "complete_case_filter_only" if controls else "none"
    numeric_verified = bool(recheck.get("checked") and recheck.get("matched") is True and not slope_blocked)
    numeric_status = recheck.get("status") or ("已拦截" if slope_blocked else "数值未复核")
    statistical_note = (
        "描述性探索结果（Sen 斜率 1.0），不含控制变量回归调整或因果识别。"
        if not controls else
        f"描述性探索结果（Sen 斜率 1.0）；控制字段（{', '.join(controls)}）仅作完整案例剔除，不参与回归调整。"
    )
    input_verification = dict(
        status="通过" if sample.get("ok") and not any(f.get("check") == "missing_summary" for f in failed) else "未通过",
        raw_rows=sample.get("raw_rows", 0),
        filtered_rows=sample.get("filtered_rows", 0),
        valid_obs=sample.get("valid_obs", 0),
        dropped_missing_rows=sample.get("dropped_missing_rows", 0),
        per_column_missing=sample.get("per_column_missing", {}),
        key_fields=sample.get("key_fields", []),
        sample_sha256=sample.get("sample_sha256"),
        allowed_columns=list(allowed_fields) if allowed_fields is not None else None,
        received_columns=py_pl.get("input_columns_received") if isinstance(py_pl, dict) else None,
    )
    execution_verification = dict(
        status="通过" if not failed else "已拦截",
        template_id=CONTROLLED_TEMPLATE_ID,
        estimator_id=est_id,
        estimator_version=est_ver,
        validator_version=VALIDATOR_VERSION,
        validator_scope=VALIDATOR_SCOPE,
        script_controlled=True,
        receipt_complete=bool(receipt_complete),
        sample_digest_matched=bool(sample_matched and receipt_complete),
        numeric_verified=numeric_verified,
        numeric_status=numeric_status,
        numeric_tolerance=recheck.get("tolerance"),
    )
    statistical_conclusion = dict(
        status="已阻止" if slope_blocked else "描述性可报告",
        outcome=outcome,
        exposure=exposure,
        controls=controls,
        controls_role=controls_role,
        estimator="Sen 斜率 1.0",
        valid_obs=sample.get("valid_obs", 0),
        pairs=0 if slope_blocked else ps["valid_pairs"],
        equal_x_pairs=ps["equal_x_pairs"],
        slope=None if slope_blocked else (py_pl.get("slope") if isinstance(py_pl, dict) else None),
        numeric_verified=numeric_verified,
        numeric_status=numeric_status,
        diagnostic=failed[0]["code"] if failed else (py_pl.get("diagnostic") if isinstance(py_pl, dict) else "ok"),
        note=statistical_note,
    )
    return dict(
        validator_version=VALIDATOR_VERSION,
        validator_scope=VALIDATOR_SCOPE,
        guidance_status=guidance_status,
        guidance_note=guidance_note,
        binding_status="已绑定",
        execution_status="检查已执行",
        pass_status="检查未通过（已拦截）" if failed else "检查通过",
        slope_blocked=slope_blocked,
        covered=True,
        unknown_checks=[],
        unknown_rules=[],
        controls_role=controls_role,
        bound_params=dict(outcome=outcome, exposure=exposure, controls=controls,
                          sample_filter=sample_filter, estimator="Sen slope",
                          estimator_version=est_ver, key_fields=sample.get("key_fields", [])),
        sample_summary=dict(
            raw_rows=sample["raw_rows"],
            filtered_rows=sample["filtered_rows"],
            valid_obs=sample["valid_obs"],
            dropped_missing_rows=sample["dropped_missing_rows"],
            per_column_missing=sample["per_column_missing"],
            key_fields=sample["key_fields"],
            valid_keys=sample["valid_keys"],
            sample_sha256=sample["sample_sha256"],
        ) if sample.get("ok") else dict(error=sample.get("error"), reason=sample.get("reason")),
        input_verification=input_verification,
        execution_verification=execution_verification,
        statistical_conclusion=statistical_conclusion,
        results=check_results,
        remediation=remediation,
        reason=summary_reason,
    )


def audit_historical_run(p, b, results):
    """Non-mutating read-only consistency audit when loading historical runs from DB."""
    contradictions = detect_spec_contradictions(p, results)
    if not contradictions:
        return None, None
    msg = "旧记录口径冲突（原库记录未改动）：" + "；".join(contradictions)
    return contradictions, msg


def project_checks(dc):
    """Sanitized projection of declarative check outcomes for Delegate views (no raw CSV, keys, or paths)."""
    if not isinstance(dc, dict):
        return None
    safe_results = []
    for item in dc.get("results") or []:
        m = item.get("metrics") or {}
        safe_m = {k: m[k] for k in (
            "raw_rows", "filtered_rows", "valid_obs", "dropped_missing_rows",
            "per_column_missing", "distinct_exposure", "equal_x_pairs", "valid_pairs",
            "has_log", "exit", "receipt",
        ) if k in m}
        safe_results.append(dict(
            check=item.get("check"),
            status=item.get("status"),
            code=item.get("code"),
            reason=item.get("reason"),
            slope_blocked=bool(item.get("slope_blocked")),
            metrics=safe_m,
        ))
    ev = dc.get("execution_verification") or {}
    return dict(
        validator_version=dc.get("validator_version"),
        guidance_status=dc.get("guidance_status"),
        binding_status=dc.get("binding_status"),
        execution_status=dc.get("execution_status"),
        pass_status=dc.get("pass_status"),
        consistency_mismatch=bool(dc.get("consistency_mismatch")),
        receipt_incomplete=bool(dc.get("receipt_incomplete")),
        sample_digest_matched=ev.get("sample_digest_matched"),
        numeric_verified=ev.get("numeric_verified"),
        numeric_status=ev.get("numeric_status"),
        contradictions=list(dc.get("contradictions") or []),
        slope_blocked=bool(dc.get("slope_blocked")),
        covered=bool(dc.get("covered")),
        bound_params=dc.get("bound_params"),
        results=safe_results,
        remediation=dc.get("remediation"),
        reason=dc.get("reason"),
    )
