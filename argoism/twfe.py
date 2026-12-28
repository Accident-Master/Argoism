"""Standalone scientific worker. Builds the within transformation from the raw CSV."""
import collections
import csv
import json
import sys

import numpy as np
from scipy.stats import t


def estimate(path):
    with open(path, encoding="utf8", newline="") as f:
        r = csv.reader(f)
        names = next(r)[3:]
        rows = [row for row in r if all(row)]
    complete = len(rows)
    losses = []
    while rows:
        counts = [collections.Counter(r[i] for r in rows) for i in range(2)]
        kept = [r for r in rows if all(counts[j][r[j]]>1 for j in range(2))]
        if len(kept)==len(rows):
            break
        losses.append(len(rows)-len(kept))
        rows = kept
    if not rows:
        return dict(diagnostic="empty")
    rows.sort(key=lambda row:(int(row[0]),int(row[1])))
    a = np.array(rows,dtype=float)
    groups = np.unique(a[:,0])
    years = sorted(set(a[:,1].astype(int).tolist()))
    raw = np.column_stack([a[:,2:]]+[a[:,1]==y for y in years[1:]])
    blocks = [raw[a[:,0]==g] for g in groups]
    demeaned = [b-b.mean(axis=0) for b in blocks]
    z = np.vstack(demeaned)
    y,x = z[:,0], z[:,1:]
    n,k = x.shape
    g = len(groups)
    rank = int(np.linalg.matrix_rank(x))
    q = x[:,0]-x[:,1:] @ np.linalg.lstsq(x[:,1:], x[:,0],rcond=None)[0]
    ss = float(q@q)
    common = dict(N=n,G=g,rank=rank,df=g-1,years=years,base=years[0],
                  keys=a[:,:2].astype(int).tolist(),complete=complete,rounds=losses,
                  fe=["code","year"],cluster="code", residual_ss=ss,within_ss=(x*x).sum(axis=0).tolist())
    if ss <= 1e-12*max(1,float(x[:,0]@x[:,0])):
        return dict(common,diagnostic="absorbed")
    if rank!=k or n<=k+1 or g<=k:
        return dict(common,diagnostic="rank_review")
    b = np.linalg.lstsq(x,y,rcond=None)[0]
    scores = np.stack([m[:,1:].T@(m[:,0]-m[:,1:]@b) for m in demeaned])
    bread = np.linalg.inv(x.T@x)
    correction = g/(g-1)*(n-1)/(n-k-1)
    se = np.sqrt(np.diag(bread@scores.T@scores@bread)*correction)
    if not np.all(np.isfinite(se)) or min(se)<=0:
        return dict(common,diagnostic="variance_review")
    p = 2*t.sf(abs(b/se),g-1)
    half = t.ppf(.975,g-1)*se
    estimates = np.column_stack([b,se,p,b-half,b+half])
    return dict(common,correction=correction,diagnostic="ok",omitted=[],
                estimates=dict(zip(names, estimates.tolist())))


if __name__ == "__main__":
    print(json.dumps(estimate("../input.csv"), allow_nan=False))
