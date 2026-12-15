"""Small explicit menus. All polyhedral calculations use rationals, never rounded display values."""
from fractions import Fraction as Q
from itertools import combinations
from math import comb


def dot(x, y):
    return sum(a*b for a, b in zip(x, y, strict=True))


def solve(rows):
    a = [list(r) for r in rows]
    for i in range(len(a)):
        k = next((j for j in range(i, len(a)) if a[j][i]), None)
        if k is None:
            return
        a[i], a[k] = a[k], a[i]
        a[i] = [v / a[i][i] for v in a[i]]
        for j in range(len(a)):
            if i != j and a[j][i]:
                a[j] = [x - a[j][i]*y for x, y in zip(a[j], a[i])]
    return tuple(r[-1] for r in a)


def vertices(n, constraints):
    # sum w=1, c.w >= b. Every nonempty bounded polytope has a vertex.
    rows = sorted(set(tuple(c)+(b,) for c, b in constraints) |
                  {tuple(Q(i == j) for i in range(n))+(Q(0),) for j in range(n)})
    if comb(len(rows), n-1) > 60000:
        raise ValueError("约束组合超过精确枚举预算，未判断可行性")
    result = set()
    for active in combinations(rows, n-1):
        x = solve([(Q(1),)*(n+1), *active])
        if x and all(dot(r[:-1], x) >= r[-1] for r in rows):
            result.add(x)
    return sorted(result)


def interval(points, direction):
    lo, hi = min((dot(direction, w), w) for w in points), max((dot(direction, w), w) for w in points)
    return dict(low=str(lo[0]), high=str(hi[0]), left=list(map(str, lo[1])), right=list(map(str, hi[1])))


def diff(a, b):
    return tuple(x-y for x, y in zip(a, b, strict=True))


def identify(n, records, menus, tolerance="0"):
    eps = Q(tolerance)
    if eps < 0:
        raise ValueError("误差界不得为负")
    def feasible(subset):
        return vertices(n, [(tuple(map(Q, r["delta"])), -eps) for r in subset])
    points = feasible(records)
    out = dict(constraints=records, tolerance=str(eps), arithmetic="精确有理数", bounds=[], predictions={})
    if not points:
        conflict = records.copy()
        for r in records:
            trial = conflict.copy()
            trial.remove(r)
            if not feasible(trial):
                conflict = trial
        return dict(out, status="空集", conflict=conflict)
    prior = all(min(map(Q, r["delta"])) >= -eps for r in records)
    out.update(status="无额外识别信息" if prior else "部分识别" if len(points)>1 else "点识别",
               bounds=[interval(points, [int(i==j) for i in range(n)]) for j in range(n)],
               vertices=[list(map(str, w)) for w in points])
    out["prior_only"]=prior
    for event, menu in menus.items():
        m = {a: tuple(map(Q, x)) for a,x in menu.items()}
        ranges = [dict(a=a, b=b, **interval(points, diff(m[a],m[b]))) for a,b in combinations(m,2)]
        winners = []
        for a in m:
            # Joint feasibility matters when there are three or more alternatives.
            tests = [(diff(m[a],m[b]), Q(0)) for b in m if b != a]
            if vertices(n, [(tuple(map(Q,r["delta"])), -eps) for r in records]+tests):
                winners.append(a)
        out["predictions"][event] = dict(possible=winners, differences=ranges,
                                          robust=winners[0] if len(winners)==1 else None)
    return out


def finite(edges):
    if not edges:
        return dict(status="无有效比较，检验无辨别力",utility=None,constant=False)
    # Longest-path relaxation: weak edges cost zero, evidenced strict edges cost one.
    u = {x:0 for e in edges for x in (e["chosen"],e["other"])}
    prev = {}
    for _ in range(len(u)):
        changed = None
        for e in edges:
            a,b = e["chosen"],e["other"]
            if u[a] < u[b]+int(e["strict"]):
                changed = a
                u[a] = u[b]+int(e["strict"])
                prev[a] = e
        if changed is None:
            break
    else:
        if u:
            for _ in u:
                changed = prev[changed]["other"]
            cycle, node = [], changed
            while not cycle or node!=changed:
                cycle.append(prev[node])
                node = prev[node]["other"]
            return dict(status="严格矛盾环", cycle=cycle)
    return dict(status="相容", utility=u, constant=not any(e["strict"] for e in edges))


def holm(family):
    # Preserve the preregistered family size even when some tests failed.
    valid = sorted((Q(str(p)),name) for name,p in family.items() if p is not None)
    answer = {k:None for k in family}
    top = Q(0)
    for i,(p,k) in enumerate(valid):
        if not 0 <= p <= 1:
            raise ValueError("p 值超界")
        top = max(top, min(Q(1), (len(family)-i)*p))
        answer[k] = str(top)
    return answer
