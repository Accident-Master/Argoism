"""R5-07 / R5-08 / R5-09: Independent Stata reference runner, 3-way 50-item comparator, memo & offline verifier."""
import csv
import io
import json
import math
from pathlib import Path
import re
import tempfile
import time
import zipfile

from argoism import (
    r5_contracts as r5c,
    r5_preflight,
    research_asset_twfe as asset_twfe,
    research_box,
    research_panel as panel,
    research_runtime as rt,
    stata,
)
from argoism.core import canonical, digest, now, sha

ATOL = 1e-8
RTOL = 1e-6
METRICS = ("b", "se", "p", "lower", "upper")
MATCH_HEADLINE = "三路样本与 50/50 数值核对全部通过"
MAX_REF_ARTIFACT_BYTES = 4 * 1024 * 1024  # Scoped solely to local verified reference keys.csv / report.txt


_STATA_REF_DIAGS = {"ok", "empty", "stata_error"}
_INT_RE = re.compile(r"-?(?:0|[1-9][0-9]*)")
_NONNEG_RE = re.compile(r"0|[1-9][0-9]*")
_POS_RE = re.compile(r"[1-9][0-9]*")
_PATH_LEAK_RE = re.compile(r"(?:[A-Za-z]:\\|/Users/|/home/|argo-v3-|argo-r5-ref-)", re.IGNORECASE)


def _read_ref_product(file: Path) -> str:
    if not file.is_file() or file.is_symlink() or file.resolve().parent != file.parent:
        raise ValueError(f"独立参考产物缺失或路径异常：{file.name}")
    if file.stat().st_size > MAX_REF_ARTIFACT_BYTES:
        raise ValueError(f"独立参考产物超过局部上限：{file.name}")
    return file.read_text("utf-8-sig", errors="replace")


def _parse_int(tok: str, label: str, *, nonneg: bool = False, positive: bool = False) -> int:
    s = str(tok).strip()
    pat = _POS_RE if positive else (_NONNEG_RE if nonneg else _INT_RE)
    if not pat.fullmatch(s):
        raise ValueError(f"{label} 格式非法：{s}")
    return int(s)


def _parse_stata_num(tok: str):
    if tok == ".":
        return None
    if tok in ("", "nan", "NaN", "inf", "-inf", "+inf", "Inf", "-Inf"):
        raise ValueError(f"独立参考结果表含非有限数值：{tok}")
    try:
        v = float(tok)
    except ValueError as err:
        raise ValueError(f"独立参考结果表含非数值：{tok}") from err
    if not math.isfinite(v):
        raise ValueError(f"独立参考结果表含非有限数值：{tok}")
    return v


def _parse_ref_keys(keys_csv: str, *, code_literal_type: str = "integer"):
    if not isinstance(keys_csv, str) or not keys_csv.strip():
        raise ValueError("独立参考样本键文件 (keys.csv) 为空")
    rows = list(csv.reader(io.StringIO(keys_csv, newline="")))
    if not rows or [c.strip() for c in rows[0]] != ["code", "year"]:
        raise ValueError("独立参考样本键文件表头不是 code,year")
    decoded = []
    seen = set()
    for r in rows[1:]:
        if not any(str(c).strip() for c in r):
            continue
        if len(r) != 2:
            raise ValueError("独立参考样本键行长度不等于 2")
        c_raw, y_raw = r[0], r[1]
        if c_raw != c_raw.strip() or y_raw != y_raw.strip():
            raise ValueError("独立参考样本键含首尾空白")
        if code_literal_type == "integer":
            if not _INT_RE.fullmatch(c_raw):
                raise ValueError(f"独立参考 integer 主键非法：{c_raw}")
            c_val = int(c_raw)
        else:
            if not c_raw:
                raise ValueError("独立参考 string 主键为空")
            c_val = c_raw
        y_val = _parse_int(y_raw, "独立参考年份")
        pair = (c_val, y_val)
        if pair in seen:
            raise ValueError("独立参考样本键存在重复")
        seen.add(pair)
        decoded.append([c_val, y_val])
    if code_literal_type == "integer":
        decoded.sort(key=lambda p: (int(p[0]), int(p[1])))
    else:
        decoded.sort(key=lambda p: (str(p[0]), int(p[1])))
    ascii_sha = None
    try:
        ascii_sha = r5_preflight.ascii_lf_key_sha256(decoded, numeric_sort=(code_literal_type == "integer"))
    except UnicodeEncodeError:
        ascii_sha = None
    return decoded, digest(decoded), ascii_sha


def parse_reference_report(report_text: str, keys_csv: str, *, code_literal_type: str = "integer") -> dict:
    """Strictly parse independent Stata reference report.txt + keys.csv without defaults or silent coercions."""
    if not isinstance(report_text, str) or not report_text.strip():
        raise ValueError("独立参考结果表为空")
    lines = [ln.split() for ln in report_text.splitlines() if ln.strip()]
    single_keys = {"complete", "diagnostic", "model", "years", *r5c.ESTIMAND_COLS_10}
    seen_single = {}
    rounds = []
    for parts in lines:
        k = parts[0]
        if k == "round":
            if len(parts) != 2:
                raise ValueError("独立参考 round 行格式非法")
            rounds.append(_parse_int(parts[1], "独立参考 round", positive=True))
        elif k in single_keys:
            if k in seen_single:
                raise ValueError(f"独立参考结果表存在重复行：{k}")
            seen_single[k] = parts[1:]
        else:
            raise ValueError(f"独立参考结果表存在未知行：{k}")

    if "complete" not in seen_single or len(seen_single["complete"]) != 1:
        raise ValueError("独立参考缺少唯一的 complete 行")
    complete = _parse_int(seen_single["complete"][0], "独立参考 complete", nonneg=True)
    if "diagnostic" not in seen_single or len(seen_single["diagnostic"]) < 1:
        raise ValueError("独立参考缺少唯一的 diagnostic 行")
    diag_parts = seen_single["diagnostic"]
    diag = diag_parts[0]
    if diag not in _STATA_REF_DIAGS:
        raise ValueError(f"独立参考存在未知诊断：{diag}")

    if diag in ("empty", "stata_error"):
        orig_keys, sample_sha, ascii_sha = [], digest([]), None
        if diag == "empty" and keys_csv.strip():
            orig_keys, sample_sha, ascii_sha = _parse_ref_keys(keys_csv, code_literal_type=code_literal_type)
            if orig_keys:
                raise ValueError("独立参考 empty 诊断 keys.csv 必须为空")
        return dict(
            diagnostic=diag, N=0, G=0, df=0, rank=0, native_rank=0, stata_df_m=0,
            years=[], base=None, fe=["code", "year"], cluster="code",
            stata_model=None, stata_clustvar=None, complete=complete, rounds=rounds,
            omitted=[], estimates={}, keys=orig_keys, sample_sha256=sample_sha,
            ascii_lf_key_sha256=ascii_sha,
        )

    model = seen_single.get("model")
    if not model or len(model) != 7:
        raise ValueError("独立参考 model 行缺失或字段不等于 7")
    n = _parse_int(model[0], "独立参考 N", positive=True)
    g = _parse_int(model[1], "独立参考 G", positive=True)
    native_rank = _parse_int(model[2], "独立参考 e(rank)", nonneg=True)
    df = _parse_int(model[3], "独立参考 df_r", nonneg=True)
    df_m = _parse_int(model[4], "独立参考 df_m", nonneg=True)
    stata_model, stata_clustvar = model[5], model[6]

    year_tokens = seen_single.get("years")
    if not year_tokens:
        raise ValueError("独立参考缺少保留年份列表")
    years = [_parse_int(t, "独立参考年份") for t in year_tokens]
    if years != sorted(set(years)):
        raise ValueError("独立参考年份列表未严格递增或有重复")

    orig_keys, sample_sha, ascii_sha = _parse_ref_keys(keys_csv, code_literal_type=code_literal_type)
    if (
        n != len(orig_keys)
        or g != len({k[0] for k in orig_keys})
        or df != g - 1
        or stata_model != "fe"
        or stata_clustvar != "code"
    ):
        raise ValueError("独立参考返回值与 e(sample) 样本键或模型/聚类元数据不符")
    if years != sorted({k[1] for k in orig_keys}):
        raise ValueError("独立参考年份列表与 e(sample) 不符")
    if complete - sum(rounds) != n:
        raise ValueError("独立参考 complete/rounds/N 不勾稽")

    missing_est = [c for c in r5c.ESTIMAND_COLS_10 if c not in seen_single]
    if missing_est:
        raise ValueError(f"独立参考缺少估计行：{missing_est}")
    estimates = {}
    omitted = []
    for col in r5c.ESTIMAND_COLS_10:
        toks = seen_single[col]
        if len(toks) != 5:
            raise ValueError(f"独立参考估计行 {col} 长度不等于 5")
        vals = [_parse_stata_num(tok) for tok in toks]
        estimates[col] = vals
        if vals[1] is None or vals[1] == 0.0:
            omitted.append(col)

    return dict(
        diagnostic="ok",
        keys=orig_keys,
        sample_sha256=sample_sha,
        ascii_lf_key_sha256=ascii_sha,
        N=n, G=g, df=df,
        rank=native_rank, native_rank=native_rank, stata_df_m=df_m,
        years=years, base=years[0],
        fe=["code", "year"], cluster="code",
        stata_model=stata_model, stata_clustvar=stata_clustvar,
        complete=complete, rounds=rounds, omitted=omitted,
        estimates=estimates,
    )


def execute_independent_reference(
    ledger,
    raw_13col_bytes: bytes,
    *,
    code_literal_type: str = "integer",
    seconds: int = r5c.DEFAULT_PILOT_ENGINE_SECONDS,
    control=lambda: "running",
    expected_ref_sha256: str | None = None,
) -> dict:
    """Execute adapted independent Stata 18 reference do-file on raw 13-col original-header CSV in AppContainer."""
    start = time.monotonic()
    do_bytes = r5c.ref_do_path().read_bytes()
    do_sha = sha(do_bytes)
    if expected_ref_sha256 and do_sha != expected_ref_sha256:
        return dict(
            success=False, exit=-1, program=do_sha, input=sha(raw_13col_bytes),
            diagnosis="独立参考程序摘要漂移，已拒绝执行", elapsed=round(time.monotonic() - start, 3),
        )
    env = rt.environment(ledger, rt.DEFAULTS["Stata"])
    exe_path = stata.find_stata(ledger)[0]
    result = dict(
        program=do_sha,
        input=sha(raw_13col_bytes),
        environment=env,
        verified=False,
        success=False,
        source_origin="r5_reference_twfe.do (adapted from read-only historical reference-v3-original.do)",
    )
    with tempfile.TemporaryDirectory(prefix="argo-r5-ref-") as tmp:
        root = Path(tmp).resolve()
        work = root / "work"
        work.mkdir()
        (root / "input.csv").write_bytes(raw_13col_bytes)
        (root / "reference.do").write_bytes(do_bytes)
        (work / "job.do").write_text(
            'clear all\nset more off\ncapture noisily do "../reference.do"\n'
            'local rc = _rc\ndisplay "AR5_REF_FINISH " c(stata_version) " " `rc\'\nexit, clear\n',
            encoding="utf-8",
        )
        try:
            rc, out = research_box.execute(
                exe_path, ["/e", "do", "job.do"], work, seconds, control,
                writable=work, projection=root, runtime_dir=None,
            )
            result["exit"] = rc
            log_raw = _read_ref_product(work / "job.log")
            parts = log_raw.split(". do job.do")
            log_txt = parts[-1] if len(parts) > 1 else log_raw
            m_end = re.search(r"(?m)^AR5_REF_FINISH ([0-9.]+) +(\d+)\s*$", log_txt)
            if not m_end:
                result["diagnosis"] = "未取得独立参考 Stata 完成标志"
                return result
            result.update(version=m_end[1], command=int(m_end[2]), log_sha256=sha(log_txt.encode("utf-8")))
            if rc or result["command"]:
                result["diagnosis"] = f"独立参考 Stata r({m_end[2]})"
                return result
            if m_end[1].split(".")[0] != "18" or (
                "\nARGOISM_R5_REF_COMPLETE" not in log_txt and "\nARGOISM_R5_REF_EMPTY" not in log_txt
            ):
                result["diagnosis"] = "独立参考 Stata 版本或日志完成标志不符"
                return result
            table_txt = _read_ref_product(work / "report.txt")
            keys_txt = _read_ref_product(work / "keys.csv")
            payload = parse_reference_report(table_txt, keys_txt, code_literal_type=code_literal_type)
            result.update(
                success=True,
                payload=payload,
                receipt=digest(payload),
                table_bytes=len(table_txt.encode("utf-8")),
                keys_bytes=len(keys_txt.encode("utf-8")),
                log_bytes=len(log_txt.encode("utf-8")),
            )
        except TimeoutError:
            result["diagnosis"] = "TimeoutError: 独立参考时间预算已用尽"
        except Exception as err:
            result["diagnosis"] = f"独立参考执行校验失败：{str(err)[:140]}"
        finally:
            result["elapsed"] = round(time.monotonic() - start, 3)
    return result


def _is_finite_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _compare_pair(name: str, left: dict | None, right: dict | None, *, atol: float, rtol: float, expected_rank: int | None):
    diffs = {}
    if not isinstance(left, dict) or not isinstance(right, dict):
        return dict(pair=name, match=False, sample_match=False, numeric_match=False,
                    differences={"missing_payload": True}, max_abs_diff=None, items_matched=0, items_total=50)
    if left.get("diagnostic") != "ok" or right.get("diagnostic") != "ok":
        return dict(pair=name, match=False, sample_match=False, numeric_match=False,
                    differences={"diagnostic": [left.get("diagnostic"), right.get("diagnostic")]},
                    max_abs_diff=None, items_matched=0, items_total=50)

    sample_ok = True
    lk, rk = left.get("keys"), right.get("keys")
    if not isinstance(lk, list) or not isinstance(rk, list):
        diffs["keys_missing"] = True
        sample_ok = False
    elif lk != rk:
        diffs["keys_mismatch"] = dict(left_n=len(lk), right_n=len(rk))
        sample_ok = False
    else:
        if left.get("sample_sha256") != right.get("sample_sha256"):
            diffs["sample_sha256"] = [left.get("sample_sha256"), right.get("sample_sha256")]
            sample_ok = False

    for meta_k in ("N", "G", "df", "years", "base", "fe", "cluster", "complete", "rounds", "omitted"):
        if left.get(meta_k) != right.get(meta_k):
            diffs[meta_k] = [left.get(meta_k), right.get(meta_k)]
            if meta_k in ("N", "G", "years", "complete", "rounds"):
                sample_ok = False
    if left.get("omitted") or right.get("omitted"):
        diffs["omitted_vars"] = [left.get("omitted"), right.get("omitted")]
    if expected_rank is not None:
        if left.get("rank") != expected_rank or right.get("rank") != expected_rank:
            diffs["design_rank"] = dict(expected=expected_rank, left=left.get("rank"), right=right.get("rank"))

    le, re_ = left.get("estimates") or {}, right.get("estimates") or {}
    matched_cnt = 0
    max_diff = 0.0
    num_ok = True
    for var in r5c.ESTIMAND_COLS_10:
        la, ra = le.get(var), re_.get(var)
        if not isinstance(la, list) or len(la) != 5 or not isinstance(ra, list) or len(ra) != 5:
            diffs[f"{var}.shape"] = True
            num_ok = False
            continue
        for idx, met in enumerate(METRICS):
            a, b = la[idx], ra[idx]
            if not (_is_finite_num(a) and _is_finite_num(b)):
                diffs[f"{var}.{met}"] = dict(reason="non_finite_or_missing", left=a, right=b)
                num_ok = False
                continue
            af, bf = float(a), float(b)
            lim = atol + rtol * max(abs(af), abs(bf))
            ad = abs(af - bf)
            max_diff = max(max_diff, ad)
            ok_item = ad <= lim
            if met == "se" and (af <= 0 or bf <= 0):
                ok_item = False
            if met == "p" and not (0.0 <= af <= 1.0 and 0.0 <= bf <= 1.0):
                ok_item = False
            if ok_item:
                matched_cnt += 1
            else:
                num_ok = False
                diffs[f"{var}.{met}"] = dict(left=af, right=bf, abs_diff=ad, limit=lim)
        if _is_finite_num(la[3]) and _is_finite_num(la[4]) and _is_finite_num(ra[3]) and _is_finite_num(ra[4]):
            if not (float(la[3]) < float(la[4]) and float(ra[3]) < float(ra[4])):
                diffs[f"{var}.ci_inverted"] = True
                num_ok = False

    return dict(
        pair=name,
        match=(not diffs and matched_cnt == 50),
        sample_match=sample_ok,
        numeric_match=(num_ok and matched_cnt == 50),
        items_matched=matched_cnt,
        items_total=50,
        max_abs_diff=max_diff,
        differences=diffs,
    )


def compare_three_way(
    stata_payload: dict | None,
    python_payload: dict | None,
    ref_payload: dict | None,
    *,
    atol: float = ATOL,
    rtol: float = RTOL,
    min_clusters: int = 30,
    code_literal_type: str = "integer",
    allowed_projection=None,
) -> dict:
    """Strict 3-way verification: Stata vs Python, Stata vs Ref, Python vs Ref (all 50 items + exact sample keys)."""
    proj = list(allowed_projection or r5c.ALLOWED_13)
    if proj != r5c.ALLOWED_13:
        return dict(
            three_way_match=False,
            quarantined=True,
            stage_failed="projection",
            headline_reason="实际授权投影与冻结 13 列不一致",
            tolerance=dict(atol=atol, rtol=rtol),
            pairs={},
            matrix=[],
        )

    # Check diagnostic & cluster threshold across all 3 engines
    diags = dict(
        stata=stata_payload.get("diagnostic") if isinstance(stata_payload, dict) else "missing",
        python=python_payload.get("diagnostic") if isinstance(python_payload, dict) else "missing",
        reference=ref_payload.get("diagnostic") if isinstance(ref_payload, dict) else "missing",
    )
    if any(v != "ok" for v in diags.values()):
        return dict(
            three_way_match=False,
            quarantined=True,
            stage_failed="diagnostic",
            headline_reason=f"三路存在未通过诊断：{diags}",
            diagnostics=diags,
            tolerance=dict(atol=atol, rtol=rtol),
            pairs={},
            matrix=[],
        )

    years = stata_payload.get("years") if isinstance(stata_payload.get("years"), list) else []
    expected_design_rank = len(panel.C) + len(years) if years else None
    g_vals = [int(p["G"]) for p in (stata_payload, python_payload, ref_payload) if isinstance(p, dict) and isinstance(p.get("G"), int)]
    if not g_vals or min(g_vals) < min_clusters:
        return dict(
            three_way_match=False,
            quarantined=True,
            stage_failed="clusters",
            headline_reason=f"有效企业簇数不足（当前最小 {min(g_vals) if g_vals else 0} < {min_clusters}）",
            diagnostics=diags,
            tolerance=dict(atol=atol, rtol=rtol),
            pairs={},
            matrix=[],
        )

    p_sp = _compare_pair("stata_vs_python", stata_payload, python_payload, atol=atol, rtol=rtol, expected_rank=expected_design_rank)
    p_sr = _compare_pair("stata_vs_ref", stata_payload, ref_payload, atol=atol, rtol=rtol, expected_rank=expected_design_rank)
    p_pr = _compare_pair("python_vs_ref", python_payload, ref_payload, atol=atol, rtol=rtol, expected_rank=expected_design_rank)
    all_pairs = {"stata_vs_python": p_sp, "stata_vs_ref": p_sr, "python_vs_ref": p_pr}
    three_ok = all(p["match"] for p in all_pairs.values())

    matrix = []
    for var in r5c.ESTIMAND_COLS_10:
        sa = (stata_payload.get("estimates") or {}).get(var) or [None] * 5
        pa = (python_payload.get("estimates") or {}).get(var) or [None] * 5
        ra = (ref_payload.get("estimates") or {}).get(var) or [None] * 5
        for idx, met in enumerate(METRICS):
            sv, pv, rv = sa[idx], pa[idx], ra[idx]
            all_fin = _is_finite_num(sv) and _is_finite_num(pv) and _is_finite_num(rv)
            if all_fin:
                sf, pf, rf = float(sv), float(pv), float(rv)
                d_sp, d_sr, d_pr = abs(sf - pf), abs(sf - rf), abs(pf - rf)
                lim_sp = atol + rtol * max(abs(sf), abs(pf))
                lim_sr = atol + rtol * max(abs(sf), abs(rf))
                lim_pr = atol + rtol * max(abs(pf), abs(rf))
                ok_m = (d_sp <= lim_sp and d_sr <= lim_sr and d_pr <= lim_pr)
                if met == "se" and min(sf, pf, rf) <= 0:
                    ok_m = False
                if met == "p" and not all(0.0 <= x <= 1.0 for x in (sf, pf, rf)):
                    ok_m = False
                matrix.append(dict(
                    variable=var, metric=met,
                    stata=sf, python=pf, reference=rf,
                    diff_sp=d_sp, diff_sr=d_sr, diff_pr=d_pr,
                    limit_sp=lim_sp, limit_sr=lim_sr, limit_pr=lim_pr,
                    matched=ok_m,
                ))
            else:
                matrix.append(dict(
                    variable=var, metric=met,
                    stata=sv, python=pv, reference=rv,
                    diff_sp=None, diff_sr=None, diff_pr=None,
                    limit_sp=None, limit_sr=None, limit_pr=None,
                    matched=False,
                ))

    ascii_sha = None
    if stata_payload.get("keys") and p_sp["sample_match"] and p_sr["sample_match"]:
        try:
            ascii_sha = r5_preflight.ascii_lf_key_sha256(
                stata_payload["keys"], numeric_sort=(code_literal_type == "integer")
            )
        except UnicodeEncodeError:
            ascii_sha = None

    core_arr = (stata_payload.get("estimates") or {}).get(panel.X)
    core = None
    direction = None
    significance = None
    matches_prespec_dir = None
    if isinstance(core_arr, list) and len(core_arr) == 5 and all(_is_finite_num(x) for x in core_arr):
        cb, cse, cp, clo, chi = [float(x) for x in core_arr]
        core = dict(variable=panel.X, b=cb, se=cse, p=cp, lower=clo, upper=chi, engine="Stata")
        direction = "正向" if cb > 0 else ("负向" if cb < 0 else "零")
        significance = "双侧显著" if cp < 0.05 else "未达 5%"
        matches_prespec_dir = (cb > 0)

    # Separate engine native rank vs normalized design rank (do NOT confuse with df_r)
    ranks = dict(
        normalized_design_rank=expected_design_rank,
        stata_native_rank=stata_payload.get("rank"),
        python_within_rank=python_payload.get("rank"),
        reference_native_rank=ref_payload.get("native_rank", ref_payload.get("rank")),
        residual_cluster_df=stata_payload.get("df"),
        note="规范化设计秩 = 9 项控制 + 年份总数；与聚类残差自由度 df = G − 1 严格区分。",
    )
    max_all = max(
        (p["max_abs_diff"] for p in all_pairs.values() if p.get("max_abs_diff") is not None),
        default=None,
    )
    stage_failed = None if three_ok else (
        "sample" if not all(p["sample_match"] for p in all_pairs.values()) else "numeric"
    )
    headline = (
        MATCH_HEADLINE
        if three_ok
        else f"三路核验未通过（阶段：{stage_failed}），结果已隔离"
    )
    return dict(
        three_way_match=three_ok,
        quarantined=(not three_ok),
        stage_failed=stage_failed,
        headline_reason=headline,
        diagnostics=diags,
        tolerance=dict(atol=atol, rtol=rtol),
        min_clusters=min_clusters,
        pairs=all_pairs,
        max_abs_diff=max_all,
        matrix=matrix,
        ranks=ranks,
        sample=dict(
            complete=stata_payload.get("complete"),
            rounds=stata_payload.get("rounds"),
            N=stata_payload.get("N"),
            G=stata_payload.get("G"),
            years=stata_payload.get("years"),
            base=stata_payload.get("base"),
            df=stata_payload.get("df"),
            fe=stata_payload.get("fe"),
            cluster=stata_payload.get("cluster"),
            internal_sample_sha256=stata_payload.get("sample_sha256"),
            ascii_lf_key_sha256=ascii_sha,
            key_digest_format=(
                "decimal code,year sorted numerically; ASCII; LF after each pair; no header"
                if code_literal_type == "integer"
                else "string code,year sorted lexicographically; ASCII; LF after each pair; no header"
            ),
        ),
        core=core,
        direction=direction,
        significance=significance,
        pre_specified_direction="+",
        direction_matches_prespecified=matches_prespec_dir,
    )


def build_research_memo(pilot_run: dict, plan_body: dict, three_way: dict | None, *, include_numbers: bool = True) -> str:
    """Build concise, honest Chinese research memo distinguishing numerical parity, direction, uncertainty & boundaries."""
    origin = plan_body.get("evidence_origin", "synthetic")
    origin_lbl = (
        "虚构练习数据（SYNTHETIC · 非真实 D02）" if origin == "synthetic"
        else ("测试策略替身（SYNTHETIC_POLICY_TEST）" if origin == "synthetic_policy_test"
              else "真实公开非敏感 A0（已获本机定向准入）")
    )
    pf = plan_body.get("preflight") or {}
    idents = plan_body.get("identities") or {}
    src_id = idents.get("source") or {}
    snap_id = idents.get("snapshot") or {}
    proj_id = idents.get("projection") or {}
    asset = plan_body.get("asset") or {}
    src_sha = str(src_id.get("sha256") or asset.get("file_sha256") or "")
    src_cols = src_id.get("columns") or asset.get("source_columns") or pf.get("columns")
    src_bytes = src_id.get("bytes") or asset.get("source_bytes")
    proj_sha = str(proj_id.get("sha256") or asset.get("view_hash") or "")
    proj_bytes = proj_id.get("bytes") or asset.get("projection_bytes")
    proj_cols = len(proj_id.get("columns") or plan_body.get("allowed_columns") or [])
    dict_sha = str(snap_id.get("dictionary_hash") or asset.get("dictionary_hash") or "")
    lines = [
        f"# 研究备忘录 · {r5c.CHILD_ID}",
        "",
        f"- **数据身份**：{origin_lbl}",
        f"- **父计划与子试验**：`{r5c.PARENT_PLAN_LABEL}`（台账摘要 `{r5c.PARENT_LEDGER_SHA256[:12]}…`）→ `{r5c.CHILD_ID}`",
        f"- **批次标识**：`{pilot_run['id']}` · 快照 `{(snap_id.get('snapshot_id') or asset.get('snapshot_id') or '—')[:12]}…` · 字典 `{dict_sha[:12]}…`",
        f"- **源文件（不可变原件）**：{src_cols or '—'} 列 · {src_bytes if src_bytes is not None else '—'} 字节 · SHA-256 `{src_sha[:12]}…`",
        f"- **授权计算投影（有序）**：{proj_cols or 13} 列 · {proj_bytes if proj_bytes is not None else '—'} 字节 · SHA-256 `{proj_sha[:12]}…`",
        f"- **状态阶梯**：已冻结 · 主计算/参考 {'已核验一致' if (three_way or {}).get('three_way_match') else '未通过或未完成'} · **正式接纳：否（accepted=false）**",
        "",
        "## 样本流转与流失",
        "",
        f"- 原始输入行：{src_id.get('rows', pf.get('rows', '—'))} 行 × {src_cols or '—'} 列（模型严格投影 {proj_cols or 13} 列，其余列已隔离）",
        f"- 缺失并集：{pf.get('missing_union', '—')} 行（逐列缺失可能重叠：{json.dumps(pf.get('missing') or {}, ensure_ascii=False)}）",
        f"- 完整观测：{(three_way or {}).get('sample', {}).get('complete', pf.get('complete', '—'))} 行",
        f"- 迭代单例剔除轮次：{(three_way or {}).get('sample', {}).get('rounds', pf.get('singleton_losses', '—'))}",
    ]
    samp = (three_way or {}).get("sample") or {}
    if samp.get("N") is not None:
        yrs = samp.get("years") or []
        yr_txt = f"{yrs[0]}–{yrs[-1]}" if yrs else "—"
        lines.append(f"- 最终估计样本：`N = {samp.get('N')}`、`G = {samp.get('G')}` 个企业簇、年份 `{yr_txt}`、基期 `{samp.get('base')}`、`df = {samp.get('df')}`")
        if samp.get("ascii_lf_key_sha256"):
            lines.append(f"- 样本键摘要（ASCII LF）：`{samp['ascii_lf_key_sha256']}`")
    lines += ["", "## 核心估计与核验", ""]
    if not include_numbers or not isinstance(three_way, dict):
        lines.append("- 当前阶段或披露范围未包含数值汇总。")
    elif three_way.get("three_way_match") and three_way.get("core"):
        c = three_way["core"]
        dir_note = "与事前预期方向（正向）一致" if three_way.get("direction_matches_prespecified") else "与事前预期方向（正向）相反，按实测原样保留（未改模型或样本）"
        sig_note = "在 5% 双侧水平显著" if c["p"] < 0.05 else "未达 5% 双侧显著性水平，按实测原样保留（未筛选显著性）"
        lines += [
            f"- **核心变量 `ln数字化转型`（Stata 主估计）**：`β = {c['b']:.6f}`，企业聚类 `SE = {c['se']:.6f}`，`p = {c['p']:.6g}`，95% CI `[{c['lower']:.6f}, {c['upper']:.6f}]`",
            f"- **方向与不确定性**：{three_way['direction']}（{dir_note}）；{three_way['significance']}（{sig_note}）。",
            f"- **三路数值复核**：Stata 主估计 / Python 复算 / 独立 Stata 参考 全部 **50/50 项通过**（容差 `1e-8 + 1e-6 × max(|a|,|b|)`，最大绝对差 `{three_way.get('max_abs_diff'):.3e}`）。",
        ]
    else:
        lines += [
            f"- **核验状态**：未通过/已隔离（`{three_way.get('headline_reason')}`）。",
            "- 数值未获准作为研究汇总呈现，原始诊断已在本机受限证据区保留。",
        ]
    lines += [
        "",
        "## 解释边界与未执行检验",
        "",
        "- **仅条件关联**：三路共用同一数据切片，仅构成**计算复核**，不构成独立留出样本验证，也不证明因果关系。",
        "- **竞争性解释（未排除）**：高能力企业自选择、地区数字基础设施差异、行业时变趋势等可能同时影响数字化转型与生产率。",
        "- **未执行 / 明确排除**：`hq`（未执行）、`soe`（禁止入模）、行业 × 年份固定效应（未运行）、滞后一期（未运行）、逐企业留一（本批次规模已关闭）。",
        "- **禁止声明**：本备忘录不得升级为“正式接纳”“因果结论”或“复现原论文”。",
    ]
    return "\n".join(lines) + "\n"


def sanitize_text_no_paths(text: str) -> str:
    if not isinstance(text, str):
        return ""
    return _PATH_LEAK_RE.sub("[redacted-path]", text)


def scan_for_leaks(obj, *, extra_sentinels=None) -> list[str]:
    """Scan serialized delegate/default payloads for forbidden paths, tokens, excluded columns, or sentinels."""
    blob = obj if isinstance(obj, str) else canonical(obj)
    hits = []
    for pat, label in (
        (r"[A-Za-z]:\\Users\\", "windows_user_path"),
        (r"argo-v3-[a-z0-9]+", "sandbox_temp_dir"),
        (r"argo-r5-ref-[a-z0-9]+", "ref_temp_dir"),
        (r"r5d_[A-Za-z0-9_-]{12,}", "delegate_token"),
        (r"owner\.token", "owner_token_ref"),
        (r"fixture_padding", "padding_column_name"),
        (r"R5_SYNTH_ONLY_NEVER_EXPORT", "padding_sentinel_value"),
        (r"unused_\d{2}", "unused_column_name"),
    ):
        if re.search(pat, blob, re.IGNORECASE):
            hits.append(label)
    for sent in (extra_sentinels or []):
        if sent and str(sent) in blob:
            hits.append(f"sentinel:{str(sent)[:16]}")
    return sorted(set(hits))


def _sha256(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _engine_success(tw):
    engines = tw["engines"]
    if set(engines) != {"stata", "python", "reference"}:
        return False
    for result in engines.values():
        if (type(result["exit"]) is not int or result["exit"] != 0
                or result.get("success", True) is not True
                or not _sha256(result["receipt"]) or not _sha256(result["program"])):
            return False
    ref = engines["reference"]
    return (ref["success"] is True and _sha256(ref["input"]) and not ref.get("diagnosis")
            and type(ref["command"]) is int and ref["command"] == 0
            and all(str(engines[k]["version"]).split(".")[0] == "18" for k in ("stata", "reference")))


def payloads_match(tw, stata_result, python_result, ref_payload):
    """The coordinator has the restricted originals. Never put raw payloads in a ZIP."""
    try:
        for k, result in (("stata", stata_result), ("python", python_result)):
            engine = tw["engines"][k]
            if (result["success"] is not True or digest(result["payload"]) != engine["receipt"]
                    or any(result.get(field) != value for field, value in engine.items())):
                return False
        return digest(ref_payload) == tw["engines"]["reference"]["receipt"]
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def _headline_matches(tw, rows):
    core = tw["core"]
    if core["variable"] != panel.X or core["engine"] != "Stata":
        return False
    if any(not _is_finite_num(core[m]) or core[m] != rows[panel.X, m]["stata"] for m in METRICS):
        return False
    b, p = core["b"], core["p"]
    return (tw["direction"] == ("正向" if b > 0 else "负向" if b < 0 else "零")
            and tw["significance"] == ("双侧显著" if p < 0.05 else "未达 5%")
            and tw["pre_specified_direction"] == "+"
            and tw["direction_matches_prespecified"] is (b > 0))


def matrix_valid(tw, pf):
    """Verify sample, 150 pair comparisons, engine outcomes and the displayed summary."""
    try:
        if (tw["three_way_match"] is not True or tw["quarantined"] is not False
                or tw["stage_failed"] is not None or not _engine_success(tw)
                or tw["headline_reason"] != MATCH_HEADLINE
                or tw["diagnostics"] != dict(stata="ok", python="ok", reference="ok")
                or tw["tolerance"] != dict(atol=ATOL, rtol=RTOL) or tw["min_clusters"] != 30):
            return False
        sample = tw["sample"]
        if (tw["ranks"]["residual_cluster_df"] != sample["df"]
                or tw["ranks"]["normalized_design_rank"] != len(panel.C) + len(sample["years"])
                or any(sample[k] != pf[k] for k in ("N", "G", "df", "years", "complete"))
                or sample["rounds"] != pf["singleton_losses"]
                or sample["ascii_lf_key_sha256"] != pf["reference_key_sha256"]
                or not _sha256(sample["ascii_lf_key_sha256"]) or not _sha256(sample["internal_sample_sha256"])
                or sample["base"] != min(pf["years"]) or sample["df"] != sample["G"] - 1
                or sample["G"] < 30 or sample["N"] < sample["G"] or sample["fe"] != ["code", "year"]
                or sample["cluster"] != "code" or sample["N"] != pf["complete"] - sum(pf["singleton_losses"])
                or pf["rows"] != pf["complete"] + pf["missing_union"]):
            return False
        engines = ("stata", "python", "reference")
        pairs = ("stata_vs_python", "stata_vs_ref", "python_vs_ref")
        maxima = dict.fromkeys(pairs, 0.0)
        for pair in pairs:
            d = tw["pairs"][pair]
            if (d["pair"] != pair or d["items_matched"] != 50 or d["items_total"] != 50 or d["differences"]
                    or not all(d[k] is True for k in ("match", "sample_match", "numeric_match"))):
                return False
        expected = {(v, m) for v in r5c.ESTIMAND_COLS_10 for m in METRICS}
        rows = {(x["variable"], x["metric"]): x for x in tw["matrix"]}
        if len(tw["matrix"]) != 50 or rows.keys() != expected or not _headline_matches(tw, rows):
            return False
        for (var, metric), row in rows.items():
            if row["matched"] is not True or not all(_is_finite_num(row[e]) for e in engines):
                return False
            for e in engines:
                if metric == "se" and row[e] <= 0:
                    return False
                if metric == "p" and not 0 <= row[e] <= 1:
                    return False
                if metric == "b" and not rows[var, "lower"][e] < row[e] < rows[var, "upper"][e]:
                    return False
            st, py, ref = (row[e] for e in engines)
            for name, (key, a, b) in zip(pairs, (("sp", st, py), ("sr", st, ref), ("pr", py, ref))):
                limit = ATOL + RTOL * max(abs(a), abs(b))
                diff = abs(a - b)
                if diff > limit or row["diff_" + key] != diff or row["limit_" + key] != limit:
                    return False
                maxima[name] = max(maxima[name], diff)
        return (tw["max_abs_diff"] == max(maxima.values())
                and all(tw["pairs"][k]["max_abs_diff"] == maxima[k] for k in pairs))
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        return False


def frozen_digest(batch_kind, evidence_origin, snapshot, source_sha, projection_sha, ref_sha, policy):
    """Exact R5 v2 contract shared by approval and verification, without local code versions."""
    return digest(dict(
        materials=policy["materials"], export=policy["export"],
        child_id=r5c.CHILD_ID, parent_ledger_sha256=r5c.PARENT_LEDGER_SHA256,
        batch_kind=batch_kind, evidence_origin=evidence_origin,
        snapshot_id=snapshot["snapshot_id"], manifest_hash=snapshot["manifest_hash"],
        dictionary_hash=snapshot["dictionary_hash"], view_hash=projection_sha,
        source_file_sha256=source_sha, projection_sha256=projection_sha,
        owner_display=policy["owner_display"], delegate_summary=policy["delegate_summary"],
        allowed_columns=list(r5c.ALLOWED_13), estimator="xtreg fe vce(cluster code)",
        fe=["code", "year"], cluster="code", outcome="TFP_LP", exposure=panel.X, controls=list(panel.C),
        hq_status="未执行", soe_status="不入模", ref_do_sha256=ref_sha,
    ))


def _plan_matches(plan, *, archived):
    ids = plan["identities"]
    source, snap, projection = (ids[k] for k in ("source", "snapshot", "projection"))
    asset = plan["asset_digests" if archived else "asset"]
    pf = plan["preflight_summary" if archived else "preflight"]
    contract = plan if archived else plan["estimator_contract"]
    policy = plan["disclosure"]
    fixed = dict(outcome="TFP_LP", exposure=panel.X, controls=list(panel.C), fe=["code", "year"], cluster="code")
    if (plan["batch_kind"], plan["evidence_origin"]) not in {
        ("synthetic_practice", "synthetic"), ("real_public_a0", "real_public_a0"),
        ("real_public_a0", "synthetic_policy_test"),
    }:
        return False
    if (any(contract[k] != v for k, v in fixed.items())
            or plan["parent_plan_label"] != r5c.PARENT_PLAN_LABEL
            or plan["parent_ledger_sha256"] != r5c.PARENT_LEDGER_SHA256
            or plan["child_id"] != r5c.CHILD_ID or plan["hq_status"] != "未执行" or plan["soe_status"] != "不入模"
            or plan["allowed_columns"] != list(r5c.ALLOWED_13)
            or policy["destination"] != "local" or policy["external_llm"] is not False
            or any(type(policy[k]) is not bool for k in ("materials", "export", "owner_display", "delegate_summary"))
            or (policy["export"] and not policy["materials"]) or (policy["materials"] and not policy["owner_display"])):
        return False
    if not archived and (contract["expected_direction"] != "+" or contract["atol"] != ATOL
                         or contract["rtol"] != RTOL or contract["min_clusters"] != 30):
        return False
    if not all(_sha256(h) for h in (snap["manifest_hash"], snap["dictionary_hash"], source["sha256"],
                                     projection["sha256"], plan["ref_do_sha256"])):
        return False
    if (not snap["snapshot_id"] or any(asset[k] != snap[k] for k in ("snapshot_id", "manifest_hash", "dictionary_hash"))
            or not source["sha256"] == asset["file_sha256"] == pf["source_file_sha256"]
            or not projection["sha256"] == asset["view_hash"] == asset["projection_sha256"] == pf["projection_sha256"]
            or not source["rows"] == projection["rows"] == pf["rows"]
            or source["bytes"] != asset["source_bytes"] or source["columns"] != asset["source_columns"]
            or projection["bytes"] != asset["projection_bytes"] or projection["columns"] != plan["allowed_columns"]
            or not asset["projection_columns"] == pf["columns"] == len(plan["allowed_columns"])):
        return False
    if not archived and any(pf[k] != asset[k] for k in (
            "source_columns", "source_bytes", "projection_bytes", "projection_columns")):
        return False
    return plan["frozen_spec_digest"] == frozen_digest(
        plan["batch_kind"], plan["evidence_origin"], snap, source["sha256"], projection["sha256"],
        plan["ref_do_sha256"], policy)


def identity_valid(tw, plan, run, events, attempts, *, archived=False, registering=False):
    """Compare the records, never the historical producer's code hash to today's checkout."""
    try:
        if not _plan_matches(plan, archived=archived):
            return False
        rid = run["pilot_run_id" if archived else "id"]
        if (not rid or plan["pilot_run_id" if archived else "run_id"] != rid
                or any(run[k] != plan[k] for k in ("child_id", "batch_kind", "evidence_origin"))
                or any(row["run_id"] != rid for row in events + attempts)
                or run["budget_used"] != dict(stata_main=1, python_check=1, stata_ref=1)):
            return False
        approved, = [e for e in events if e["verb"] == "approved"]
        approval = approved["payload"]
        if (approved["node"] != "preflight_recheck" or not approval["r2_run_id"] or not approval["r3_task_id"]
                or approval["frozen_spec_digest"] != plan["frozen_spec_digest"]):
            return False
        ref = tw["engines"]["reference"]
        attempt, = attempts
        action = dict(run_id=rid, node="independent_ref", tool="stata18_ref", input_digest=ref["input"])
        if (attempt["action_key"] != digest(action) or any(attempt[k] != v for k, v in action.items())
                or attempt["state"] != "succeeded" or attempt["error"] or not attempt["end"]
                or not ref["input"] == attempt["input_digest"] == plan["identities"]["projection"]["sha256"]
                or not ref["receipt"] == attempt["receipt_hash"] == attempt["output_digest"]
                or not _sha256(ref["receipt"]) or ref["program"] != plan["ref_do_sha256"]
                or ref["success"] is not True or ref["exit"] != 0 or ref["command"] != 0):
            return False
        if archived:
            if (run["identities"] != plan["identities"] or run["accepted"] is not False
                    or not plan["disclosure"]["export"] or not plan["disclosure"]["owner_display"]):
                return False
            final = run["identities"]["final_sample"]
            if (any(final[k] != tw["sample"][k] for k in (
                    "N", "G", "years", "base", "df", "complete", "rounds", "ascii_lf_key_sha256"))
                    or final.get("sample_sha256") not in (None, tw["sample"]["internal_sample_sha256"])):
                return False
            ladder = {x["key"]: x["done"] for x in run["status_ladder"]}
            if len(run["status_ladder"]) != len(ladder) or ladder != {k: k != "human_accepted" for k in r5c.STATUS_LADDER}:
                return False
        elif (run["plan_id"] != plan["id"] or run["ref_meta"] != ref or attempt["receipt_payload"] != ref
              or any(approval[k] != run[k] or run[k] != plan[k] for k in ("r2_run_id", "r3_task_id"))):
            return False
        if [e["seq"] for e in events] != list(range(1, len(events)+1)) or approved["seq"] != 1:
            return False
        if registering:
            return run["phase"] == "active" and not any(e["verb"] == "verified" for e in events)
        verified, = [e for e in events if e["verb"] == "verified"]
        outcome = verified["payload"]
        if (run["phase"] != "complete" or run["terminal_reason"] or verified["node"] != "memo_archive"
                or verified["seq"] <= approved["seq"] or outcome["three_way_match"] is not True
                or any(e["verb"] in ("quarantined", "revoked", "cancelled", "failed") for e in events)
                or (plan["disclosure"]["owner_display"] and outcome["max_abs_diff"] != tw["max_abs_diff"])):
            return False
        # R6.4 had only the attempt receipt. R1 additionally binds every result field at registration.
        if plan.get("verification_version", 1) not in (1, 2):
            return False
        if "result_digest" in outcome or plan.get("verification_version") == 2:
            return outcome["result_digest"] == digest(tw)
        return True
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return False


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON member")
    return obj


def _decode(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)


def _memo_matches(raw, plan, tw):
    # Old sanitized plans omit per-column missing counts. Check the reported union and
    # every other generated line without inferring the omitted per-column breakdown.
    view = dict(plan, preflight=plan["preflight_summary"])
    expected = sanitize_text_no_paths(build_research_memo({"id": plan["pilot_run_id"]}, view, tw))
    text = raw.decode("utf-8")
    if "missing" in view["preflight"]:
        return text == expected
    def lines(value):
        return [s.split("（逐列缺失可能重叠", 1)[0] if s.startswith("- 缺失并集：") else s
                for s in value.splitlines()]
    return lines(text) == lines(expected)


def verify_evidence_bundle(path_or_zip: str | Path) -> dict:
    """Read-only evaluation of the manifest, statistics and frozen evidence separately."""
    result = dict(ok=False, files_ok=False, numeric_ok=False, identity_ok=False, memo_ok=False,
                  matrix_items=0, matrix_tolerance_ok=False, verified_files=0, total_manifest_files=0,
                  missing_files=[], sha_mismatches=[], re_estimated=False, scope="archived",
                  limitations=["离线包不含三路原始载荷，不能重新计算原始回执摘要或证明来源真实性。"])
    p = Path(path_or_zip)
    required = {"summary.json", "plan.json", "three-way.json", "events.jsonl", "attempts.jsonl", "memo.md"}
    try:
        if p.is_file() and p.suffix.lower() == ".zip":
            with zipfile.ZipFile(p) as zf:
                if len(zf.namelist()) != len(set(zf.namelist())):
                    return dict(result, error="证据包文件重名")
                files = {name: zf.read(name) for name in zf.namelist()}
        elif p.is_dir():
            files = {f.relative_to(p).as_posix(): f.read_bytes() for f in p.rglob("*") if f.is_file()}
        else:
            return dict(result, error="证据包路径不存在或格式不支持")
        manifest = _decode(files["manifest.json"])
        if not isinstance(manifest, dict):
            return dict(result, error="文件清单格式错误")
        missing = sorted((required | set(manifest)) - files.keys())
        mismatches = [dict(file=k, expected=v, actual=sha(files[k])) for k, v in manifest.items()
                      if k in files and sha(files[k]) != v]
        result.update(total_manifest_files=len(manifest), missing_files=missing, sha_mismatches=mismatches,
                      verified_files=len(manifest) - len(set(missing) & set(manifest)) - len(mismatches),
                      files_ok=not missing and not mismatches and set(manifest) == required
                      and set(files) == required | {"manifest.json"})
        tw = _decode(files["three-way.json"])
        plan = _decode(files["plan.json"])
        pf = dict(plan["preflight_summary"], reference_key_sha256=plan["reference_key_sha256"])
        result["matrix_items"] = len(tw.get("matrix") or [])
        result["numeric_ok"] = result["matrix_tolerance_ok"] = matrix_valid(tw, pf)
        summary = _decode(files["summary.json"])
        events, attempts = ([_decode(line) for line in files[name].splitlines()]
                            for name in ("events.jsonl", "attempts.jsonl"))
        if plan.get("verification_version") != 2:
            result["limitations"].append("历史版本未单独封存主 Stata 与 Python 的回执副本，只能核对现有记录。")
        result["identity_ok"] = identity_valid(tw, plan, summary, events, attempts, archived=True)
        result["memo_ok"] = _memo_matches(files["memo.md"], plan, tw)
        result["ok"] = all(result[k] for k in ("files_ok", "numeric_ok", "identity_ok", "memo_ok"))
    except (KeyError, ValueError, TypeError, IndexError, OSError, OverflowError, AttributeError,
            RuntimeError, zipfile.BadZipFile, EOFError):
        result["error"] = "证据缺失或格式异常，无法完成核验"
    return result


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 2:
        print("Usage: python -B -m argoism.r5_verify <bundle.zip | evidence_dir>")
        raise SystemExit(2)
    res = verify_evidence_bundle(sys.argv[1])
    print(json.dumps(res, ensure_ascii=False, indent=2))
    raise SystemExit(0 if res["ok"] else 1)
