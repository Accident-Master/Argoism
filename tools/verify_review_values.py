"""V3-R1. Extend Astra's numbers/check.py on one fresh A0 instance and one Chrome page."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path[:0] = [str(Path.cwd()), str(Path("tests/p0a").resolve())]
from conftest import start
from support import dataset

parser = argparse.ArgumentParser()
parser.add_argument("out", type=Path)
parser.add_argument("--long-and-publish", action="store_true", help="Only retry the extreme and integer publication cases")
args = parser.parse_args()
out = args.out.resolve()
out.mkdir(parents=True, exist_ok=False)
values = ["220", "1234", "12345", "-12.5", "1234567.89"]
long_value = "-123456789012345678901234567890.12345678901234567890"
meta = {"matrix": not args.long_and_publish,
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"]))}
with tempfile.TemporaryDirectory(prefix="v3-review-") as tmp:
    with start(Path(tmp)/"test", out/"hub.log") as c:
        c.init()
        original = Path("tests/p0a/fixtures/cities.csv").read_bytes()
        dataset(c, original.replace(b"100,10", b"100.5,10"), name="复审面板")
        numeric = "city_id,year,gdp,population\n" + "".join(
            f"C{i:02},2021,{v},21\n" for i, v in enumerate([*values, long_value], 1))
        dataset(c, numeric.encode(), name="原值核对")
        base = dataset(c, original, name="整数发布")
        env = {**os.environ, "V3_MATRIX": str(int(meta["matrix"])), "V3_TOKEN": c.token, "V3_URL": c.base, "OUT_DIR": str(out),
               "V3_BASE": base["snapshot_id"], "V3_VALUES": json.dumps(values), "V3_LONG": long_value}
        with (out/"chrome.log").open("wb") as log:
            meta["exit_code"] = subprocess.run(["node", "frontend/review-values-e2e.mjs"],
                                               env=env, stdout=log, stderr=log, timeout=120).returncode
        (out/"execution.json").write_text(json.dumps(meta, indent=2), encoding="utf8")
        print(meta)
        sys.exit(meta["exit_code"])
