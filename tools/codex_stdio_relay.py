"""Transparent stdio relay recording protocol methods and safe synthetic-run metadata."""
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread, Lock

target = Path(os.environ["ARGOISM_WIRE_LOG"])
lock = Lock()
child = subprocess.Popen([sys.executable, "-m", "argoism.mcp_server", "--url", os.environ["ARGOISM_URL"]],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
methods = {}

def forward(source, destination, incoming):
    try:
        for line in iter(source.readline, b""):
            try:
                msg = json.loads(line)
                ident = msg.get("id")
                record = {"direction": "client" if incoming else "server", "id": ident}
                if incoming:
                    method = msg.get("method")
                    if ident is not None:
                        methods[ident] = method
                    record["method"] = method
                    if method == "tools/call":
                        record["tool"] = msg.get("params", {}).get("name")
                else:
                    record["method"] = methods.get(ident)
                    result = msg.get("result")
                    record["ok"] = isinstance(result, dict) and not result.get("isError")
                    if record["method"] == "initialize" and isinstance(result, dict):
                        record["protocol"] = result.get("protocolVersion")
                    if record["method"] == "tools/list" and isinstance(result, dict):
                        record["tools"] = [tool["name"] for tool in result["tools"]]
                    if record["method"] == "tools/call" and record["ok"]:
                        data = result.get("structuredContent")
                        if data is None:
                            try:
                                data = json.loads(result["content"][0]["text"])
                            except (KeyError, ValueError, IndexError):
                                data = {}
                        if isinstance(data, dict):
                            for key in ("row_count", "view_ref", "view_hash", "capability", "run_id", "state", "checkpoint_id"):
                                if key in data:
                                    record[key] = data[key]
                            if isinstance(data.get("csv"), str):
                                record["csv"] = data["csv"]
                with lock, target.open("a", encoding="utf-8") as out:
                    out.write(json.dumps(record, ensure_ascii=False) + "\n")
            except (ValueError, AttributeError, KeyError, TypeError):
                with lock, target.open("a", encoding="utf-8") as out:
                    out.write(json.dumps({"invalid_jsonrpc": True}) + "\n")
            destination.write(line)
            destination.flush()
    except (BrokenPipeError, OSError):
        pass

Thread(target=forward, args=(sys.stdin.buffer, child.stdin, True), daemon=True).start()
forward(child.stdout, sys.stdout.buffer, False)
raise SystemExit(child.wait())
