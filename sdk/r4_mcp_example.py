"""Runnable standalone local MCP stdio client example for R4 (initialize -> tools/list -> tools/call).

Usage:
  ARGOISM_DELEGATE_TOKEN=<r4_delegate_token> python -B sdk/r4_mcp_example.py --url http://127.0.0.1:<port>/api/v1 --round-id <uuid> [--claim --tool verify_cross_round_consistency]
"""
import argparse
import asyncio
import json
import os
import sys
import uuid

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def run_example(url: str, round_id: str, *, claim: bool = False, tool: str | None = None):
    env = {
        **{k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "PYTHONPATH")},
        "ARGOISM_DELEGATE_TOKEN": os.environ["ARGOISM_DELEGATE_TOKEN"],
        "ARGOISM_R4_MCP": "1",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", "argoism.mcp_server", "--url", url],
        env=env,
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init_res = await session.initialize()
            listed = await session.list_tools()
            tool_names = [t.name for t in listed.tools]
            status_res = await session.call_tool("r4_round_status", {"round_id": round_id, "after": 0})
            out = {
                "server": init_res.server_info.name,
                "r4_tools": [n for n in tool_names if n.startswith("r4_")],
                "status_ok": not status_res.is_error,
                "status": json.loads(status_res.content[0].text) if status_res.content else None,
            }
            if claim:
                c_res = await session.call_tool("r4_claim_review_task", {
                    "round_id": round_id, "node": "r4_review", "idempotency_key": f"r4-claim-{uuid.uuid4().hex}",
                })
                out["claim"] = json.loads(c_res.content[0].text) if c_res.content else None
                if tool:
                    s_res = await session.call_tool("r4_submit_review_choice", {
                        "round_id": round_id, "node": "r4_review", "tool": tool,
                        "reason": "r4_mcp_example_choice", "idempotency_key": f"r4-sub-{uuid.uuid4().hex}",
                    })
                    out["submit"] = json.loads(s_res.content[0].text) if s_res.content else None
            print(json.dumps(out, ensure_ascii=False, indent=2))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True)
    p.add_argument("--round-id", required=True)
    p.add_argument("--claim", action="store_true")
    p.add_argument("--tool", default=None)
    args = p.parse_args()
    asyncio.run(run_example(args.url, args.round_id, claim=args.claim, tool=args.tool))


if __name__ == "__main__":
    main()
