"""Minimal-surface versioned R5 local MCP tools (registered when ARGOISM_R5_MCP=1)."""
from mcp.types import ToolAnnotations

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def register_r5_tools(server, api, path_id):
    @server.tool(annotations=READ_ONLY)
    def r5_discover(pilot_run_id: str = "") -> dict:
        """Discover the authorized SPEC-01/TFP_LP-PILOT scope, allowed actions, and disclosure policy."""
        q = f"?pilot_run_id={path_id(pilot_run_id)}" if pilot_run_id else ""
        return api.request("GET", f"/r5/delegate/discover{q}")

    @server.tool(annotations=READ_ONLY)
    def r5_get_plan(pilot_run_id: str) -> dict:
        """Read the frozen sanitized SPEC-01/TFP_LP-PILOT plan (no raw rows, paths, or excluded columns)."""
        return api.request("GET", f"/r5/delegate/pilots/{path_id(pilot_run_id)}/plan")

    @server.tool(annotations=WRITE)
    def r5_request_execute(pilot_run_id: str, idempotency_key: str) -> dict:
        """Trigger the already human-approved pilot execution exactly once (idempotent on replay)."""
        return api.request("POST", f"/r5/delegate/pilots/{path_id(pilot_run_id)}/execute", {}, idempotency_key)

    @server.tool(annotations=READ_ONLY)
    def r5_get_status(pilot_run_id: str, after: int = 0) -> dict:
        """Read live sanitized execution progress, status ladder, budgets, and safe incremental events."""
        return api.request("GET", f"/r5/delegate/pilots/{path_id(pilot_run_id)}/status?after={max(0, int(after))}")

    @server.tool(annotations=READ_ONLY)
    def r5_get_summary(pilot_run_id: str) -> dict:
        """Read sanitized 3-way summary, sample attrition, and research memo when disclosure is authorized."""
        return api.request("GET", f"/r5/delegate/pilots/{path_id(pilot_run_id)}/summary")

    @server.tool(annotations=READ_ONLY)
    def r5_collab_poll(pilot_run_id: str, after_seq: int = 0, client_id: str = "mcp-delegate") -> dict:
        """Poll sanitized collaboration commands, decision locks, and handoff state by monotone cursor."""
        q = f"after_seq={max(0, int(after_seq))}&client_id={client_id}"
        return api.request("GET", f"/r5/delegate/pilots/{path_id(pilot_run_id)}/collab/poll?{q}")

    @server.tool(annotations=WRITE)
    def r5_collab_claim(pilot_run_id: str, client_id: str = "mcp-delegate", lease_seconds: int = 30) -> dict:
        """Atomically claim one eligible sanitized collaboration command with lease-epoch fencing."""
        return api.request("POST", f"/r5/delegate/pilots/{path_id(pilot_run_id)}/collab/claim",
                           {"client_id": client_id, "lease_seconds": max(5, min(120, int(lease_seconds)))})

    @server.tool(annotations=WRITE)
    def r5_collab_report(
        pilot_run_id: str, msg_id: str, lease_epoch: int, status: str, summary: str,
        idempotency_key: str, client_id: str = "mcp-delegate", evidence_digest: str = "",
        next_stage_effect: str = "", reason: str = "",
    ) -> dict:
        """Report fenced, idempotent progress or completion for a claimed collaboration command."""
        return api.request("POST", f"/r5/delegate/pilots/{path_id(pilot_run_id)}/collab/{path_id(msg_id)}/report", {
            "client_id": client_id, "lease_epoch": int(lease_epoch), "status": status,
            "summary": summary, "evidence_digest": evidence_digest, "next_stage_effect": next_stage_effect,
            "reason": reason, "idempotency_key": idempotency_key,
        }, idempotency_key)

    @server.tool(annotations=WRITE)
    def r5_collab_ask(
        pilot_run_id: str, node_key: str, issue_code: str, idempotency_key: str,
        fact_summary: str = "", impact: str = "", client_id: str = "mcp-delegate",
    ) -> dict:
        """Raise a sanitized, decision-locked question for the researcher (no raw rows, keys, or titles)."""
        return api.request("POST", f"/r5/delegate/pilots/{path_id(pilot_run_id)}/collab/ask", {
            "node_key": node_key, "issue_code": issue_code, "fact_summary": fact_summary,
            "impact": impact, "idempotency_key": idempotency_key, "client_id": client_id,
        }, idempotency_key)
