import json
import os
from pathlib import Path
import sys

from real_codex import invoke

request = json.loads(sys.argv[2])
payload = request["run"]
view = {**request["download"], "idempotency_key": "ui-codex-view"}
output = Path(sys.argv[1])
prompt = ("For this synthetic local acceptance test do these two things only. "
          "First call argoism dataset_prepare_input once with " + json.dumps(view) +
          ". Then call argoism run_submit once with " + json.dumps(payload) +
          ". These are authorized test calls. Do not use shell.")
messages = invoke(os.environ["ARGOISM_URL"], os.environ["ARGOISM_DELEGATE_TOKEN"], prompt, output)
calls = [message["tool"] for message in messages if message.get("tool")]
assert calls == ["dataset_prepare_input", "run_submit"], calls
read = next(message for message in messages if message.get("csv"))
assert read["csv"] == "city_id,year,gdp\nC01,2020,100\nC01,2021,110\n"
assert read["capability"] == "download" and read["row_count"] == 2
assert view["grant_id"] != payload["inputs"][0]["grant_id"]
result = next(message for message in messages if message.get("run_id"))
assert result["state"] == "ready"
print(json.dumps({"run_id": result["run_id"], "state": result["state"], "tools": calls,
                  "download_view_ref": read["view_ref"], "download_grant_id": view["grant_id"],
                  "compute_grant_id": payload["inputs"][0]["grant_id"]}))
