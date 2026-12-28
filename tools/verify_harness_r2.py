"""Run the two V2-R2 offline checks in fresh synthetic A0 instances, never a provider."""
import base64
import csv
from fractions import Fraction
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from zipfile import ZipFile

import verify_harness as test
from verify_harness import call, digest, get, save, start, wait
from verify_harness_r1 import goals

FIELDS = ["减排", "就业", "可达性"]
ALIAS = "outside.methods"


def inventory(c):
    return {"runs": sorted(r["id"] for r in get(c)["runs"]),
            "reports": sorted(a["id"] for a in get(c, "assets") if a["type"] == "成果")}


def reject(c, name, request, *why, expected="not-approved"):
    """Reject at preview and again on a direct approve; neither may create anything."""
    before = inventory(c)
    responses = []
    for path, payload in [("/harness/preview", request),
                          ("/harness", dict(action="approve", request=request, expected=expected))]:
        response = c.request("POST", path, json=payload)
        record = dict(status=response.status_code, body=response.json(), after=inventory(c))
        responses.append(record)
        save(name, dict(request=request, before=before, responses=responses))
        assert record["status"] == 409 and record["after"] == before, (name, record)
        assert all(word in record["body"]["message"] for word in why), (name, record)


def preview(c, request, fields, *, mixed=False):
    answer = call(c, "/harness/preview", request)
    p = answer["plan"]
    assert p["request"] == request and p["mode"] == "managed" and not p["provider"]
    assert p["intent"]["method"] == ("preference" if mixed else "scores")
    assert p["intent"]["metric_fields"] == p["input"]["metrics"]["fields"] == fields
    assert p["intent"]["plugin"] == ALIAS
    if mixed:
        assert {"weights:0", "finite", "python", "metrics"} <= set(p["dag"])
    else:
        assert set(p["dag"]) == {"dispatch", "metrics", "report"}
        assert p["spec"]["items"] == []
    return answer


def verify(view, fields, expected_values, source):
    """Rebuild the plugin columns independently from source CSV, not the planner."""
    p, output = view["plan"], view["results"]
    metric, frozen = output["metrics"], p["input"]["metrics"]
    rows = list(csv.DictReader(StringIO(source)))
    assert p["spec"]["config"]["csv"] == source and p["spec"]["config"]["synthetic"] is True
    columns = [[r[f] for r in rows if r[f] != ""] for f in fields]
    counts = list(map(len, columns))
    values = [str(median(list(map(Fraction, col)))) for col in columns]
    assert p["intent"]["metric_fields"] == frozen["fields"] == metric["fields"] == fields
    assert frozen["rows"] == metric["rows"] == len(rows) == 8
    assert frozen["scope"] == metric["scope"] and "反事实" in frozen["scope"]
    assert frozen["missing"] == metric["missing"] and "逐列" in metric["missing"]
    assert frozen["plugin"] == metric["manifest"]["id"] == output["dispatch"]["selected"] == ALIAS
    assert output["dispatch"]["input"] == p["input"] and output["dispatch"]["lock"] == view["lock"]
    assert metric["exit_code"] == 0 and metric["pid"] > 0
    receipt = metric["receipt"]
    assert frozen["input"] == metric["input"] == receipt["input"] == digest(columns)
    assert frozen["counts"] == metric["counts"] == receipt["counts"] == counts
    assert frozen["omitted"] == metric["omitted"] == [len(rows) - n for n in counts]
    assert values == metric["values"] == expected_values and receipt["output"] == digest(values)
    assert sum(e["verb"] == "approved" for e in view["events"]) == 1
    assert any(e["node"] == "metrics" and e["verb"] == "spawn"
               and e["note"] == str(metric["pid"]) for e in view["events"])
    text = output["report"]["text"]
    assert text.startswith(p["goal"] + "\n") and digest(columns) in text
    assert "反事实" in text and "逐列" in text
    for f, value, count in zip(fields, values, counts, strict=True):
        assert f"{f} {value}（有效 {count}，略去 {len(rows)-count}）" in text, text
    if p["intent"]["method"] == "scores":
        assert p["spec"]["data"]["rows"] == [{f: row[f] for f in fields} for row in rows]
    else:
        main = p["input"]["preference"]
        assert p["intent"]["fields"] == main["fields"] == FIELDS
        assert main["rows"] == 8 and main["fit_rows"] == 6 and main["comparisons"] == 3
        weights = output["weights:0"]
        assert len(weights["bounds"]) == 3 and len(weights["constraints"]) == 3
        assert [(b["low"], b["high"]) for b in weights["bounds"]] == [("1/7", "4/7")] * 3
        assert all(f"{f} [1/7, 4/7]" in text for f in FIELDS)
    return dict(fields=fields, columns=columns, counts=counts, values=values,
                input=digest(columns), receipt=receipt, report=text)


def run(c, name, answer, fields, expected, source):
    p, lock = answer["plan"], answer["expected"]
    payload = dict(action="approve", request=p["request"], expected=lock)
    run_id = call(c, "/harness", payload, key=lock)["id"]
    view = wait(c, run_id)
    save(name, view)
    assert view["lock"] == lock and view["plan"] == p and not view["changed"]
    audit = verify(view, fields, expected, source)
    save(name + "-check", dict(run=run_id, lock=lock, request=p["request"], frozen=p["input"], **audit))
    asset = get(c, "assets/" + view["state"]["asset"])["body"]
    assert asset["run"] == run_id and base64.b64decode(asset["content"]).decode() == audit["report"]
    assert sum(a.get("run") == run_id for a in get(c, "assets")) == 1
    test.evidence(c, run_id)
    with ZipFile(test.out / (run_id + ".zip")) as archive:
        assert archive.read("source.csv").decode() == source
        assert archive.read("report.md").decode() == audit["report"]
    return view


def revised(root):
    """Preserve R1 controls: revised snapshot, third-party alias, weights, no median and interview."""
    from argoism.harness_plan import policy

    goals(root)
    source = policy()["csv"].replace(",4,1,1\n", ",1,1,1\n")
    data = json.loads((test.out / "route-1.json").read_text("utf8"))
    assert data["plan"]["input"]["project"] and source != policy()["csv"]
    save("revision-check", verify(data, FIELDS, ["3/2"] * 3, source))


def scope(root):
    from argoism.harness_plan import policy

    def req(goal, **extra):
        return dict(goal=goal, mode="managed", **extra)

    with start(root, test.out / "scope.log") as c:
        c.init()
        assert not get(c)["configured"] and inventory(c) == {"runs": [], "reports": []}
        reject(c, "no-plugin", req("仅统计中位数"), "中位数")
        path = test.fixture(c, root.parent)
        test.update(c, "disable")
        test.install(c, path, id=ALIAS, name="课题组列中位数")
        test.install(c, path.parent / "skew.argo.json")
        source = policy()["csv"]
        rows = list(csv.DictReader(StringIO(source)))
        fitted = [int(r["减排"]) for r in rows if r["用途"] == "拟合"]
        assert fitted == [4, 2, 1, 1, 1, 2] and median(fitted) == 1.5
        save("independent-filter", dict(fitted=fitted, median=median(fitted), requested_but_not_applied=True))
        emission = preview(c, req("仅统计减排中位数"), ["减排"])
        employment = preview(c, req("仅统计就业中位数"), ["就业"])
        assert emission["expected"] != employment["expected"]
        for name, goal, keyword in [
            ("no-counterfactual", "仅统计减排中位数，不包含反事实行", "反事实"),
            ("no-counterfactual-jobs", "只统计就业中位数，不包含反事实行", "反事实"),
            ("missing", "仅统计财政收入中位数", "财政收入"),
            ("partial", "只统计就业和财政收入的中位数", "财政收入"),
            ("metadata", "仅统计主体中位数", "主体"),
            ("interview", "仅汇总访谈主题", "访谈"),
        ]:
            reject(c, name, req(goal), keyword, expected=employment["expected"])
        reject(c, "undeclared-fields", req("仅统计就业中位数", metric_fields=["主体"]), "未获支持")
        reject(c, "method-mismatch", req("仅统计就业平均数", plugin=ALIAS), "平均数", expected=employment["expected"])
        # A previously valid preview must not authorize a changed subset.
        before = inventory(c)
        changed = dict(action="approve", request=employment["plan"]["request"], expected=emission["expected"])
        response = c.request("POST", "/harness", json=changed)
        after = inventory(c)
        save("stale", dict(before=before, request=changed, status=response.status_code, body=response.json(), after=after))
        assert response.status_code == 409 and "重新预演" in response.json()["message"] and before == after
        negatives = [preview(c, req(t), ["就业"]) for t in (
            "不要估计权重，只统计就业中位数", "只统计就业中位数，不要做权重估计", "只统计就业中位数，不做权重估计")]
        save("negated-weights", negatives)
        all_columns = preview(c, req("只统计中位数，不做偏好识别"), FIELDS)
        excluded = preview(c, req("只统计中位数，不要统计就业"), ["减排", "可达性"])
        mixed = preview(c, req("估计三目标权重，并且仅统计就业中位数"), ["就业"], mixed=True)
        save("r2-previews", [emission, employment, all_columns, excluded, mixed])
        run(c, "emission", emission, ["减排"], ["2"], source)
        jobs = run(c, "employment", employment, ["就业"], ["3/2"], source)
        run(c, "all-columns", all_columns, FIELDS, ["2", "3/2", "3/2"], source)
        run(c, "exclude-employment", excluded, ["减排", "可达性"], ["2", "3/2"], source)
        combo = run(c, "combined", mixed, ["就业"], ["3/2"], source)
        assert combo["results"]["metrics"]["input"] == jobs["results"]["metrics"]["input"]
        # Removing one score must affect only that column's denominator, not the raw row scope.
        cfg = policy()
        cfg["csv"] = source.replace(",4,1,1\n", ",4,,1\n")
        study = call(c, "/studies/preview", cfg)
        project = call(c, "/studies/new", dict(action="freeze", config=cfg, expected=study["expected"]))
        subset = preview(c, req("仅统计就业中位数", project=project["id"]), ["就业"])
        assert subset["plan"]["input"]["metrics"]["counts"] == [7]
        run(c, "one-blank", subset, ["就业"], ["2"], cfg["csv"])
        test.update(c, "disable", ALIAS)
        reject(c, "disabled", req("仅统计就业中位数"), "中位数", expected=employment["expected"])
        assert get(c, jobs["id"])["results"] == jobs["results"]
        save("final-inventory", inventory(c))


if __name__ == "__main__":
    cases = sys.argv[2:] or ["revised", "scope"]
    if len(sys.argv) < 2 or set(cases) - {"revised", "scope"} or len(cases) != len(set(cases)) or not __debug__:
        raise SystemExit("Usage: python tools/verify_harness_r2.py NEW_OUTPUT_DIRECTORY [revised] [scope]")
    for name in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY"):
        os.environ.pop(name, None)
    sys.argv[2:] = cases
    test.revised, test.scope = revised, scope
    test.main()
    files = [Path(__file__), Path(test.__file__), Path(goals.__code__.co_filename)]
    save("offline-suite", {"cases": cases, "git": subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True).strip(),
        "files": {x.name: sha256(x.read_bytes()).hexdigest() for x in files}})
