"""Local stdio adapter. The REST server enforces the same delegate policy for every call."""
import argparse
import http.client
import json
import os
from typing import Literal
from uuid import UUID
from urllib.parse import urlencode, urlsplit

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from argoism.core import canonical
from argoism.run_contracts import EnvironmentLock, RunInput

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def path_id(value):
    try:
        return str(UUID(value))
    except ValueError:
        raise ToolError("Expected a valid object ID") from None


class LocalAPI:
    def __init__(self, url, token, *, require_delegate=True):
        parsed = urlsplit(url)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
            or parsed.path.rstrip("/") != "/api/v1" or parsed.username or parsed.query or parsed.fragment):
            raise ValueError("Expected a loopback Argoism API URL")
        if not token:
            raise ValueError("ARGOISM_DELEGATE_TOKEN is required")
        self.port = parsed.port
        self.token = token
        if require_delegate and self.request("GET", "/identity")["kind"] != "delegate":
            raise ValueError("The MCP server accepts a session delegate token")

    def request(self, method, path, payload=None, key=None, *, plain=False, binary=False, content_type=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=45)
        headers = {"Authorization": "Bearer " + self.token}
        if key:
            headers["Idempotency-Key"] = key
        body = None
        if isinstance(payload, bytes):
            body = payload
            headers["Content-Type"] = content_type
        elif payload is not None:
            body = canonical(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, "/api/v1" + path, body, headers)
            response = connection.getresponse()
            data = response.read(17 * 1024 * 1024)
            if response.status >= 400:
                try:
                    code = json.loads(data).get("error_code", "HTTP_ERROR")
                except ValueError:
                    code = "HTTP_ERROR"
                raise ToolError(f"{code} (HTTP {response.status})")
            if binary:
                return data
            return data.decode("utf-8") if plain else json.loads(data)
        finally:
            connection.close()


def build_mcp(api, *, stata=False, mixed=False, team=False):
    server = MCPServer("Argoism P0a")
    if mixed:
        @server.tool(annotations=READ_ONLY)
        def coding_assignment(round_id: str) -> dict:
            """Read only the A0 excerpts explicitly assigned to this coder."""
            return api.request("GET","/mixed/tasks/"+path_id(round_id))

    @server.tool(annotations=READ_ONLY)
    def catalog_search(query: str, cursor: int = 0) -> dict:
        """Search authorized variable names and aliases."""
        return api.request("GET", "/datasets?" + urlencode({"query": query, "cursor": cursor}))

    @server.tool(annotations=READ_ONLY)
    def dataset_describe(snapshot_id: str) -> dict:
        """Describe an authorized snapshot."""
        return api.request("GET", "/snapshots/" + path_id(snapshot_id))

    @server.tool(annotations=WRITE)
    def dataset_prepare_input(session_id: str, grant_id: str, snapshot_id: str, selector: dict,
                              idempotency_key: str, mode: str = "exploration") -> dict:
        """Prepare a scoped input. Download grants can return CSV; compute grants return lock metadata only."""
        result = api.request("POST", "/inputs/prepare", {
            "session_id": session_id, "grant_id": grant_id, "snapshot_id": snapshot_id,
            "selector": selector, "mode": mode,
        }, idempotency_key)
        if result["capability"] == "download":
            text = api.request("GET", f"/inputs/{result['view_ref']}/download", plain=True)
            response = "typed_view" if result.get("media_type") == "application/json" else "csv"
            return {**result, response: text if len(text.encode("utf-8")) <= 100_000 else None}
        return result

    @server.tool(annotations=READ_ONLY)
    def workspace_status(workspace_id: str) -> dict:
        """Observe the working tree and registered checkpoint."""
        return api.request("GET", f"/workspaces/{path_id(workspace_id)}/status")

    @server.tool(annotations=WRITE)
    def workspace_checkpoint(workspace_id: str, idempotency_key: str, expected_head: str | None = None,
                             files: dict[str,str] | None = None) -> dict:
        """Freeze workspace source. In team mode pass files and an empty workspace_id for a fresh private checkout."""
        if files is not None:
            if not team or workspace_id or expected_head:
                raise ToolError("Fresh team uploads require an empty workspace_id and no existing HEAD")
            return api.request("POST","/team/checkpoints",{"files":files},idempotency_key)
        return api.request("POST", "/workspaces/checkpoints",
                           {"workspace_id": workspace_id, "expected_head": expected_head}, idempotency_key)

    @server.tool(annotations=WRITE)
    def run_submit(schema_version: Literal[1], session_id: str, checkpoint_id: str, code_bundle_hash: str,
                   entrypoint_script: str, inputs: list[RunInput], environment_lock: EnvironmentLock,
                   output_paths: list[Literal["result.json"]], requested_purpose: str, seed: int | None,
                   idempotency_key: str, mode: Literal["exploration", "formal"]) -> dict:
        """Submit RunSpec v1 using compute grants. Formal requests wait for Owner confirmation."""
        return api.request("POST", "/runs", {
            "schema_version": schema_version, "session_id": session_id, "checkpoint_id": checkpoint_id,
            "code_bundle_hash": code_bundle_hash, "entrypoint_script": entrypoint_script,
            "inputs": [item.model_dump(mode="json") for item in inputs],
            "environment_lock": environment_lock.model_dump(mode="json"), "output_paths": output_paths,
            "requested_purpose": requested_purpose, "seed": seed, "idempotency_key": idempotency_key, "mode": mode,
        }, idempotency_key)

    @server.tool(annotations=READ_ONLY)
    def run_status(run_id: str) -> dict:
        """Read state of an authorized run."""
        return api.request("GET", f"/runs/{path_id(run_id)}")

    @server.tool(annotations=READ_ONLY)
    def run_results(run_id: str) -> dict:
        """Read results of an authorized run."""
        return api.request("GET", f"/runs/{path_id(run_id)}/results")

    @server.tool(annotations=WRITE)
    def datapr_create(change: dict, idempotency_key: str) -> dict:
        """Create a candidate in an authorized dataset, subject to full change scope."""
        return api.request("POST", "/changes", change, idempotency_key)

    @server.tool(annotations=WRITE)
    def datapr_preview(change_revision_id: str, idempotency_key: str) -> dict:
        """Preview an authorized candidate without publishing it."""
        return api.request("POST", f"/changes/{path_id(change_revision_id)}/preview", {}, idempotency_key)

    if stata:
        from argoism.stata_analysis import StataAnalysis

        @server.tool(annotations=WRITE)
        def stata_ols(action: Literal["preview", "submit"], request: StataAnalysis, idempotency_key: str) -> dict:
            """Preview or submit fixed clustered OLS on a live compute grant. Formal work waits for Owner."""
            endpoint = "/stata/preview" if action == "preview" else "/stata/runs"
            return api.request("POST", endpoint, request.model_dump(mode="json"), idempotency_key)

    if os.environ.get("ARGOISM_V2_MCP")=="1" and not team:
        @server.tool(annotations=READ_ONLY)
        def research_status(run: str) -> dict:
            """Inspect authorized frozen task graph, execution status and evidence hashes."""
            return api.request("GET","/harness/"+path_id(run))

        @server.tool(annotations=WRITE)
        def research_dispatch(run: str,key: str) -> dict:
            """Dispatch the bound human-approved plan once with an idempotency key."""
            return api.request("POST","/harness",dict(action="dispatch",run=path_id(run),node="dispatch"),key)
    if os.environ.get("ARGOISM_V1_MCP")=="1":
        @server.tool(annotations=READ_ONLY)
        def study_evidence(project: str) -> dict:
            """Read approved project summary and results. No raw data."""
            return api.request("GET","/studies/"+path_id(project))

        @server.tool(annotations=WRITE)
        def study_action(project: str, revision: str, action: Literal["suggest","start"],
                         key: str, note: str="", items: list[str] | None=None) -> dict:
            """Propose a plan or execute exactly the human-approved item list once."""
            return api.request("POST","/studies/"+path_id(project),
                               dict(action=action,revision=revision,note=note,items=items),key)
    if os.environ.get("ARGOISM_R3_MCP")=="1" and not team:
        from argoism.r3_mcp_tools import register_r3_tools
        register_r3_tools(server, api, path_id)
    if os.environ.get("ARGOISM_R4_MCP")=="1" and not team:
        from argoism.r4_mcp_tools import register_r4_tools
        register_r4_tools(server, api, path_id)
    if os.environ.get("ARGOISM_R5_MCP")=="1" and not team:
        from argoism.r5_mcp_tools import register_r5_tools
        if os.environ.get("ARGOISM_R3_MCP")!="1" and os.environ.get("ARGOISM_R4_MCP")!="1":
            r5_server = MCPServer("Argoism R5 Pilot")
            register_r5_tools(r5_server, api, path_id)
            return r5_server
        register_r5_tools(server, api, path_id)
    if team:
        from argoism.team_tools import register
        register(server,api)
    return server


def serve(url, *, stata=False, mixed=False, team=False):
    require_dlg = (
        os.environ.get("ARGOISM_R3_MCP") != "1"
        and os.environ.get("ARGOISM_R4_MCP") != "1"
        and os.environ.get("ARGOISM_R5_MCP") != "1"
    )
    build_mcp(LocalAPI(url, os.environ.get("ARGOISM_DELEGATE_TOKEN"), require_delegate=require_dlg), stata=stata or team,mixed=mixed or team,team=team).run(transport="stdio")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--stata", action="store_true")
    parser.add_argument("--mixed", action="store_true")
    parser.add_argument("--team", action="store_true")
    options = parser.parse_args()
    serve(options.url, stata=options.stata,mixed=options.mixed,team=options.team)
