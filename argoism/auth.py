from dataclasses import dataclass
import json
import secrets

from argoism.core import audit, canonical, denied, journal, now, relative_path, sha, uid, Problem


@dataclass(frozen=True)
class Actor:
    id: str
    kind: str
    namespace: str
    session_id: str | None = None
    delegator_id: str | None = None
    scopes: frozenset[str] = frozenset()

    @property
    def can_change(self):
        return "change" in self.scopes


def token_digest(token):
    return sha(token.encode("utf-8"))


def identity(sql, header):
    if not header or not header.startswith("Bearer ") or not 20 <= len(header[7:]) <= 150:
        raise denied(401)
    digest = token_digest(header[7:])
    row = sql.execute(
        "SELECT * FROM principals WHERE owner_token_digest=? AND kind='owner' AND state='active'", (digest,)
    ).fetchone()
    from .account62 import bound,session_owner
    if bound(sql):
        row=session_owner(sql,digest)
    if row:
        return Actor(row["id"], "owner", row["namespace_id"])
    at = now()
    row = sql.execute(
        """SELECT p.id,p.namespace_id,d.session_id,d.delegator_id,d.scopes_json
           FROM delegations d JOIN principals p ON d.principal_id=p.id
           JOIN principals o ON d.delegator_id=o.id
           JOIN research_sessions s ON s.id=d.session_id
           WHERE d.token_digest=? AND d.revoked_at IS NULL AND d.valid_from<=? AND d.expires_at>?
           AND p.kind='delegate' AND p.state='active' AND o.kind='owner' AND o.state='active'
           AND p.namespace_id=o.namespace_id AND s.owner_id=o.id AND s.state='active'""",
        (digest, at, at),
    ).fetchone()
    if not row:
        raise denied(401)
    return Actor(row["id"], "delegate", row["namespace_id"], row["session_id"], row["delegator_id"],
                 frozenset(json.loads(row["scopes_json"])))


def owner(actor):
    if actor.kind != "owner":
        raise denied()
    return actor


def local_token(root):
    path = root / "owner.token"
    if not path.exists():
        from argoism.storage import atomic_write

        atomic_write(path, secrets.token_urlsafe(32).encode("ascii"), replace=False)
    return path.read_text(encoding="ascii").strip()


def initialize(ledger, bootstrap_digest, key, body, authorization):
    with ledger.connection(write=True) as sql:
        existing = sql.execute("SELECT * FROM principals WHERE kind='owner'").fetchone()
        owner_id = existing["id"] if existing else uid()
        if existing:
            replay = sql.execute(
                "SELECT 1 FROM operation_journal WHERE actor_id=? AND operation_type='space.init' AND idempotency_key=?",
                (owner_id, key),
            ).fetchone()
            if not replay or authorization:
                owner(identity(sql, authorization))
            if not replay:
                raise Problem(409, "SPACE_INITIALIZED", "A personal space already exists")

        def create(operation):
            data = relative_path(body["data_root"])
            workspace = relative_path(body["workspace_root"])
            reserved = {"team.schema", "team.ready", "owner.token", "argoism.sqlite", "argoism.sqlite-wal", "argoism.sqlite-shm"}
            if (data.parts[0].lower() in reserved or workspace.parts[0].lower() in reserved
                or str(data).casefold() == str(workspace).casefold()
                or str(data).casefold().startswith(str(workspace).casefold() + "/")
                or str(workspace).casefold().startswith(str(data).casefold() + "/")):
                raise Problem(422, "INVALID_PATH", "Choose independent data and workspace directories")
            for path in (data, workspace):
                target = ledger.root.joinpath(*path.parts)
                if not target.resolve().is_relative_to(ledger.root):
                    raise Problem(422, "INVALID_PATH", "Directory leaves the instance")
                if target.exists() and not target.is_dir():
                    raise Problem(422, "INVALID_PATH", "Use a directory")
                target.mkdir(parents=True, exist_ok=True)
            namespace = uid()
            sql.execute("INSERT INTO principals VALUES (?,?,?,?,?,?,?,?)",
                        (owner_id, namespace, "owner", body["space_name"], "active",
                         bootstrap_digest, canonical(body), now()))
            audit(sql, Actor(owner_id, "owner", namespace), "space_initialized", namespace, operation,
                  {"profile": "P-Public"})
            return {"owner_id": owner_id, "profile": "P-Public"}

        return journal(sql, owner_id, "space.init", key, body, create)


def can_see(sql, actor, dataset, snapshot_id):
    if dataset["lifecycle_state"] != "active" or dataset["access_tier"] != "A0":
        return False
    if actor.namespace != dataset["namespace_id"]:
        return False
    from argoism.mixed_policy import linked
    link = linked(sql,snapshot_id)
    if link and (actor.kind!="owner" or sql.execute("""SELECT 1 FROM mixed_records a
        JOIN mixed_records r ON r.stream=a.stream AND r.kind='revoke' WHERE a.id=?""",
        (link["approval_id"],)).fetchone()):
        return False
    if actor.kind == "owner":
        return actor.id == dataset["owner_id"]
    at = now()
    return sql.execute(
        """SELECT 1 FROM session_bindings b JOIN data_grants g
           ON g.session_id=b.session_id AND g.snapshot_id=b.snapshot_id
           WHERE b.session_id=? AND b.dataset_id=? AND b.snapshot_id=? AND g.principal_id=?
           AND b.revision=(SELECT data_binding_revision FROM research_sessions WHERE id=b.session_id)
           AND g.revoked_at IS NULL
           AND g.valid_from<=? AND g.expires_at>? LIMIT 1""",
        (actor.session_id, dataset["id"], snapshot_id, actor.id, at, at),
    ).fetchone() is not None


def issue_catalog_token(ledger, header, snapshot_id, allow_changes=False):
    token = secrets.token_urlsafe(32)
    ts, expires = now(), now(3600)
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        row = sql.execute(
            "SELECT d.* FROM datasets d JOIN dataset_snapshots s ON s.dataset_id=d.id WHERE s.id=?",
            (snapshot_id,),
        ).fetchone()
        if not row or not can_see(sql, actor, row, snapshot_id):
            raise denied(404)
        principal, session = uid(), uid()
        sql.execute("INSERT INTO principals VALUES (?,?,?,?,?,?,?,?)",
                    (principal, actor.namespace, "delegate", "Catalog delegate", "active", None, None, ts))
        sql.execute("INSERT INTO research_sessions VALUES (?,?,?,?,?,?,?,?)",
                    (session, actor.id, "Catalog", "require_confirm_each_run", "active", 1, ts, ts))
        sql.execute("INSERT INTO session_bindings VALUES (?,?,?,?,?,?,?)",
                    (uid(), session, row["id"], snapshot_id, "primary", 1, ts))
        scopes = ["catalog", "change"] if allow_changes else ["catalog"]
        delegation_id = uid()
        sql.execute("INSERT INTO delegations VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (delegation_id, principal, actor.id, session, token_digest(token), canonical(scopes), ts, expires, None, ts))
        manifest = sql.execute("SELECT manifest_json FROM dataset_snapshots WHERE id=?", (snapshot_id,)).fetchone()
        fields = [column["physical_name"] for column in json.loads(manifest[0])["columns"]]
        selector = {"schema_version": 1, "type": "table", "columns": fields, "key_filters": [],
                    "purpose": "Catalog", "destination": "local", "limit": None}
        sql.execute("INSERT INTO data_grants VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uid(), principal, session, snapshot_id, "describe", canonical(selector),
                     "Catalog", "local", 1, ts, expires, None, "explicit_grant", ts, ts))
        audit(sql, actor, "catalog_delegate_issued", delegation_id, uid(),
              {"snapshot_id": snapshot_id, "allow_changes": allow_changes})
    return token


def selectors_for(sql, actor, snapshot_id, capabilities):
    at = now()
    rows = sql.execute(
        """SELECT capability,selector_json FROM data_grants
           WHERE principal_id=? AND session_id=? AND snapshot_id=? AND revoked_at IS NULL
           AND valid_from<=? AND expires_at>?""", (actor.id, actor.session_id, snapshot_id, at, at))
    return [json.loads(row["selector_json"]) for row in rows if row["capability"] in capabilities]


def catalog_columns(sql, actor, snapshot_id, *, describe=False):
    if actor.kind == "owner":
        return None
    if "catalog" not in actor.scopes:
        raise denied(404)
    capabilities = ("describe", "download", "compute") if describe else ("discover", "describe", "download", "compute")
    selectors = selectors_for(sql, actor, snapshot_id, capabilities)
    if not selectors:
        raise denied(404)
    return {col for selector in selectors for col in selector["columns"]}


def full_change_access(sql, actor, manifest):
    if actor.kind == "owner":
        return True
    required = {col.physical_name for col in manifest.columns}
    capabilities = ("describe","download","compute")
    if sql.execute("SELECT 1 FROM task_identities WHERE principal_id=?", (actor.id,)).fetchone():
        capabilities = ("download",)
    return actor.can_change and any(
        not selector["key_filters"] and selector["limit"] is None and set(selector["columns"]) == required
        for selector in selectors_for(sql, actor, manifest.snapshot_id, capabilities)
    )
