"""R3-07 / R3-R1 Group D: Pre-registered leave-one-entity-out diagnostic (loo.twfe.v1).

Computes exact post-singleton-pruning G per subset for BOTH preview precheck and execution.
Hides ALL invertible batch summaries whenever ANY subset's effective G < min_disclosure_clusters.
"""
import collections
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from argoism.core import digest
from argoism import r3_contracts as rc

ALGO_VERSION = "loo.twfe.v1"


def iter_singleton_prune(keys):
    """Pure simultaneous entity & year singleton pruning matching the worker and Stata/Python exactly."""
    cur = list(keys)
    rounds = []
    while cur:
        ec = collections.Counter(k[0] for k in cur)
        yc = collections.Counter(k[1] for k in cur)
        kept = [k for k in cur if ec[k[0]] > 1 and yc[k[1]] > 1]
        if len(kept) == len(cur):
            break
        rounds.append(len(cur) - len(kept))
        cur = kept
    return cur, rounds


def precheck_loo_clusters(keys, *, max_entities=rc.DEFAULT_LOO_MAX_ENTITIES, min_disclosure_clusters=rc.MIN_DISCLOSURE_CLUSTERS):
    """Exact pre-execution check of post-pruning effective G for EVERY leave-one-entity-out subset."""
    main_keys, _ = iter_singleton_prune([(k[0], int(k[1])) for k in keys])
    entities = sorted({k[0] for k in main_keys})
    planned = len(entities)
    min_g = None
    restricted_count = 0
    for ei in entities:
        sub = [k for k in main_keys if k[0] != ei]
        kept, _ = iter_singleton_prune(sub)
        g_eff = len({k[0] for k in kept})
        min_g = g_eff if min_g is None else min(min_g, g_eff)
        if g_eff < min_disclosure_clusters:
            restricted_count += 1
    disclosure_allowed = bool(planned > 0 and restricted_count == 0 and (min_g or 0) >= min_disclosure_clusters)
    risk = "none" if disclosure_allowed else "restricted"
    note = (
        f"预检 {planned} 个留一子样本，最小有效簇数 {min_g} ≥ {min_disclosure_clusters}，满足披露门槛。"
        if disclosure_allowed
        else f"低簇披露风险：预计 {restricted_count}/{planned} 个留一子样本经单例迭代后有效簇数低于 {min_disclosure_clusters}（默认隐藏批次数值汇总，仅保留主估计与覆盖状态）。"
    )
    return dict(
        planned_entities=planned,
        feasible=(planned <= max_entities),
        min_subset_g=min_g,
        restricted_count=restricted_count,
        disclosure_allowed=disclosure_allowed,
        disclosure_risk=risk,
        disclosure_min_clusters=min_disclosure_clusters,
        note=note,
    )


# Standalone worker script run inside ARGOISM_SCIENCE with -I -B -X utf8.
_LOO_WORKER = r'''
import collections
import csv
import hashlib
import json
import math
import sys

import numpy as np
from scipy.stats import t

ENTITY_COL = "_argo_id"
YEAR_COL = "_argo_year"
Y_COL = "_argo_y"
X_COLS = [
    "_argo_x",
    "_argo_c1", "_argo_c2", "_argo_c3", "_argo_c4", "_argo_c5",
    "_argo_c6", "_argo_c7", "_argo_c8", "_argo_c9",
]

def canonical_digest(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def estimate_subset(rows):
    losses = []
    cur = list(rows)
    while cur:
        ec = collections.Counter(r[0] for r in cur)
        yc = collections.Counter(r[1] for r in cur)
        kept = [r for r in cur if ec[r[0]] > 1 and yc[r[1]] > 1]
        if len(kept) == len(cur):
            break
        losses.append(len(cur) - len(kept))
        cur = kept
    if not cur:
        return dict(diagnostic="empty", N=0, G=0, extra_dropped=sum(losses), rounds=losses, b=None, se=None, p=None)
    cur.sort(key=lambda r: (r[0], r[1]))
    a = np.array(cur, dtype=float)
    groups = np.unique(a[:, 0])
    years = sorted(set(a[:, 1].astype(int).tolist()))
    raw = np.column_stack([a[:, 2:]] + [a[:, 1] == y for y in years[1:]])
    blocks = [raw[a[:, 0] == g] for g in groups]
    demeaned = [blk - blk.mean(axis=0) for blk in blocks]
    z = np.vstack(demeaned)
    y, x = z[:, 0], z[:, 1:]
    n, k = x.shape
    g = len(groups)
    rank = int(np.linalg.matrix_rank(x))
    base = dict(N=n, G=g, extra_dropped=sum(losses), rounds=losses, rank=rank, k=k,
                sample_sha256=canonical_digest([[int(r[0]), int(r[1])] for r in cur]))
    if g <= 1:
        return dict(base, diagnostic="insufficient_clusters", b=None, se=None, p=None)
    if x.shape[1] > 1:
        q = x[:, 0] - x[:, 1:] @ np.linalg.lstsq(x[:, 1:], x[:, 0], rcond=None)[0]
    else:
        q = x[:, 0]
    ss = float(q @ q)
    if ss <= 1e-12 * max(1.0, float(x[:, 0] @ x[:, 0])):
        return dict(base, diagnostic="absorbed", b=None, se=None, p=None)
    if rank != k or n <= k + 1 or g <= k:
        return dict(base, diagnostic="rank_review", b=None, se=None, p=None)
    b = np.linalg.lstsq(x, y, rcond=None)[0]
    scores = np.stack([m[:, 1:].T @ (m[:, 0] - m[:, 1:] @ b) for m in demeaned])
    bread = np.linalg.inv(x.T @ x)
    correction = g / (g - 1) * (n - 1) / (n - k - 1)
    vcov_diag = np.diag(bread @ scores.T @ scores @ bread) * correction
    if not np.all(np.isfinite(vcov_diag)) or np.min(vcov_diag) <= 0:
        return dict(base, diagnostic="variance_review", b=None, se=None, p=None)
    se = np.sqrt(vcov_diag)
    p = 2 * t.sf(abs(b / se), g - 1)
    return dict(base, diagnostic="ok", b=float(b[0]), se=float(se[0]), p=float(p[0]))

def main():
    inp_path, cfg_path = sys.argv[1], sys.argv[2]
    cfg = json.loads(open(cfg_path, encoding="utf-8").read())
    allowed_set = set((int(k[0]), int(k[1])) for k in cfg["main_canon_keys"])
    rows = []
    with open(inp_path, encoding="utf-8", newline="") as f:
        for rec in csv.DictReader(f):
            ei = int(rec[ENTITY_COL])
            yi = int(rec[YEAR_COL])
            if (ei, yi) not in allowed_set:
                continue
            vals = [float(rec[c]) for c in (Y_COL, *X_COLS)]
            if not all(math.isfinite(v) for v in vals):
                continue
            rows.append((ei, yi, *vals))
    if len(rows) != len(allowed_set):
        print(json.dumps({"error": "main_sample_mismatch", "loaded": len(rows), "expected": len(allowed_set)}))
        return 2
    entities = sorted({r[0] for r in rows})
    results = []
    for ei in entities:
        sub = [r for r in rows if r[0] != ei]
        res = estimate_subset(sub)
        res["entity_canon_id"] = ei
        results.append(res)
    print(json.dumps({"entities": len(entities), "results": results}, allow_nan=False))
    return 0

if __name__ == "__main__":
    sys.exit(main())
'''


def _science_python():
    sci = os.getenv("ARGOISM_SCIENCE")
    if not sci:
        raise RuntimeError("未配置 ARGOISM_SCIENCE 科学计算环境")
    exe = Path(sci) / "python.exe"
    if not exe.is_file():
        raise RuntimeError("ARGOISM_SCIENCE/python.exe 不存在")
    return exe


def run_leave_one_entity_out(
    canon_bytes,
    entity_map,
    verified_main_keys,
    main_primary_b,
    *,
    max_entities=rc.DEFAULT_LOO_MAX_ENTITIES,
    timeout_seconds=rc.DEFAULT_LOO_SECONDS,
    min_disclosure_clusters=rc.MIN_DISCLOSURE_CLUSTERS,
):
    """Execute one bounded Python leave-one-entity-out batch over the verified main TWFE sample.

    Disclosure is enforced strictly on EACH subset's actual post-singleton-pruning G (never G-1!).
    """
    start = time.monotonic()
    to_canon = {(e["type"], e["raw"]): int(e["id"]) for e in entity_map}
    main_canon_keys = []
    ent_meta_by_id = {int(e["id"]): (e["type"], e["raw"]) for e in entity_map}
    for ent, yr in verified_main_keys:
        et = "integer" if isinstance(ent, int) and not isinstance(ent, bool) else "string"
        main_canon_keys.append([to_canon[(et, ent)], int(yr)])
    unique_entities = sorted({k[0] for k in main_canon_keys})
    planned = len(unique_entities)
    if planned > max_entities:
        return dict(
            algorithm=ALGO_VERSION,
            status="blocked_budget",
            main_engine="Stata",
            main_status="verified",
            planned_entities=planned,
            succeeded=0,
            failed=planned,
            restricted_count=0,
            coverage_complete=False,
            disclosure_allowed=False,
            disclosure_reason="超出留一诊断企业数预算上限，未执行",
            min_b=None,
            max_b=None,
            max_abs_delta=None,
            sign_changes=None,
            failures=[],
            internal_runs=[],
            reason=f"企业簇数 {planned} 超过逐企业留一预设上限 {max_entities}（禁止静默抽样）",
            note="逐企业留一仅衡量单一企业影响，超出预算未执行。",
            elapsed_ms=round((time.monotonic() - start) * 1000, 1),
        )
    sci_py = _science_python()
    with tempfile.TemporaryDirectory(prefix="argo-r3-loo-") as td:
        root = Path(td)
        inp_path = root / "input.csv"
        cfg_path = root / "cfg.json"
        script_path = root / "loo_worker.py"
        inp_path.write_bytes(canon_bytes)
        cfg_path.write_text(json.dumps({"main_canon_keys": main_canon_keys}), "utf-8")
        script_path.write_text(_LOO_WORKER, "utf-8")
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH")}
        proc = subprocess.run(
            [str(sci_py), "-I", "-B", "-X", "utf8", str(script_path), str(inp_path), str(cfg_path)],
            cwd=str(root), env=env, capture_output=True, text=True, timeout=timeout_seconds,
        )
    elapsed_ms = round((time.monotonic() - start) * 1000, 1)
    if proc.returncode != 0:
        return dict(
            algorithm=ALGO_VERSION,
            status="failed",
            main_engine="Stata",
            main_status="verified",
            planned_entities=planned,
            succeeded=0,
            failed=planned,
            restricted_count=0,
            coverage_complete=False,
            disclosure_allowed=False,
            disclosure_reason="留一批量作业异常退出，无有效批次汇总",
            min_b=None,
            max_b=None,
            max_abs_delta=None,
            sign_changes=None,
            failures=[],
            internal_runs=[],
            reason=f"留一批量作业失败（exit {proc.returncode}）",
            note="主估计结果不受影响；辅助留一诊断未完成。",
            elapsed_ms=elapsed_ms,
        )
    data = json.loads(proc.stdout)
    raw_items = data["results"]
    main_sign = 1 if main_primary_b > 0 else (-1 if main_primary_b < 0 else 0)
    full_internal_runs = []
    ok_bs = []
    failures = []
    restricted_count = 0
    sign_changes = 0
    for item in raw_items:
        eid = int(item["entity_canon_id"])
        et, raw_ent = ent_meta_by_id[eid]
        key_hash = digest([et, raw_ent])[:16]
        eff_g = int(item.get("G") or 0)
        is_restricted = (eff_g < min_disclosure_clusters)
        if is_restricted:
            restricted_count += 1
        entry = dict(
            entity_key_hash=key_hash,
            diagnostic=item["diagnostic"],
            N=item.get("N"),
            G=eff_g,
            restricted=is_restricted,
            extra_dropped=item.get("extra_dropped"),
            rounds=item.get("rounds"),
            sample_sha256=item.get("sample_sha256"),
            b=item.get("b"),
            se=item.get("se"),
            p=item.get("p"),
            delta_from_main=(float(item["b"]) - float(main_primary_b)) if item["diagnostic"] == "ok" else None,
        )
        full_internal_runs.append(entry)
        if item["diagnostic"] == "ok" and item.get("b") is not None:
            b_val = float(item["b"])
            ok_bs.append(b_val)
            cur_sign = 1 if b_val > 0 else (-1 if b_val < 0 else 0)
            if cur_sign != main_sign:
                sign_changes += 1
        else:
            failures.append(dict(entity_key_hash=key_hash, diagnostic=item["diagnostic"]))
    succeeded = len(ok_bs)
    failed = planned - succeeded
    coverage_complete = (failed == 0 and succeeded == planned and len(full_internal_runs) == planned)
    # STRICT PER-SUBSET RULE: ANY subset with actual post-pruning G < min_disclosure_clusters blocks batch disclosure!
    disclosure_allowed = bool(len(full_internal_runs) == planned and restricted_count == 0)
    status = "complete" if coverage_complete else ("partial" if succeeded > 0 else "failed")
    disclosure_reason = (
        None
        if disclosure_allowed
        else f"存在 {restricted_count}/{planned} 个留一子样本经单例迭代后有效簇数低于披露门槛 {min_disclosure_clusters}，默认隐藏该批次范围、变化量、符号计数与派生图（不可反推）。"
    )
    note = (
        f"已完成全部 {succeeded}/{planned} 家企业逐一留一检查（主估计保持 Stata 不变）。"
        "仅衡量单一企业对核心估计的影响，不证明因果性、外生性或普遍稳健性。"
        if coverage_complete
        else f"覆盖不完整（成功 {succeeded}/{planned}，失败 {failed}）。不可视为全部稳定；主估计保持 Stata 不变。"
    )
    if not disclosure_allowed:
        note += f" {disclosure_reason}"
    # Receipt is computed over the TRUE full result digest before redaction
    receipt_payload = dict(
        algorithm=ALGO_VERSION,
        status=status,
        planned_entities=planned,
        succeeded=succeeded,
        failed=failed,
        restricted_count=restricted_count,
        coverage_complete=coverage_complete,
        disclosure_allowed=disclosure_allowed,
        runs_digest=digest(full_internal_runs),
    )
    result = dict(
        algorithm=ALGO_VERSION,
        status=status,
        main_engine="Stata",
        main_status="verified",
        diagnostic_engine="Python (isolated bounded batch)",
        main_primary_b=float(main_primary_b) if disclosure_allowed else None,
        planned_entities=planned,
        succeeded=succeeded,
        failed=failed,
        restricted_count=restricted_count,
        coverage_complete=coverage_complete,
        disclosure_allowed=disclosure_allowed,
        disclosure_reason=disclosure_reason,
        # Batch numeric summaries strictly suppressed whenever ANY subset is restricted!
        min_b=(min(ok_bs) if (disclosure_allowed and ok_bs) else None),
        max_b=(max(ok_bs) if (disclosure_allowed and ok_bs) else None),
        max_abs_delta=(max((abs(b - float(main_primary_b)) for b in ok_bs), default=None) if disclosure_allowed else None),
        sign_changes=(sign_changes if disclosure_allowed else None),
        failures=failures,
        internal_runs=(full_internal_runs if disclosure_allowed else []),
        note=note,
        elapsed_ms=elapsed_ms,
        receipt_sha256=digest(receipt_payload),
    )
    return result
