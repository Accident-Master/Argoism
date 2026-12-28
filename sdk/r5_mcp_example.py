"""Standalone restricted local MCP stdio client example for R5 (SPEC-01/TFP_LP-PILOT).

Zero host filesystem browsing, zero raw rows, zero Computer Use.

Usage:
  ARGOISM_DELEGATE_TOKEN=<r5d_token> python -B sdk/r5_mcp_example.py \\
    --url http://127.0.0.1:<port>/api/v1 --pilot-run-id <uuid> [--execute] [--wait] [--summary]
"""
import argparse
import asyncio
import json
import os
import sys
import time
import uuid

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _parse_tool_res(res):
    if not res.content:
        return None
    txt = res.content[0].text
    try:
        return json.loads(txt)
    except Exception:
        return txt


async def run_client(
    url: str,
    pilot_run_id: str,
    *,
    execute: bool = False,
    wait: bool = False,
    summary: bool = False,
    execute_key: str | None = None,
    timeout_seconds: int = 180,
):
    env = {
        **{k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "PYTHONPATH")},
        "ARGOISM_DELEGATE_TOKEN": os.environ["ARGOISM_DELEGATE_TOKEN"],
        "ARGOISM_R5_MCP": "1",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", "argoism.mcp_server", "--url", url],
        env=env,
    )
    transcript = {"calls": [], "protocol_trace": []}
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init_res = await session.initialize()
            listed = await session.list_tools()
            tool_names = sorted(t.name for t in listed.tools)
            transcript["server"] = init_res.server_info.name
            transcript["protocol_version"] = str(getattr(init_res, "protocol_version", ""))
            transcript["tools"] = tool_names
            transcript["protocol_trace"].append({
                "method": "initialize",
                "server_info": {"name": init_res.server_info.name, "version": getattr(init_res.server_info, "version", "")},
                "protocol_version": transcript["protocol_version"],
            })
            transcript["protocol_trace"].append({
                "method": "tools/list",
                "tools": tool_names,
            })

            def _record_call(tool_name, args_obj, call_res, parsed):
                entry = {
                    "tool": tool_name,
                    "is_error": bool(call_res.is_error),
                }
                transcript["calls"].append(entry)
                trace_res = parsed
                if tool_name == "r5_get_status" and isinstance(parsed, dict):
                    trace_res = {
                        "phase": parsed.get("phase"),
                        "last_seq": parsed.get("last_seq"),
                        "events_count": len(parsed.get("events") or []),
                        "nodes": {k: v.get("state") for k, v in (parsed.get("nodes") or {}).items()},
                    }
                elif tool_name == "r5_get_summary" and isinstance(parsed, dict):
                    trace_res = {
                        "phase": parsed.get("phase"),
                        "three_way_match": parsed.get("three_way_match"),
                        "core": parsed.get("core"),
                        "sample": {k: (parsed.get("sample") or {}).get(k) for k in ("N", "G", "df", "ascii_lf_key_sha256")},
                    }
                transcript["protocol_trace"].append({
                    "method": "tools/call",
                    "name": tool_name,
                    "arguments": args_obj,
                    "is_error": bool(call_res.is_error),
                    "response": trace_res,
                })

            disc_args = {"pilot_run_id": pilot_run_id}
            disc = await session.call_tool("r5_discover", disc_args)
            disc_parsed = _parse_tool_res(disc)
            transcript["discover"] = disc_parsed
            _record_call("r5_discover", disc_args, disc, disc_parsed)

            plan_args = {"pilot_run_id": pilot_run_id}
            plan = await session.call_tool("r5_get_plan", plan_args)
            plan_parsed = _parse_tool_res(plan)
            transcript["plan"] = plan_parsed
            _record_call("r5_get_plan", plan_args, plan, plan_parsed)

            if execute:
                idem = execute_key or f"r5-exec-{uuid.uuid4().hex}"
                ex_args = {"pilot_run_id": pilot_run_id, "idempotency_key": idem}
                ex = await session.call_tool("r5_request_execute", ex_args)
                ex_parsed = _parse_tool_res(ex)
                transcript["execute"] = ex_parsed
                transcript["execute_is_error"] = bool(ex.is_error)
                transcript["execute_key"] = idem
                _record_call("r5_request_execute", ex_args, ex, ex_parsed)
                if ex.is_error:
                    return transcript

            st_args = {"pilot_run_id": pilot_run_id, "after": 0}
            st = await session.call_tool("r5_get_status", st_args)
            st_data = _parse_tool_res(st)
            transcript["status"] = st_data
            _record_call("r5_get_status", st_args, st, st_data)

            if wait and not st.is_error and isinstance(st_data, dict):
                terminal = {
                    "complete", "complete_with_warnings", "failed", "quarantined",
                    "cancelled", "revoked", "expired", "needs_reconcile", "stopped_drift",
                }
                deadline = time.monotonic() + timeout_seconds
                while st_data.get("phase") not in terminal and time.monotonic() < deadline:
                    await asyncio.sleep(0.8)
                    st = await session.call_tool("r5_get_status", st_args)
                    st_data = _parse_tool_res(st)
                    transcript["status"] = st_data
                    _record_call("r5_get_status", st_args, st, st_data)
                    if st.is_error or not isinstance(st_data, dict):
                        break

            if summary:
                sm_args = {"pilot_run_id": pilot_run_id}
                sm = await session.call_tool("r5_get_summary", sm_args)
                sm_parsed = _parse_tool_res(sm)
                transcript["summary_is_error"] = bool(sm.is_error)
                transcript["summary"] = sm_parsed
                _record_call("r5_get_summary", sm_args, sm, sm_parsed)

    return transcript


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True)
    p.add_argument("--pilot-run-id", required=True)
    p.add_argument("--execute", action="store_true")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--summary", action="store_true")
    p.add_argument("--execute-key", default=None)
    p.add_argument("--timeout", type=int, default=180)
    args = p.parse_args()
    out = asyncio.run(run_client(
        args.url, args.pilot_run_id,
        execute=args.execute, wait=args.wait, summary=args.summary,
        execute_key=args.execute_key, timeout_seconds=args.timeout,
    ))
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
