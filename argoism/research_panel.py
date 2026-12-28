"""SPEC-01 synthetic child. No production data reader is enabled by this grant."""
import csv
import io
import math
from pathlib import Path
import random

from argoism.core import digest, sha

X = "ln数字化转型"
C = "size lage cflow qycs dual employ bods idr MARKET".split()
FIELDS = ["code", "year", "TFP_LP", X, *C]
PARENT = "d4f8a95f1f8d9f874c9cd918e523318b17a8a2de71703091b607c425d6446df2"
DESIGN = dict(parent="SPEC-01 / CAND-01 / D02", ledger=PARENT, child="SPEC-01/TFP_LP-PILOT",
              hq="未执行", outcome="TFP_LP", exposure=X, controls=C, fe=["code","year"], cluster="code",
              estimator="xtreg fe", sample="required complete cases; simultaneous singleton rounds to stability",
              base="first retained year", df="G-1", vcov="CR1 G/(G-1) * (N-1)/(N-K), K=within slopes + 1",
              alternative="two-sided", expected="+", level=.95, atol=1e-8, rtol=1e-6,
              interpretation="条件关联；企业能力及行业趋势可能同时影响转型和生产率，未识别因果",
              units={k: ("整数" if k in ("code","year") else "虚构指数单位") for k in FIELDS})


def synthetic(seed=12017):
    rng = random.Random(seed)
    f = io.StringIO()
    w = csv.writer(f, lineterminator="\n")
    w.writerow(FIELDS)
    pairs = [(i, t) for i in range(1, 37) for t in range(2013, 2021) if (i+t)%11]
    pairs += [(37,2020),(37,2021),(38,2021),(38,2022),(39,2022),(39,2023)]
    for i,t in pairs:
        x = [round(rng.gauss(0, 1), 8) for _ in range(10)]
        y = round(i*.3+(t-2013)*.1-.11*x[0]+.35*x[3]+rng.gauss(0,1.5), 8)
        row = [i,t,y,*x]
        if i <= 11 and t == 2015+i%4:
            row[i+1] = ""
        w.writerow(row)
    return f.getvalue()


def validate(raw):
    rows = list(csv.reader(io.StringIO(raw)))
    if rows.pop(0) != FIELDS:
        raise ValueError("字段或映射不一致")
    seen = set()
    for row in rows:
        if len(row)!=len(FIELDS) or not all(math.isfinite(float(x)) for x in row if x):
            raise ValueError("数值异常")
        key = tuple(int(x) for x in row[:2])
        if key in seen:
            raise ValueError("重复键")
        seen.add(key)
    return dict(rows=len(rows), sha256=sha(raw.encode()), schema=DESIGN["units"])


def program(name):
    return Path(__file__).with_name("twfe."+name).read_text("utf8")


def keys(pairs):
    rows = sorted((int(i),int(t)) for i,t in pairs)
    if len(rows)!=len(set(rows)):
        raise ValueError("样本键重复")
    return dict(keys=rows, sample_sha256=digest(rows), N=len(rows))


def stata_report(report, sample):
    lines = [line.split() for line in report.splitlines()]
    n, g, rank, df, m = map(int, lines[[a[0] for a in lines].index("model")][1:6])
    model = next(a for a in lines if a[0]=="model")
    years = list(map(int,next(a for a in lines if a[0]=="years")[1:]))
    estimates = {a[0]:list(map(float,a[1:])) for a in lines if a[0] in [X,*C]}
    data = keys(list(csv.reader(io.StringIO(sample)))[1:])
    if n!=data["N"] or g!=len({x for x,_ in data["keys"]}) or model[6:]!=["fe","code"]:
        raise ValueError("估计返回值与样本不符")
    return dict(**data,G=g,df=df,rank=rank,stata_df_m=m,years=years,base=years[0],fe=["code","year"],
                cluster=model[7],complete=int(lines[0][1]),rounds=[int(a[1]) for a in lines if a[0]=="round"],
                omitted=[k for k,v in estimates.items() if not v[1]],estimates=estimates)


def compare(left,right):
    differences = {}
    for key in ("N","sample_sha256","G","df","rank","years","base","fe","cluster","complete","rounds","omitted"):
        if left[key] != right[key]:
            differences[key] = [left[key], right[key]]
    if left["omitted"] or left["rank"]!=len(C)+len(left["years"]):
        differences["identification"]="复核遗漏或秩不足"
    errors = {}
    for col in [X,*C]:
        for i,name in enumerate(["b","se","p","lower","upper"]):
            a,b = left["estimates"][col][i],right["estimates"][col][i]
            errors[col+"."+name]=abs(a-b)
            if not (math.isfinite(a) and math.isfinite(b) and abs(a-b)<=1e-8+1e-6*max(abs(a),abs(b))):
                differences[col+"."+name]=[a,b]
    return dict(match=not differences,differences=differences,absolute=errors)
