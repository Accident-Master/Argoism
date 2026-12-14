"""Read frozen checkpoints and restore into an independent workspace."""
from pathlib import Path
import difflib
from fastapi import APIRouter, Request

from argoism.access import git, session_for, workspace_path
from argoism.auth import identity, owner
from argoism.checkpoints import allowed_workspace_file, read_bundle, workspace_source, store_checkpoint
from argoism.core import Problem, audit, denied, journal, now, relative_path, stable_id
from argoism.dataset_routes import Authorization, Key
from argoism.storage import atomic_write

router = APIRouter(prefix="/api/v1/checkpoints")


def checkout(root, files):
    root.mkdir(parents=True,exist_ok=True)
    if any(root.iterdir()):
        raise Problem(409,"WORKSPACE_EXISTS","Choose a new workspace")
    git(root,"init","-b","main")
    git(root,"config","user.name","Argoism Workspace")
    git(root,"config","user.email","workspace@localhost.invalid")
    for name, text in files.items():
        path = relative_path(name)
        data = text.encode("utf8")
        allowed_workspace_file(name,len(data))
        workspace_source(data)
        atomic_write(root/path,data,replace=False)
    if files:
        git(root,"add","--",*files)
        git(root,"-c","commit.gpgsign=false","-c","core.hooksPath=.git/argoism-disabled-hooks",
            "commit","-m","Restore frozen research code")
        return git(root,"rev-parse","HEAD")


def frozen(ledger, sql, actor, identifier):
    row = sql.execute("""SELECT c.*,w.session_id,w.workspace_root FROM workspace_checkpoints c
                          JOIN workspaces w ON c.workspace_id=w.id WHERE c.id=?""",(identifier,)).fetchone()
    if not row:
        raise denied(404)
    session_for(sql,actor,row["session_id"])
    return row,read_bundle(ledger,sql,actor,row)


@router.get("/{first}/compare/{second}")
def compare(request: Request, first: str, second: str, authorization: Authorization=None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        actor = owner(identity(sql,authorization))
        a,left = frozen(ledger,sql,actor,first)
        b,right = frozen(ledger,sql,actor,second)
        return {"lock_changed":a["data_lock_hash"]!=b["data_lock_hash"],
                "files":{name:list(difflib.unified_diff(left.get(name,"").splitlines(),right.get(name,"").splitlines(),
                          lineterm="")) for name in sorted(set(left)|set(right)) if left.get(name)!=right.get(name)}}


@router.post("/{identifier}/restore")
def restore(request: Request, identifier: str, key: Key, authorization: Authorization=None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql,authorization))
        row,files = frozen(ledger,sql,actor,identifier)
        session = session_for(sql,actor,row["session_id"])

        def apply(op):
            # A crash before SQL commit may leave an orphan, never an overwritten workspace.
            wid = stable_id(actor.id,identifier,op)
            path = (Path(row["workspace_root"]).parent / wid).as_posix()
            head = checkout(workspace_path(ledger,{"workspace_root":path}),files)
            sql.execute("INSERT INTO workspaces VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (wid,session["id"],actor.id,path,path,None,head,"clean",now(),now()))
            new = store_checkpoint(ledger,sql,actor,{"id":wid},session,head,files,op)
            sql.execute("UPDATE workspaces SET registered_checkpoint_id=? WHERE id=?", (new["checkpoint_id"],wid))
            audit(sql,actor,"workspace_restored",wid,op,{"from":identifier})
            return {**new,"workspace_id":wid,"workspace_root":path,"original_lock":row["data_lock_hash"]}
        return journal(sql,actor.id,"checkpoint.restore",key,{"id":identifier},apply)
