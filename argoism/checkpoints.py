from argoism import python_profile
import json
import os
from pathlib import Path

from argoism.access import find_workspace, git, scoped, session_for, workspace_path
from argoism.auth import identity
from argoism.core import Problem, audit, canonical, digest, journal, now, relative_path, uid
from argoism.datasets import authority_file, for_actor, register_object
from argoism.run_contracts import environment
from argoism.storage import ObjectRef

def unsafe():
    return Problem(422, "SCRIPT_NOT_ALLOWED", "The script exceeds the P-Public Python analysis profile")


def validate_script(source):
    try:
        python_profile.validate_script(source)
    except ValueError:
        raise unsafe() from None


def binding_hash(sql, session):
    entries = sql.execute("""SELECT dataset_id,snapshot_id FROM session_bindings WHERE session_id=? AND revision=?
                              ORDER BY dataset_id""",
                          (session["id"], session["data_binding_revision"]))
    return digest([[row[0], row[1]] for row in entries])


def allowed_workspace_file(relative, size):
    path = relative_path(relative)
    if path.suffix != ".py" or size > 64000 or ".git" in {part.casefold() for part in path.parts}:
        raise unsafe()


def workspace_source(data):
    try:
        content = data.decode("utf-8")
    except UnicodeError:
        raise unsafe() from None
    validate_script(content)
    return content.replace("\r\n", "\n")


def validate_committed_files(root, commit):
    entries = git(root, "ls-tree", "-rlz", "--full-tree", commit, raw=True).split(b"\0")[:-1]
    if not 1 <= len(entries) <= 32:
        raise unsafe()
    for entry in entries:
        try:
            metadata, path = entry.decode("utf-8").split("\t", 1)
            mode, kind, blob, size = metadata.split()
        except ValueError:
            raise unsafe() from None
        if mode not in {"100644", "100755"} or kind != "blob":
            raise unsafe()
        allowed_workspace_file(path, int(size))
        workspace_source(git(root, "cat-file", "blob", blob, raw=True))


def workspace_files(root, *, allow_empty=False):
    files = {}
    for directory, dirs, names in os.walk(root, followlinks=False):
        if Path(directory) == root:
            dirs[:] = [name for name in dirs if name != ".git"]
        for name in dirs + names:
            path = Path(directory) / name
            if path.is_symlink() or path.is_junction():
                raise unsafe()
        for name in sorted(names):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if len(files) >= 32 or not path.is_file():
                raise unsafe()
            allowed_workspace_file(relative, path.stat().st_size)
            files[relative] = workspace_source(path.read_bytes())
    if not files and not allow_empty:
        raise unsafe()
    return files


def store_checkpoint(ledger, sql, actor, row, session, head, files, operation):
    backend = for_actor(ledger, sql, actor)
    stored = authority_file(actor, "code.json", backend.seal(canonical(files).encode("utf-8")))
    register_object(sql, actor, stored)
    identifier, lock, ts = uid(), binding_hash(sql, session), now()
    sql.execute("INSERT INTO workspace_checkpoints VALUES (?,?,?,?,?,?,?,?)",
                (identifier, row["id"], head, stored.sha256, stored.object_id, lock, actor.id, ts))
    audit(sql, actor, "workspace_checkpointed", identifier, operation, {"code_bundle_hash": stored.sha256})
    return {"checkpoint_id": identifier, "commit_id": head, "code_bundle_hash": stored.sha256,
            "data_lock_hash": lock}


def checkpoint(ledger, header, key, body):
    with ledger.connection(write=True) as sql:
        actor = scoped(identity(sql, header), "workspace")
        row = find_workspace(sql, actor, body.workspace_id)
        session = session_for(sql, actor, row["session_id"])
        def freeze(operation):
            root = workspace_path(ledger, row)
            head = git(root, "rev-parse", "--verify", "HEAD", missing_ok=True)
            if body.expected_head and body.expected_head != head:
                raise Problem(409, "VERSION_CONFLICT", "Workspace HEAD changed")
            files = workspace_files(root)
            if git(root, "-c", "core.quotepath=false", "diff", "--cached", "--name-only"):
                raise Problem(409, "GIT_STAGED_CHANGES", "Commit pending staged changes before checkpointing")
            if git(root, "status", "--porcelain"):
                git(root, "add", "--", *files)
                if git(root, "diff", "--cached", "--name-only"):
                    git(root, "-c", "commit.gpgsign=false", "-c", "core.hooksPath=.git/argoism-disabled-hooks",
                        "commit", "-m", "Freeze Argoism analysis")
                head = git(root, "rev-parse", "HEAD")
            if not head or git(root, "status", "--porcelain") or files != workspace_files(root):
                raise Problem(409, "VERSION_CONFLICT", "Workspace changed during checkpoint")
            validate_committed_files(root, head)
            frozen = store_checkpoint(ledger, sql, actor, row, session, head, files, operation)
            sql.execute("""UPDATE workspaces SET registered_checkpoint_id=?,observed_head=?,reconcile_state='clean',
                            updated_at=? WHERE id=?""", (frozen["checkpoint_id"], head, now(), row["id"]))
            return frozen
        result = journal(sql, actor.id, "checkpoint.create", key, body.model_dump(mode="json"), freeze)
        return {**result, "environment_lock": environment()}


def checkpoint_for(sql, session, identifier):
    row = sql.execute("""SELECT c.* FROM workspace_checkpoints c JOIN workspaces w ON w.id=c.workspace_id
                         WHERE c.id=? AND w.session_id=?""", (identifier, session["id"])).fetchone()
    if not row:
        from argoism.core import denied
        raise denied(404)
    return row


def read_bundle(ledger, sql, actor, row):
    obj = sql.execute("SELECT * FROM storage_objects WHERE id=?", (row["code_bundle_ref"],)).fetchone()
    if not obj or obj["sha256"] != row["code_bundle_sha256"] or obj["security_domain"] != actor.namespace:
        raise Problem(409, "STORAGE_INTEGRITY", "Invalid checkpoint reference")
    backend = for_actor(ledger, sql, actor)
    return json.loads(backend.materialize_readonly(ObjectRef(obj["sha256"], obj["size_bytes"])))
