"""Optional team MCP surface. No approval, ballot, role or publishing tools."""
from argoism.mcp_server import READ_ONLY, WRITE, path_id


def register(server, api):
    def mine():
        return api.request("GET","/team/mine")

    def submit(kind,target,note,key):
        return api.request("POST","/team",dict(action="submit",kind=kind,target=target,note=note),key)

    @server.tool(annotations=READ_ONLY)
    def identity_get() -> dict:
        """Check the current delegate and its session."""
        return api.request("GET","/identity")

    @server.tool(annotations=READ_ONLY)
    def task_get() -> dict:
        """Read the assigned purpose, expiry, workspace and explicit scope."""
        return {"tasks":api.request("GET","/team")["tasks"]}

    @server.tool(annotations=READ_ONLY)
    def grants_list() -> dict:
        """List live grants and exact capabilities after rebinding or revocation."""
        return {"grants":mine()["grants"]}

    @server.tool(annotations=READ_ONLY)
    def workspace_checkpoints() -> dict:
        """List my own frozen code and binding hashes."""
        return {"checkpoints":mine()["checkpoints"]}

    @server.tool(annotations=READ_ONLY)
    def environment_get() -> dict:
        """Get the Node Python environment lock for a run request."""
        return mine()["environment"]

    @server.tool(annotations=READ_ONLY)
    def runs_list() -> dict:
        """Find my run IDs and states after a restart."""
        return {"runs":mine()["runs"]}

    @server.tool(annotations=READ_ONLY)
    def run_logs(run_id: str) -> dict:
        """Retrieve safe diagnostics without local worker output."""
        return api.request("GET","/runs/"+path_id(run_id)+"/logs")

    @server.tool(annotations=WRITE)
    def run_cancel(run_id: str, idempotency_key: str) -> dict:
        """Request cancellation of my own unfinished run."""
        return api.request("POST","/runs/"+path_id(run_id)+"/cancel",{},idempotency_key)

    @server.tool(annotations=READ_ONLY)
    def datapr_list() -> dict:
        """Read candidate IDs and conflict states for my proposals."""
        return {"changes":mine()["changes"]}

    @server.tool(annotations=READ_ONLY)
    def operations_recent() -> dict:
        """Check the last 100 operation keys and states before retrying."""
        return {"operations":mine()["operations"]}

    @server.tool(annotations=READ_ONLY)
    def submissions_list() -> dict:
        """Read my submitted work and human review decisions."""
        return {"work":api.request("GET","/team")["work"]}

    @server.tool(annotations=WRITE)
    def handoff_submit(checkpoint_id: str, note: str, idempotency_key: str) -> dict:
        """Hand off a frozen checkpoint for a human review."""
        return submit("handoff",path_id(checkpoint_id),note,idempotency_key)

    @server.tool(annotations=WRITE)
    def receipt_submit(run_id: str, note: str, idempotency_key: str) -> dict:
        """Send my receipt for review without accepting its findings."""
        return submit("run",path_id(run_id),note,idempotency_key)

    @server.tool(annotations=WRITE)
    def change_submit(candidate_id: str, note: str, idempotency_key: str) -> dict:
        """Submit a previewed regular Data PR for human review."""
        return submit("change",path_id(candidate_id),note,idempotency_key)

    @server.tool(annotations=WRITE)
    def construction_submit(candidate_id: str, note: str, idempotency_key: str) -> dict:
        """Submit a frozen script candidate for human review."""
        return submit("script",path_id(candidate_id),note,idempotency_key)

    @server.tool(annotations=WRITE)
    def scope_request(requested_range: str, justification: str, idempotency_key: str) -> dict:
        """Ask for additional lag, adjacent entities or segments. Never grants access."""
        return submit("access",requested_range,justification,idempotency_key)

    @server.tool(annotations=READ_ONLY)
    def input_download(view_ref: str) -> dict:
        """Re-open a live downloaded view. Compute-only references are denied."""
        value=api.request("GET","/inputs/"+path_id(view_ref)+"/download",plain=True)
        return {"content":value if len(value.encode())<=100000 else None,"bytes":len(value.encode())}

    @server.tool(annotations=READ_ONLY)
    def grant_versions(dataset_id: str) -> dict:
        """List visible snapshot versions only for a specific granted dataset."""
        return {"versions":[r for r in mine()["grants"] if r["dataset_id"]==path_id(dataset_id)]}

    @server.tool(annotations=READ_ONLY)
    def checkpoint_compare(first: str, second: str) -> dict:
        """Compare code and data locks of my checkpoints without exposing source."""
        items={r["id"]:r for r in mine()["checkpoints"]}
        a,b=items.get(path_id(first)),items.get(path_id(second))
        if not a or not b:
            return {"available":False}
        return {"available":True,"code_changed":a["code_bundle_sha256"]!=b["code_bundle_sha256"],
                "data_changed":a["data_lock_hash"]!=b["data_lock_hash"]}

    @server.tool(annotations=READ_ONLY)
    def variable_history(variable_id: str) -> dict:
        """Compare granted dictionary revisions of a stable variable."""
        result=[]
        for sid in sorted({r["snapshot_id"] for r in mine()["grants"]}):
            snapshot=api.request("GET","/snapshots/"+path_id(sid))
            for column in snapshot["columns"]:
                if column["variable_id"]==variable_id:
                    result.append({"snapshot_id":sid,"column":column})
        return {"revisions":result}
