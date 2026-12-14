"""A0 city-panel example. Use the existing Hub, a separate human task and explicit Owner approval."""
import argparse
from datetime import UTC, datetime, timedelta
from getpass import getpass
import json
from pathlib import Path
import re
import sys
from uuid import UUID, uuid4

import requests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8776)
    commands = parser.add_subparsers(dest="action", required=True)
    assign = commands.add_parser("assign")
    for name in ("member", "snapshot", "session", "destination"):
        assign.add_argument(name)
    commands.add_parser("submit").add_argument("session")
    commands.add_parser("read").add_argument("run", type=UUID)
    args = parser.parse_args()
    token = getpass("本次操作的本机凭证 > ") if sys.stdin.isatty() else sys.stdin.readline().strip()
    http = requests.Session()
    http.trust_env = False
    http.headers["Authorization"] = "Bearer " + token

    def api(path, body=None):
        response = http.request("POST" if body else "GET", f"http://127.0.0.1:{args.port}/api/v1" + path,
                                headers={"Idempotency-Key": (body or {}).get("idempotency_key", str(uuid4()))},
                                json=body, timeout=60, allow_redirects=False)
        if response.status_code != 200:
            raise SystemExit(f"{response.status_code} {response.json().get('error_code')}")
        return response.json()

    if args.action == "assign":
        if not re.fullmatch("node:[0-9a-f]{64}", args.destination):
            parser.error("Use the paired node destination")
        selector = dict(purpose="FR18", destination=args.destination, columns=["city_id", "year", "gdp"])
        return api("/team", dict(action="assign", member=args.member, title="FR18", session=args.session,
                   expires_at=(datetime.now(UTC) + timedelta(hours=2)).isoformat(),
                   shares=[dict(snapshot_id=args.snapshot, capability="compute", selector=selector)]))
    if args.action == "read":
        return api(f"/runs/{args.run}/results")

    grant, = [g for g in api("/team/mine")["grants"]
              if g["capability"] == "compute" and g["destination"].startswith("node:")]
    script = (Path(__file__).resolve().parents[1] / "tests/p0a/fixtures/analyze.py").read_text("utf8")
    cp = api("/team/checkpoints", dict(files={"analysis.py": script}))
    view = dict(grant_id=grant["id"], snapshot_id=grant["snapshot_id"], selector=json.loads(grant["selector_json"]))
    prepared = api("/inputs/prepare", dict(**view, session_id=args.session, mode="formal"))
    return api("/runs", dict(schema_version=1, session_id=args.session, checkpoint_id=cp["checkpoint_id"],
                             code_bundle_hash=cp["code_bundle_hash"], environment_lock=cp["environment_lock"],
                             mode="formal", entrypoint_script="analysis.py", requested_purpose=grant["purpose"],
                             inputs=[dict(**view, name="table", view_hash=prepared["view_hash"],
                                          dictionary_hash=prepared["dictionary_hash"])],
                             seed=None, output_paths=["result.json"], idempotency_key=str(uuid4())))


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
