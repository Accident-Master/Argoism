from datetime import UTC, datetime
import json
from pathlib import Path
import secrets
import subprocess

from argoism.access_contracts import Selector
from argoism.auth import identity, owner, token_digest
from argoism.core import Problem, audit, canonical, denied, journal, now, relative_path, sha, stable_id, uid
from argoism.datasets import for_actor, load_snapshot, object_reference
from argoism.storage import atomic_write
from argoism.tabular import encode_csv, read_csv


def invalid(message):
    return Problem(422, "INVALID_REQUEST", message)


def scoped(actor, scope):
    if actor.kind != "owner" and scope not in actor.scopes:
        raise denied()
    return actor


def expiry(value):
    try:
        data = datetime.fromisoformat(value)
        if data.tzinfo is None:
            raise ValueError
        text = data.astimezone(UTC).isoformat(timespec="microseconds")
    except ValueError:
        raise invalid("Provide an expiry with timezone") from None
    if text <= now():
        raise invalid("Expiry must be in the future")
    return text


def session_for(sql, actor, session_id):
    row = sql.execute("SELECT * FROM research_sessions WHERE id=? AND state='active'", (session_id,)).fetchone()
    if not row or row["owner_id"] != (actor.delegator_id or actor.id) or (
        actor.session_id and actor.session_id != session_id
    ):
        raise denied(404)
    return row


def workspace_path(ledger, row):
    candidate = ledger.root.joinpath(*relative_path(row["workspace_root"]).parts)
    if not candidate.resolve().is_relative_to(ledger.root):
        raise invalid("Invalid workspace path")
    return candidate


def git(path, *args, missing_ok=False, raw=False, input_bytes=None):
    try:
        result = subprocess.run(["git", *args], cwd=path, check=False, capture_output=True, timeout=15,
                                input=input_bytes)
    except (OSError, subprocess.TimeoutExpired):
        raise Problem(503, "GIT_UNAVAILABLE", "Local Git unavailable") from None
    if result.returncode and not missing_ok:
        raise Problem(409, "GIT_FAILED", "Local Git operation failed")
    if result.returncode:
        return None
    return result.stdout if raw else result.stdout.decode("utf-8", errors="replace").strip()


def active_binding(sql, session, snapshot_id):
    return sql.execute(
        "SELECT 1 FROM session_bindings WHERE session_id=? AND revision=? AND snapshot_id=?",
        (session["id"], session["data_binding_revision"], snapshot_id),
    ).fetchone() is not None


def add_bindings(sql, actor, session_id, revision, bindings):
    if len({entry.dataset_id for entry in bindings}) != len(bindings):
        raise invalid("Bind at most one version of each dataset")
    for binding in bindings:
        dataset, _, _ = load_snapshot(sql, actor, binding.snapshot_id)
        if dataset["id"] != binding.dataset_id:
            raise denied(404)
        sql.execute("INSERT INTO session_bindings VALUES (?,?,?,?,?,?,?)",
                    (uid(), session_id, binding.dataset_id, binding.snapshot_id, "primary", revision, now()))


def create_session(ledger, header, key, body):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        def create(operation):
            session_id, ws_id, ts = stable_id(actor.id, "session", key), stable_id(actor.id, "workspace", key), now()
            sql.execute("INSERT INTO research_sessions VALUES (?,?,?,?,?,?,?,?)",
                        (session_id, actor.id, body.purpose, body.exploration_execution_policy, "active", 1, ts, ts))
            add_bindings(sql, actor, session_id, 1, body.bindings)
            details = sql.execute("SELECT space_config_json FROM principals WHERE id=?", (actor.id,)).fetchone()[0]
            path = f"{json.loads(details)['workspace_root']}/{ws_id}"
            root = workspace_path(ledger, {"workspace_root": path})
            root.mkdir(parents=True, exist_ok=True)
            git(root, "init", "-b", "main")
            git(root, "config", "user.name", "Argoism Workspace")
            git(root, "config", "user.email", "workspace@localhost.invalid")
            sql.execute("INSERT INTO workspaces VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (ws_id, session_id, actor.id, path, path, None, None, "clean", ts, ts))
            audit(sql, actor, "session_created", session_id, operation, {"workspace_id": ws_id})
            return {"session_id": session_id, "workspace_id": ws_id, "workspace_root": path, "revision": 1,
                    "exploration_execution_policy": body.exploration_execution_policy}
        return journal(sql, actor.id, "session.create", key, body.model_dump(mode="json"), create)


def rebind(ledger, header, key, session_id, body):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        session = session_for(sql, actor, session_id)
        def write(operation):
            if session["data_binding_revision"] != body.expected_revision:
                raise Problem(409, "VERSION_CONFLICT", "Session binding revision changed")
            rev = body.expected_revision + 1
            add_bindings(sql, actor, session_id, rev, body.bindings)
            sql.execute("UPDATE research_sessions SET data_binding_revision=?,updated_at=? WHERE id=?",
                        (rev, now(), session_id))
            audit(sql, actor, "session_rebound", session_id, operation, {"revision": rev})
            return {"session_id": session_id, "revision": rev}
        return journal(sql, actor.id, "session.bind", key, {"session_id": session_id, **body.model_dump(mode="json")}, write)


def create_delegate(ledger, header, key, session_id, body):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        session_for(sql, actor, session_id)
        issued = None
        def create(operation):
            nonlocal issued
            expires = expiry(body.expires_at)
            ts, principal, delegation = now(), uid(), uid()
            issued = secrets.token_urlsafe(32)
            sql.execute("INSERT INTO principals VALUES (?,?,?,?,?,?,?,?)",
                        (principal, actor.namespace, "delegate", "Session delegate", "active", None, None, ts))
            sql.execute("INSERT INTO delegations VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (delegation, principal, actor.id, session_id, token_digest(issued),
                         canonical(sorted(set(body.requested_scope))), ts, expires, None, ts))
            audit(sql, actor, "delegate_issued", delegation, operation, {"session_id": session_id})
            return {"delegation_id": delegation, "principal_id": principal, "expires_at": expires}
        result = journal(sql, actor.id, "delegate.create", key,
                         {"session_id": session_id, **body.model_dump(mode="json")}, create)
        return {**result, "delegate_token": issued} if issued else result


def list_sessions(ledger, header):
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        rows = sql.execute("""SELECT s.id AS session_id,w.id AS workspace_id,w.workspace_root,s.purpose,
                              s.exploration_execution_policy,s.data_binding_revision AS revision
                              FROM research_sessions s JOIN workspaces w ON w.id=(SELECT id FROM workspaces
                              WHERE session_id=s.id ORDER BY created_at,id LIMIT 1)
                              WHERE s.owner_id=? AND s.state='active' ORDER BY s.created_at DESC""", (actor.id,))
        sessions = []
        for row in rows:
            bindings = sql.execute("""SELECT dataset_id,snapshot_id FROM session_bindings
                                      WHERE session_id=? AND revision=? ORDER BY dataset_id""",
                                   (row["session_id"], row["revision"]))
            sessions.append({**dict(row), "bindings": [dict(binding) for binding in bindings]})
        return {"sessions": sessions}


def list_delegations(ledger, header, session_id):
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        session_for(sql, actor, session_id)
        rows = sql.execute("""SELECT id AS delegation_id,principal_id,scopes_json,expires_at,revoked_at
                              FROM delegations WHERE session_id=? ORDER BY created_at DESC""", (session_id,))
        at = now()
        return {"delegations": [
            {"delegation_id": row["delegation_id"], "principal_id": row["principal_id"],
             "requested_scope": json.loads(row["scopes_json"]), "expires_at": row["expires_at"],
             "revoked_at": row["revoked_at"], "active": not row["revoked_at"] and row["expires_at"] > at}
            for row in rows
        ]}


def normalize_filters(selector, manifest):
    result = {}
    for item in selector.key_filters:
        if item.field not in manifest.key_fields or item.field in result:
            raise invalid("Filters must name distinct key columns")
        values = item.value if isinstance(item.value, list) else [item.value]
        if ((item.operator == "eq" and (len(values) != 1 or isinstance(item.value, list)))
            or (item.operator == "in" and (not values or not isinstance(item.value, list)))
            or (item.operator == "between" and len(values) != 2)):
            raise invalid("Filter value does not match its operator")
        column = next(col for col in manifest.columns if col.physical_name == item.field)
        if column.physical_type == "integer":
            try:
                ordered = [int(value) for value in values]
            except ValueError:
                raise invalid("Expected integer filter values") from None
        else:
            ordered = [str(value) for value in values]
        if item.operator == "between" and ordered[0] > ordered[1]:
            raise invalid("Unexpected filter bounds")
        result[item.field] = (item.operator, ordered)
    return result


def includes(value, criterion):
    operation, values = criterion
    if isinstance(values[0], int):
        try:
            value = int(value)
        except ValueError:
            return False
    if operation == "between":
        return values[0] <= value <= values[1]
    return value in values


def filter_contains(outer, inner):
    if inner[0] != "between":
        return all(includes(value, outer) for value in inner[1])
    if outer[0] == "between":
        return all(includes(value, outer) for value in inner[1])
    return inner[1][0] == inner[1][1] and includes(inner[1][0], outer)


def validated_selector(selector, manifest):
    columns = set(selector.columns)
    if (not set(manifest.key_fields).issubset(columns) or len(columns) != len(selector.columns)
        or not columns.issubset(column.physical_name for column in manifest.columns)):
        raise invalid("Select valid unique columns including dataset keys")
    return normalize_filters(selector, manifest)


def create_grant(ledger, header, key, body):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        session = session_for(sql, actor, body.session_id)
        def create(operation):
            if body.purpose != session["purpose"] or body.selector.purpose != body.purpose or body.selector.destination != body.destination:
                raise invalid("Grant purpose and destination must match")
            if not active_binding(sql, session, body.snapshot_id):
                raise denied(404)
            from argoism.mixed_policy import grant_scope
            grant_scope(sql,actor,body.snapshot_id,body.principal_id,body.purpose,body.capability)
            if ledger.team and sql.execute("SELECT 1 FROM task_identities WHERE principal_id=?",
                                           (body.principal_id,)).fetchone():
                raise Problem(409,"TASK_SCOPE","Assign a new task to change team access")
            if actor.id != body.principal_id:
                member = sql.execute("""SELECT expires_at FROM delegations WHERE principal_id=? AND session_id=?
                                        AND revoked_at IS NULL AND expires_at>?""",
                                     (body.principal_id, body.session_id, now())).fetchone()
                if not member or expiry(body.expires_at) > member["expires_at"]:
                    raise denied()
            _, _, manifest = load_snapshot(sql, actor, body.snapshot_id)
            validated_selector(body.selector, manifest)
            grant_id, ts = uid(), now()
            sql.execute("INSERT INTO data_grants VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (grant_id, body.principal_id, body.session_id, body.snapshot_id, body.capability,
                         canonical(body.selector.model_dump(mode="json")), body.purpose, body.destination, 1,
                         ts, expiry(body.expires_at), None, "explicit_grant", ts, ts))
            audit(sql, actor, "grant_created", grant_id, operation, {"capability": body.capability})
            return {"grant_id": grant_id}
        return journal(sql, actor.id, "grant.create", key, body.model_dump(mode="json"), create)


def revoke(ledger, header, key, kind, identifier):
    table = {"delegation": "delegations", "grant": "data_grants"}[kind]
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        def change(operation):
            row = sql.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
            if not row:
                raise denied(404)
            session_for(sql, actor, row["session_id"])
            ts = row["revoked_at"] or now()
            sql.execute(f"UPDATE {table} SET revoked_at=? WHERE id=?", (ts, identifier))
            audit(sql, actor, f"{kind}_revoked", identifier, operation, {})
            return {"id": identifier, "revoked_at": ts}
        return journal(sql, actor.id, f"{kind}.revoke", key, {"id": identifier}, change)


def effective_grant(sql, actor, session_id, grant_id, snapshot_id, *capabilities):
    session = session_for(sql, actor, session_id)
    row = sql.execute("SELECT * FROM data_grants WHERE id=?", (grant_id,)).fetchone()
    at = now()
    if (not row or row["session_id"] != session_id or row["snapshot_id"] != snapshot_id
        or row["principal_id"] != actor.id or row["capability"] not in capabilities
        or row["revoked_at"] or not row["valid_from"] <= at < row["expires_at"]
        or not active_binding(sql, session, snapshot_id)):
        raise denied()
    from argoism.mixed_policy import grant_scope
    grant_scope(sql,actor,snapshot_id,actor.id,row["purpose"],row["capability"])
    return row


def materialize(ledger, sql, actor, body, grant, *, include_encoding=False):
    _, _, manifest = load_snapshot(sql, actor, body.snapshot_id)
    allowed = Selector.model_validate_json(grant["selector_json"])
    chosen = body.selector
    outer = validated_selector(allowed, manifest)
    inner = validated_selector(chosen, manifest)
    if (chosen.purpose != allowed.purpose or chosen.destination != allowed.destination
        or not set(chosen.columns).issubset(allowed.columns)
        or (chosen.limit is not None and allowed.limit is not None and chosen.limit > allowed.limit)
        or any(field in outer and not filter_contains(outer[field], criteria) for field, criteria in inner.items())):
        raise denied()
    backend = for_actor(ledger, sql, actor)
    limit = chosen.limit or allowed.limit
    if manifest.schema_version in (2,3):
        from argoism.format_views import format_view
        payload, count, encoding = format_view(backend, manifest, chosen.columns, (*outer.items(), *inner.items()),
                                               limit, grant["capability"])
        return (payload, count, manifest, encoding) if include_encoding else (payload, count, manifest)
    payload = backend.materialize_readonly(object_reference(manifest.files[0]))
    _, rows = read_csv(payload, manifest.key_fields)
    selected = {}
    for key, row in rows.items():
        if (all(includes(row[field], rule) for field, rule in outer.items())
            and all(includes(row[field], rule) for field, rule in inner.items())):
            selected[key] = {field: row[field] for field in chosen.columns}
            if limit and len(selected) >= limit:
                break
    value = encode_csv(chosen.columns, selected), len(selected), manifest
    return (*value, {}) if include_encoding else value


def prepare_input(ledger, header, key, body):
    with ledger.connection(write=True) as sql:
        actor = scoped(identity(sql, header), "data")
        grant = effective_grant(sql, actor, body.session_id, body.grant_id, body.snapshot_id, "download", "compute")
        _, _, manifest = load_snapshot(sql, actor, body.snapshot_id)
        if manifest.schema_version == 3 and body.mode == "formal":
            from argoism.research_lineage import verify_sources
            from argoism.runs import assert_authority
            assert_authority(sql, body.snapshot_id)
            verify_sources(ledger, sql, actor, manifest)
        def prepare(operation):
            payload, count, manifest, encoding = materialize(ledger, sql, actor, body, grant, include_encoding=True)
            reference = stable_id(actor.id, "input.prepare", key)
            if grant["capability"] == "download":
                atomic_write(ledger.root / "views" / (reference + ".csv"), payload)
            audit(sql, actor, "input_prepared", reference, operation, {"row_count": count, "view_hash": sha(payload)})
            return {"view_ref": reference, "scoped_view_ref": reference, "row_count": count, "view_hash": sha(payload),
                    "dictionary_hash": manifest.dictionary_hash, "snapshot_id": body.snapshot_id,
                    "session_id": body.session_id, "grant_id": body.grant_id, **encoding}
        result = journal(sql, actor.id, "input.prepare", key, body.model_dump(mode="json"), prepare)
        return {**result, "capability": grant["capability"]}


def read_view(ledger, header, reference):
    with ledger.connection() as sql:
        actor = scoped(identity(sql, header), "data")
        stored = sql.execute("""SELECT result_ref FROM operation_journal
                               WHERE operation_type='input.prepare' AND target_ref=? AND actor_id=?""",
                             (reference, actor.id)).fetchone()
        if not stored:
            raise denied(404)
        result = json.loads(stored[0])
        effective_grant(sql, actor, result["session_id"], result["grant_id"], result["snapshot_id"], "download")
        _, _, manifest = load_snapshot(sql, actor, result["snapshot_id"])
        if manifest.schema_version in (2,3):
            from argoism.datasets import verify_files
            verify_files(for_actor(ledger, sql, actor), manifest)
        try:
            payload = (ledger.root / "views" / (result["view_ref"] + ".csv")).read_bytes()
        except OSError:
            raise Problem(409, "STORAGE_INTEGRITY", "Input view is unavailable") from None
        if sha(payload) != result["view_hash"]:
            raise Problem(409, "STORAGE_INTEGRITY", "Invalid input view")
        return payload, result.get("media_type", "text/csv")


def find_workspace(sql, actor, workspace_id):
    row = sql.execute("SELECT * FROM workspaces WHERE id=?", (workspace_id,)).fetchone()
    if not row:
        raise denied(404)
    session_for(sql, actor, row["session_id"])
    if actor.kind!="owner" and row["registered_checkpoint_id"]:
        ensure_workspace_scope(sql,actor,row["registered_checkpoint_id"])
    return row


def ensure_workspace_scope(sql,actor,checkpoint):
    if actor.kind=="owner":
        return
    producer = sql.execute("""SELECT t.task_id FROM workspace_checkpoints c
               JOIN task_identities t ON c.created_by=t.principal_id WHERE c.id=?""",(checkpoint,)).fetchone()
    if producer and not sql.execute("SELECT 1 FROM task_identities WHERE principal_id=? AND task_id=?",
                                    (actor.id,producer[0])).fetchone():
        raise denied(404)


def workspace_state(ledger, sql, row):
    path = workspace_path(ledger, row)
    head = git(path, "rev-parse", "--verify", "HEAD", missing_ok=True)
    saved = sql.execute("SELECT commit_id FROM workspace_checkpoints WHERE id=?",
                        (row["registered_checkpoint_id"],)).fetchone()
    registered = saved[0] if saved else None
    state = "clean"
    if head != registered:
        ahead = head and (not registered or git(path, "merge-base", "--is-ancestor", registered, head, missing_ok=True) is not None)
        state = "manual_ahead" if ahead else "diverged"
    return {"workspace_id": row["id"], "observed_head": head, "pinned_checkpoint": row["registered_checkpoint_id"],
            "registered_commit": registered, "reconcile_state": state,
            "dirty": bool(git(path, "status", "--porcelain"))}


def workspace_status(ledger, header, workspace_id, key=None):
    with ledger.connection(write=key is not None) as sql:
        actor = scoped(identity(sql, header), "workspace")
        row = find_workspace(sql, actor, workspace_id)
        if key is None:
            return workspace_state(ledger, sql, row)
        owner(actor)
        def reconcile(operation):
            from argoism.checkpoints import validate_committed_files, workspace_files

            result = workspace_state(ledger, sql, row)
            root = workspace_path(ledger, row)
            head = result["observed_head"]
            if head:
                validate_committed_files(root, head)
                workspace_files(root, allow_empty=True)
                if git(root, "rev-parse", "--verify", "HEAD", missing_ok=True) != head:
                    raise Problem(409, "VERSION_CONFLICT", "Workspace HEAD changed during reconciliation")
            sql.execute("UPDATE workspaces SET observed_head=?,reconcile_state=?,updated_at=? WHERE id=?",
                        (result["observed_head"], result["reconcile_state"], now(), workspace_id))
            audit(sql, actor, "workspace_reconciled", workspace_id, operation, result)
            return result
        return journal(sql, actor.id, "workspace.reconcile", key, {"workspace_id": workspace_id}, reconcile)
