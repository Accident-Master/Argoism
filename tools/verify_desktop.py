"""Chrome acceptance on a first-use ephemeral SQLite instance, from the repository root."""
from pathlib import Path
import argparse
import json
import os
import subprocess
import sys
import tempfile

sys.path[:0] = [str(Path.cwd()), str(Path("tests/p0a").resolve())]
from conftest import start
from support import dataset, stage_file, import_request, call, ok

parser = argparse.ArgumentParser()
parser.add_argument("out", type=Path)
parser.add_argument("cases", nargs="*", default=["flow", "fault", "perf"])
args = parser.parse_args()
out = args.out.resolve()
out.mkdir(parents=True, exist_ok=False)
sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
meta = {"commit": sha, "cases": args.cases, "python": sys.version.split()[0],
        "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"]))}
with tempfile.TemporaryDirectory(prefix="argoism-v3-") as tmp:
    with start(Path(tmp)/"test", out/"hub.log") as c:
        c.init()
        if "wide" in args.cases:
            # Composite key order deliberately differs from the displayed columns.
            body = "年份,省份,城市,省份代码,城市代码,所属地域,胡焕庸线,gdp,population,宽带覆盖率\n" + "".join(
                f"{2000+n%25},宁夏,示例城市,640000,{640200+n//25},西部,西北侧,{n},21,0.76\n"
                for n in range(7450))
            uploaded = ok(stage_file(c, body.encode()))
            spec = import_request(uploaded["file_token"], name="城市面板 · 宽表验证")
            spec["key_spec"]["key_fields"] = ["城市代码", "年份"]
            call(c, "/datasets/import", spec)
        if "perf" in args.cases:
            body = "city_id,year,gdp,population\n" + "".join(
                f"C{n:05},2021,{n if n else ''},{n+4}\n" for n in range(10000))
            dataset(c, body.encode(), "万行性能夹具")
        if "fault" in args.cases:
            dataset(c, name="并发验证")
        if "flow" in args.cases:
            dataset(c, name="城市年度面板")
        cmd = ["node", "frontend/desktop-e2e.mjs", str(out), *args.cases]
        env = {**os.environ, "V3_URL": c.base, "V3_TOKEN": c.token}
        with (out/"chrome.log").open("wb") as log:
            status = subprocess.run(cmd, env=env, stdout=log, stderr=log, timeout=285).returncode
        meta["exit_code"] = status
        (out/"execution.json").write_text(json.dumps(meta, indent=2), "utf8")
        print("Chrome", args.cases, "exit", status, sha)
        sys.exit(status)
