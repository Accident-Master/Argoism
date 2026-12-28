"""Arithmetic checks for the optional simulation result contract. No estimation."""
from decimal import Decimal
from math import sqrt, isfinite
from statistics import NormalDist

Z95 = NormalDist().inv_cdf(.975)
METHODS = ("ols", "cluster")
CELLS = ("both", "ols_only", "cluster_only", "n00")


def close(given, expected):
    # JSON numbers omit trailing zeroes. Allow half a displayed unit, capped at
    # one decimal place for whole/short percentages, plus float noise.
    decimals = max(1, -Decimal(str(given)).as_tuple().exponent)
    return abs(given - expected) <= .5 * 10 ** -decimals + 1e-9


def check_row(row, index, errors, warnings):
    def note(key, reason, dest=errors):
        dest.append(f"第 {index} 行 · {key} · {reason}")

    def count(key, source=row):
        if key not in source:
            return None
        value = source[key]
        if type(value) is not int or not 0 <= value <= 2**53 - 1:
            note(key, "需要非负安全整数")
            return None
        return value

    def metric(key, expected=None, lo=-100, hi=100, required=False):
        if key not in row:
            if required:
                note(key, "未提供，未核验", warnings)
            return
        v = row[key]
        if type(v) not in (int, float) or not lo <= v <= hi or not isfinite(v):
            note(key, "超出范围或非有限数")
        elif expected is None:
            note(key, "缺少计算依据，未核验", warnings)
        elif not close(v, expected):
            note(key, "与计数复算不一致")

    total = count("attempted")
    sizes, rejects = {}, {}
    for name in METHODS:
        valid, rejected, failed = (count(name + "_" + k) for k in ("valid", "rejections", "failures"))
        sizes[name], rejects[name] = valid, rejected
        if total is not None:
            if valid is not None and valid > total:
                note(name+"_valid", "超过尝试次数")
            if failed is not None and (failed > total or valid is not None and valid + failed != total):
                note(name+"_failures", "失败数与有效数、尝试数不符")
            if rejected is not None and rejected > total:
                note(name+"_rejections", "超过尝试次数")
        if valid == 0:
            note(name+"_valid", "比例分母不能为零")
        if valid is not None and rejected is not None and rejected > valid:
            note(name+"_rejections", "拒绝数超过有效数")
        if total is None or failed is None:
            note(name+"_failures", "尝试数或失败数缺失，未核验", warnings)
        p = rejected / valid if valid and rejected is not None and rejected <= valid else None
        metric(name+"_rate_pct", 100*p if p is not None else None, 0, required=True)
        metric(name+"_mcse_pct", 100*sqrt(p*(1-p)/valid) if p is not None else None, 0, required=True)

    if not any(k.startswith("paired_") for k in row):
        return
    n = count("paired_valid")
    cells = row.get("paired_counts", {})
    if not isinstance(cells, dict):
        note("paired_counts", "四格必须是对象")
        return
    values = [count(k, cells) for k in CELLS]
    complete = None not in values
    if not complete or n is None:
        note("paired_counts", "配对有效数或四格缺失，未核验", warnings)
    if complete:
        if n is not None and sum(values) != n:
            note("paired_valid", "四格合计与配对有效数不一致")
        n = sum(values)
    if n == 0:
        note("paired_valid", "配对分母不能为零")
    if n is not None:
        if total is not None and (n > total or None not in sizes.values() and sum(sizes.values())-total > n):
            note("paired_valid", "配对数与两法有效样本的交集不符")
        for name in METHODS:
            valid, rejected = sizes[name], rejects[name]
            if valid is not None and n > valid:
                note("paired_valid", "超过 "+name+" 有效数")
            if complete and rejected is not None:
                paired = cells["both"] + cells[name+"_only"]
                # Unpaired draws can account for additional marginal rejections.
                if rejected < paired or valid is not None and rejected-paired > valid-n:
                    note(name+"_rejections", "与配对子样本的拒绝数不相容")
    diff = se = None
    if complete and n:
        _, a, b, _ = values
        diff = 100*(a-b)/n
        if n > 1:
            se = 100*sqrt((n*(a+b)-(a-b)**2)/(n*n*(n-1)))
    metric("paired_diff_pp", diff, required=True)
    metric("paired_mcse_pp", se, 0, required=True)
    for side, sign in (("low", -1), ("high", 1)):
        metric("paired_ci95_"+side+"_pp", diff+sign*Z95*se if se is not None else None, -300, 300)


def simulation(payload):
    rows = payload.get("结果表") if isinstance(payload, dict) else None
    errors, warnings = [], []
    if not isinstance(rows, list) or not any(
        isinstance(row, dict) and any(key in row for key in ("ols_rate_pct","cluster_rate_pct","paired_counts"))
        for row in rows
    ):
        return None
    if len(rows) > 100:
        errors.append("模拟表超过 100 行，无法逐行核验")
    else:
        for i, row in enumerate(rows, 1):
            if isinstance(row, dict):
                check_row(row, i, errors, warnings)
            else:
                errors.append(f"第 {i} 行 · 需要统计对象")
    return dict(status="contradiction" if errors else "unverified" if warnings else "consistent",
                errors=errors, warnings=warnings)
