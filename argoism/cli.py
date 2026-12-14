import json
import os
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

import typer

from argoism.mcp_server import LocalAPI, path_id


def context(ctx: typer.Context, instance: Path = Path("instance"), port: int = 8765,
            as_delegate: bool = typer.Option(False, help="Use ARGOISM_DELEGATE_TOKEN for API commands.")):
    ctx.obj = (instance, port, as_delegate)


def api(ctx):
    instance, port, delegate = ctx.obj
    token = os.environ.get("ARGOISM_DELEGATE_TOKEN") if delegate else (instance / "owner.token").read_text("ascii").strip()
    return LocalAPI(f"http://127.0.0.1:{port}/api/v1", token, require_delegate=delegate)


def show(value):
    typer.echo(json.dumps(value, ensure_ascii=False))


def read_body(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def send(ctx, path, body, key):
    return api(ctx).request("POST", path, body, key or str(uuid4()))


def keyed_command(path, action):
    def command(ctx: typer.Context, identifier: str, key: str | None = None):
        show(send(ctx, path.format(id=path_id(identifier)), {}, key))
    command.__doc__ = action
    return command


def post_json(path, action):
    if "{id}" in path:
        def command(ctx: typer.Context, identifier: str, body: Path = typer.Option(...), key: str | None = None):
            show(send(ctx, path.format(id=path_id(identifier)), read_body(body), key))
    else:
        def command(ctx: typer.Context, body: Path = typer.Option(...), key: str | None = None):
            data = read_body(body)
            show(send(ctx, path, data, key or (data.get("idempotency_key") if path == "/runs" else None)))
    command.__doc__ = action
    return command


def read_command(path, action):
    def command(ctx: typer.Context, identifier: str):
        show(api(ctx).request("GET", path.format(id=path_id(identifier))))
    command.__doc__ = action
    return command


def install(app):
    app.callback()(context)
    groups = {name: typer.Typer(no_args_is_help=True) for name in
              ("file", "dataset", "catalog", "session", "delegate", "grant", "input", "workspace",
               "datapr", "run", "backup", "cda", "stata", "formats", "research","mixed")}
    for name, group in groups.items():
        app.add_typer(group, name=name)

    @groups["workspace"].command("contribute")
    def contribute(ctx: typer.Context, body: Path, key: str | None=None):
        """Submit a JSON files map in a fresh team workspace as a task delegate."""
        show(send(ctx,"/team/checkpoints",read_body(body),key))

    @app.command("team")
    def team(ctx: typer.Context, body: Path | None = None, key: str | None = None):
        """Read the role-specific board or execute a team request."""
        token = os.environ.get("ARGOISM_TEAM_TOKEN")
        client = LocalAPI(f"http://127.0.0.1:{ctx.obj[1]}/api/v1",token,require_delegate=False) if token else api(ctx)
        if body:
            show(client.request("POST","/team",read_body(body),key or str(uuid4())))
        else:
            show(client.request("GET","/team"))

    @app.command()
    def init(ctx: typer.Context, personal: bool = typer.Option(..., "--personal"), name: str = "Argoism",
             data_root: str = "data", workspace_root: str = "workspaces", key: str = "cli-personal-init"):
        """Initialize a running local personal instance."""
        if not personal:
            raise ValueError("Use --personal for P-Public")
        show(send(ctx, "/spaces/init", {"space_name": name, "data_root": data_root, "workspace_root": workspace_root}, key))

    @groups["file"].command()
    def stage(ctx: typer.Context, file: Path, synthetic: bool = typer.Option(..., "--synthetic/--non-synthetic"),
              access_tier: str = "A0", key: str | None = None):
        """Stage a local file with its declared classification."""
        if file.stat().st_size > 16 * 1024 * 1024:
            raise ValueError("File exceeds the 16 MiB upload limit")
        if any(char in file.name for char in ('"', "\r", "\n", "\\")):
            raise ValueError("Invalid filename")
        boundary = uuid4().hex
        head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{file.name}\"\r\n"
                "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8")
        envelope = head + file.read_bytes() + f"\r\n--{boundary}--\r\n".encode("ascii")
        query = urlencode({"access_tier": access_tier, "synthetic": str(synthetic).lower()})
        show(api(ctx).request("POST", "/uploads/stage?" + query, envelope, key or str(uuid4()),
                              content_type=f"multipart/form-data; boundary={boundary}"))

    @groups["catalog"].command()
    def search(ctx: typer.Context, query: str = typer.Argument(""), cursor: int = 0):
        """Search names and aliases."""
        show(api(ctx).request("GET", "/datasets?" + urlencode({"query": query, "cursor": cursor})))

    @groups["input"].command()
    def fetch(ctx: typer.Context, reference: str, output: Path | None = None):
        """Download a CSV or typed JSON view under a live download grant."""
        view = api(ctx).request("GET", f"/inputs/{path_id(reference)}/download", plain=True)
        if output:
            output.write_bytes(view.encode("utf-8"))
        else:
            typer.echo(view, nl=False)

    @groups["formats"].command("export")
    def formats_export(ctx: typer.Context, snapshot: str, output: Path, rebuilt: bool = False):
        """Export the preserved original or the independently rebuilt DTA."""
        artifact = "rebuilt-dta" if rebuilt else "original"
        data = api(ctx).request("GET", f"/formats/snapshots/{path_id(snapshot)}/{artifact}", binary=True)
        with output.open("xb") as stream:
            stream.write(data)
        show({"bytes_written": len(data), "output": str(output)})

    @groups["backup"].command()
    def create(ctx: typer.Context, key: str | None = None):
        """Create an instance backup."""
        show(send(ctx, "/backups", {}, key))

    @groups["backup"].command()
    def restore(backup: Path, destination: Path):
        """Verify and restore a backup to an empty directory."""
        from argoism.backups import restore_instance
        show(restore_instance(backup, destination))

    @groups["stata"].command("detect")
    def stata_detect(ctx: typer.Context):
        """Run a real local Stata diagnostic batch."""
        show(api(ctx).request("GET", "/stata/environment"))

    @groups["stata"].command("configure")
    def stata_configure(ctx: typer.Context, executable: Path | None = None):
        """Select a local executable, or reset to automatic discovery."""
        show(send(ctx, "/stata/configuration", {"executable": str(executable) if executable else None}, None))

    @groups["stata"].command("dictionary")
    def stata_dictionary(ctx: typer.Context, snapshot: str, build: bool = False, query: str = ""):
        """Build or search the native dictionary of a registered DTA original."""
        endpoint = f"/snapshots/{path_id(snapshot)}/stata-dictionary"
        show(send(ctx, endpoint, {}, None) if build else api(ctx).request("GET", endpoint + "?" + urlencode({"query": query})))

    @groups["cda"].command("report")
    def cda_report(ctx: typer.Context, identifier: str, body: Path = typer.Option(...), output: Path | None = None):
        """Read or export a difference report under two live download grants."""
        from argoism.cda_contracts import ComparisonAccess
        access = ComparisonAccess.model_validate(read_body(body))
        value = api(ctx).request("GET", f"/cda/alignments/{path_id(identifier)}/report?" + urlencode(access.model_dump()))
        if output:
            output.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        else:
            show(value)

    @groups["research"].command("lineage")
    def research_lineage(ctx: typer.Context, snapshot: str, field: str):
        """Read permitted frozen field lineage."""
        from urllib.parse import quote
        show(api(ctx).request("GET",f"/research/snapshots/{path_id(snapshot)}/fields/{quote(field,safe='')}/lineage"))

    @groups["research"].command("impact")
    def research_impact(ctx: typer.Context, before: str, after: str):
        """Compare two versions and find dependent runs."""
        show(api(ctx).request("GET",f"/research/snapshots/{path_id(before)}/impact?"+urlencode({"after":path_id(after)})))

    @groups["research"].command("candidates")
    def research_candidates(ctx: typer.Context):
        """List persisted construction candidates."""
        show(api(ctx).request("GET","/research/candidates"))

    @groups["mixed"].command("list")
    def mixed_records(ctx: typer.Context):
        show(api(ctx).request("GET","/mixed/records"))

    @groups["mixed"].command("trace")
    def mixed_trace(ctx: typer.Context, snapshot: str, city: str, year: int):
        from urllib.parse import quote
        show(api(ctx).request("GET",f"/mixed/trace/{path_id(snapshot)}/{quote(city,safe='')}/{year}"))

    @groups["mixed"].command("discover")
    def mixed_discovery(ctx: typer.Context, session: str, snapshot: str):
        show(api(ctx).request("GET",f"/mixed/discover/{path_id(session)}/{path_id(snapshot)}"))

    for group, name, path, help_text in (
        ("mixed","record","/mixed/records","Append an A0 record, mapping or review."),
        ("mixed","summary","/mixed/summary/{id}","Prepare a mixed analysis for formal confirmation."),
        ("dataset", "import", "/datasets/import", "Import a staged dataset and publish V1."),
        ("formats", "preview", "/formats/import/preview", "Inspect staged XLSX, Parquet, JSONL or DTA, or a registered DTA."),
        ("formats", "confirm", "/formats/import/confirm", "Publish the preview with its expected hash."),
        ("research", "structure", "/research/structures/{id}", "Declare a source observation and key."),
        ("dataset", "restore", "/datasets/{id}/restore-candidate", "Create a candidate from a historical snapshot."),
        ("session", "create", "/sessions", "Bind published snapshots to a new session."),
        ("delegate", "create", "/sessions/{id}/delegations", "Issue a delegate for the given session."),
        ("grant", "create", "/grants", "Create one scoped grant."),
        ("input", "prepare", "/inputs/prepare", "Prepare a view or obtain its input lock."),
        ("workspace", "checkpoint", "/workspaces/checkpoints", "Validate and freeze workspace code."),
        ("datapr", "create", "/changes", "Create a Data PR candidate."),
        ("datapr", "confirm", "/changes/{id}/confirm", "Confirm a matching preview and publish."),
        ("run", "submit", "/runs", "Submit RunSpec v1."),
        ("run", "confirm", "/runs/{id}/confirm", "Confirm a run's input, code and environment locks."),
        ("run", "accept", "/runs/{id}/accept", "Decide on a formal receipt."),
        ("cda", "access", "/cda/access", "Grant Owner two scoped reads for a pair of snapshots."),
        ("cda", "suggest", "/cda/suggest", "Propose key, definition and unit mappings."),
        ("cda", "confirm", "/cda/alignments", "Confirm an alignment and its tolerances."),
        ("cda", "adopt", "/cda/alignments/{id}/changes", "Generate a reverse Data PR for selected rows."),
        ("cda", "run", "/cda/alignments/{id}/runs", "Submit an independent exploration or formal rerun."),
        ("stata", "preview", "/stata/preview", "Review the authorized sample and actual Stata do-file."),
        ("stata", "run", "/stata/runs", "Submit a controlled Stata exploration or formal rerun."),
    ):
        groups[group].command(name)(post_json(path, help_text))

    for group, name, path, help_text in (
        ("research", "reconstruct", "/research/snapshots/{id}/reconstruct", "Repeat the original frozen construction."),
        ("delegate", "revoke", "/delegations/{id}/revoke", "Revoke a delegation."),
        ("grant", "revoke", "/grants/{id}/revoke", "Revoke a grant."),
        ("workspace", "reconcile", "/workspaces/{id}/reconcile", "Validate and observe manual Git HEAD."),
        ("datapr", "preview", "/changes/{id}/preview", "Preview a candidate and bind its hashes."),
        ("run", "cancel", "/runs/{id}/cancel", "Cancel queued or running work."),
    ):
        groups[group].command(name)(keyed_command(path, help_text))

    for group, name, path, help_text in (
        ("dataset", "describe", "/snapshots/{id}", "Read a snapshot dictionary."),
        ("formats", "verify-stata", "/formats/snapshots/{id}/stata-verification", "Read native Stata round-trip verification."),
        ("workspace", "status", "/workspaces/{id}/status", "Read workspace state."),
        ("run", "status", "/runs/{id}", "Read run state and frozen locks."),
        ("run", "logs", "/runs/{id}/logs", "Read run diagnostics."),
        ("run", "results", "/runs/{id}/results", "Read authorized results and receipt status."),
    ):
        groups[group].command(name)(read_command(path, help_text))
