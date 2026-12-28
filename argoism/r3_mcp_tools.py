"""Versioned R3 local MCP tools (registered when ARGOISM_R3_MCP=1)."""
from mcp.types import ToolAnnotations

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def register_r3_tools(server, api, path_id):
    @server.tool(annotations=READ_ONLY)
    def r3_task_status(task_id: str, after: int = 0) -> dict:
        """Read authorized R3 task graph, incremental events, and sanitized summary (no raw keys or logs)."""
        return api.request("GET", f"/r3/delegate/tasks/{path_id(task_id)}?after={max(0, int(after))}")

    @server.tool(annotations=WRITE)
    def r3_claim_aux_task(task_id: str, node: str, idempotency_key: str) -> dict:
        """Claim an approved R3 auxiliary tool-selection node idempotently."""
        return api.request("POST", f"/r3/delegate/tasks/{path_id(task_id)}/claim", {"node": node}, idempotency_key)

    @server.tool(annotations=WRITE)
    def r3_submit_aux_choice(task_id: str, node: str, tool: str, idempotency_key: str, reason: str = "") -> dict:
        """Submit a constrained tool choice from the approved R3 menu."""
        return api.request(
            "POST", f"/r3/delegate/tasks/{path_id(task_id)}/submit",
            {"node": node, "tool": tool, "reason": reason}, idempotency_key,
        )

    @server.tool(annotations=READ_ONLY)
    def r3_task_report(task_id: str) -> dict:
        """Read the sanitized R3 structured report and evidence index."""
        return api.request("GET", f"/r3/delegate/tasks/{path_id(task_id)}/report")

    @server.tool(annotations=WRITE)
    def r3_task_cancel(task_id: str, idempotency_key: str) -> dict:
        """Cancel the bound R3 task if authorized."""
        return api.request("POST", f"/r3/delegate/tasks/{path_id(task_id)}/cancel", {}, idempotency_key)
