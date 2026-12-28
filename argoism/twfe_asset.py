"""Standalone Python TWFE worker for authorized asset projections (canonical ASCII headers)."""
import collections
import csv
import json
import math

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
REQUIRED_COLS = [ENTITY_COL, YEAR_COL, Y_COL, *X_COLS]


def _parse_finite(val):
    if val is None:
        return None
    s = str(val).strip()
    if s == "":
        return None
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("non_finite_value")
    return v


def estimate(path):
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        headers = list(reader.fieldnames or [])
        if any(c not in headers for c in REQUIRED_COLS):
            return dict(diagnostic="missing_columns")
        rows = []
        seen = set()
        for rec in reader:
            eid = int(str(rec[ENTITY_COL]).strip())
            yr = int(str(rec[YEAR_COL]).strip())
            key = (eid, yr)
            if key in seen:
                raise ValueError("duplicate_key")
            seen.add(key)
            vals = [_parse_finite(rec[c]) for c in (Y_COL, *X_COLS)]
            if any(v is None for v in vals):
                continue
            rows.append((eid, yr, *vals))
    complete = len(rows)
    losses = []
    while rows:
        counts = [collections.Counter(r[i] for r in rows) for i in range(2)]
        kept = [r for r in rows if counts[0][r[0]] > 1 and counts[1][r[1]] > 1]
        if len(kept) == len(rows):
            break
        losses.append(len(rows) - len(kept))
        rows = kept
    if not rows:
        return dict(
            diagnostic="empty", N=0, G=0, df=0, rank=0, years=[], base=None,
            keys=[], complete=complete, rounds=losses, fe=["code", "year"],
            cluster="code", omitted=[],
        )
    rows.sort(key=lambda r: (r[0], r[1]))
    a = np.array(rows, dtype=float)
    groups = np.unique(a[:, 0])
    years = sorted(set(a[:, 1].astype(int).tolist()))
    raw = np.column_stack([a[:, 2:]] + [a[:, 1] == y for y in years[1:]])
    blocks = [raw[a[:, 0] == g] for g in groups]
    demeaned = [b - b.mean(axis=0) for b in blocks]
    z = np.vstack(demeaned)
    y, x = z[:, 0], z[:, 1:]
    n, k = x.shape
    g = len(groups)
    rank = int(np.linalg.matrix_rank(x))
    common = dict(
        N=n, G=g, rank=rank, df=g - 1, years=years, base=years[0],
        keys=[[int(r[0]), int(r[1])] for r in rows], complete=complete, rounds=losses,
        fe=["code", "year"], cluster="code", within_ss=(x * x).sum(axis=0).tolist(),
    )
    if g <= 1:
        return dict(common, diagnostic="insufficient_clusters", omitted=[])
    if x.shape[1] > 1:
        q = x[:, 0] - x[:, 1:] @ np.linalg.lstsq(x[:, 1:], x[:, 0], rcond=None)[0]
    else:
        q = x[:, 0]
    ss = float(q @ q)
    common["residual_ss"] = ss
    if ss <= 1e-12 * max(1.0, float(x[:, 0] @ x[:, 0])):
        return dict(common, diagnostic="absorbed", omitted=[X_COLS[0]])
    if rank != k or n <= k + 1 or g <= k:
        return dict(common, diagnostic="rank_review", omitted=[])
    b = np.linalg.lstsq(x, y, rcond=None)[0]
    scores = np.stack([m[:, 1:].T @ (m[:, 0] - m[:, 1:] @ b) for m in demeaned])
    bread = np.linalg.inv(x.T @ x)
    correction = g / (g - 1) * (n - 1) / (n - k - 1)
    vcov_diag = np.diag(bread @ scores.T @ scores @ bread) * correction
    if not np.all(np.isfinite(vcov_diag)) or np.min(vcov_diag) <= 0:
        return dict(common, diagnostic="variance_review", omitted=[])
    se = np.sqrt(vcov_diag)
    p = 2 * t.sf(abs(b / se), g - 1)
    half = t.ppf(0.975, g - 1) * se
    estimates = np.column_stack([b, se, p, b - half, b + half])
    return dict(
        common,
        correction=correction,
        diagnostic="ok",
        omitted=[],
        estimates=dict(zip(X_COLS, estimates.tolist())),
    )


if __name__ == "__main__":
    print(json.dumps(estimate("../input.csv"), allow_nan=False))
