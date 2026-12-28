"""Versioned R4 local MCP tools (registered when ARGOISM_R4_MCP=1)."""
from mcp.types import ToolAnnotations

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def register_r4_tools(server, api, path_id):
    @server.tool(annotations=READ_ONLY)
    def r4_round_status(round_id: str, after: int = 0) -> dict:
        """Read authorized R4 round status, incremental events, and sanitized summary."""
        return api.request("GET", f"/r4/delegate/rounds/{path_id(round_id)}?after={max(0, int(after))}")

    @server.tool(annotations=WRITE)
    def r4_claim_review_task(round_id: str, node: str, idempotency_key: str) -> dict:
        """Claim the approved R4 collaborative review node idempotently."""
        return api.request("POST", f"/r4/delegate/rounds/{path_id(round_id)}/claim", {"node": node}, idempotency_key)

    @server.tool(annotations=WRITE)
    def r4_submit_review_choice(round_id: str, node: str, tool: str, idempotency_key: str, reason: str = "") -> dict:
        """Submit a constrained review tool choice from the approved R4 menu."""
        return api.request(
            "POST", f"/r4/delegate/rounds/{path_id(round_id)}/submit",
            {"node": node, "tool": tool, "reason": reason}, idempotency_key,
        )

    @server.tool(annotations=READ_ONLY)
    def r4_round_report(round_id: str) -> dict:
        """Read the sanitized R4 round report, comparison, and evidence index."""
        return api.request("GET", f"/r4/delegate/rounds/{path_id(round_id)}/report")

    @server.tool(annotations=WRITE)
    def r4_round_cancel(round_id: str, idempotency_key: str) -> dict:
        """Cancel the bound R4 round if authorized."""
        return api.request("POST", f"/r4/delegate/rounds/{path_id(round_id)}/cancel", {}, idempotency_key)
