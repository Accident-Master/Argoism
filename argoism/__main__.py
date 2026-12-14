import json
from pathlib import Path
from urllib.parse import urlencode

import typer
import uvicorn
from mcp.server.mcpserver.exceptions import ToolError

from argoism.api import create_app
from argoism.auth import issue_catalog_token
from argoism.cli import install
from argoism.core import Ledger, Problem

app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_show_locals=False)
install(app)
mcp_commands = typer.Typer(no_args_is_help=True)
app.add_typer(mcp_commands, name="mcp")


@app.command()
def pair_node(destination: Path):
    """Generate separate credentials for one A0 Hub and one Python compute Node."""
    from argoism.node_channel import pair_node as generate
    typer.echo(generate(destination))


@app.command()
def serve(instance: Path = Path("instance"), port: int = 8765, node_pair: Path | None = None,
          node_bind: str = "127.0.0.1", node_port: int = 8778):
    """Serve the P-Public instance on loopback."""
    application = create_app(instance, node_pair=node_pair, node_bind=node_bind, node_port=node_port)
    uvicorn.run(application, host="127.0.0.1", port=port, proxy_headers=False, access_log=False)


@app.command("team-transfer")
def team_transfer(source: Path, destination: Path, selection: Path, confirm: str | None=None):
    """Preview selected personal history. Repeat with --confirm SELECTION_HASH to import."""
    from argoism.transfer import transfer
    from argoism.cli import read_body, show
    show(transfer(source,destination,read_body(selection),confirm))


@app.command("team-init")
def team_init(instance: Path = typer.Option(...), name: str = "Argoism Team"):
    """Initialize an empty PostgreSQL team on this single Node."""
    from argoism.auth import initialize, local_token, token_digest
    from argoism.postgres import configure
    configure(instance)
    ledger = Ledger(instance)
    ledger.migrate()
    token = local_token(ledger.root)
    value = initialize(ledger, token_digest(token), "team-init",
                       dict(space_name=name,data_root="data",workspace_root="workspaces",profile="P-Public"),None)
    typer.echo(json.dumps(value))


@app.command("delegate-catalog")
def catalog_token(snapshot: str = typer.Option(...), instance: Path = Path("instance"), allow_changes: bool = False):
    """Issue an expiring catalog token on the local instance."""
    root = instance.resolve()
    token = (root / "owner.token").read_text(encoding="ascii").strip()
    typer.echo(issue_catalog_token(Ledger(root), f"Bearer {token}", snapshot, allow_changes))


@app.command()
def restore(backup: Path = typer.Option(...), destination: Path = typer.Option(...)):
    """Verify and restore a backup to an empty directory."""
    from argoism.backups import restore_instance
    typer.echo(json.dumps(restore_instance(backup, destination)))


@mcp_commands.command("serve")
def serve_mcp(url: str = typer.Option("http://127.0.0.1:8765/api/v1"), stata: bool = False, team: bool = False, mixed: bool = False):
    """Serve the delegate MCP tools over stdio, optionally including Stata OLS."""
    from argoism.mcp_server import serve as run_stdio
    run_stdio(url, stata=stata,team=team,mixed=mixed)


def owner_api(instance, port):
    from argoism.mcp_server import LocalAPI
    return LocalAPI(f"http://127.0.0.1:{port}/api/v1", (instance / "owner.token").read_text("ascii").strip(),
                    require_delegate=False)


@app.command("catalog-search")
def search(query: str, instance: Path = Path("instance"), port: int = 8765):
    """Search catalog names and aliases."""
    api = owner_api(instance, port)
    typer.echo(json.dumps(api.request("GET", "/datasets?" + urlencode({"query": query})), ensure_ascii=False))


@app.command("run-status")
def status(run_id: str, instance: Path = Path("instance"), port: int = 8765):
    """Read a durable run state."""
    from argoism.mcp_server import path_id
    api = owner_api(instance, port)
    typer.echo(json.dumps(api.request("GET", f"/runs/{path_id(run_id)}")))


def main():
    try:
        app()
    except (Problem, ToolError, OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
