"""Human membership is separate from task credentials. Both delegate to the same A0 policy."""
import json
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import Field, field_validator

from argoism.access import active_binding, expiry, session_for, validated_selector
from argoism.access_contracts import Selector
from argoism.auth import Actor, identity, owner, token_digest
from argoism.contracts import StrictModel
from argoism.core import Problem, audit, canonical, denied, digest, journal, now, uid
from argoism.dataset_routes import Authorization, Key
from argoism.datasets import load_snapshot
from argoism.mixed_policy import grant_scope

router = APIRouter(prefix="/api/v1/team")
Role = Literal["researcher", "assistant", "reviewer"]
Label = Annotated[str, Field(min_length=1, max_length=240)]


class Invite(StrictModel):
    action: Literal["invite"]
    name: Label
    role: Role


class Manage(StrictModel):
    action: Literal["revoke", "role", "rotate", "cancel", "complete"]
    target: str
    role: Role | None = None


class Share(StrictModel):
    snapshot_id: str
    capability: Literal["describe", "compute", "download"]
    selector: Selector


class Assign(StrictModel):
    action: Literal["assign"]
    member: str
    session: str
    title: Label
    expires_at: str
    shares: list[Share] = Field(max_length=60)
    assistant_pr: bool = False
    programs: list[tuple[Literal["summary","correlation"],list[str]]] = Field(default_factory=list,max_length=30)
    results: Literal["member","admin"] = "member"

    @field_validator("programs",mode="before")
    @classmethod
    def normalize_pairs(cls,value):
        if not isinstance(value,list):return value
        return [tuple(p) if isinstance(p,list) else p for p in value]


def task_scope(raw):
    value = json.loads(raw)
    if isinstance(value,list):
        return value, False
    return value["shares"],value["assistant_pr"]


class Start(StrictModel):
    action: Literal["human", "agent"]
    task: str


class Submit(StrictModel):
    action: Literal["submit"]
    kind: Literal["change","script","run","access","handoff"]
    target: Label
    note: Label


class Decide(StrictModel):
    action: Literal["review"]
    submission: str
    bound_hash: str
    decision: Literal["approved","rejected"]
    reason: Label


Command = Annotated[Invite | Manage | Assign | Start | Submit | Decide, Field(discriminator="action")]


def login(sql, header):
    if header and header.startswith("Bearer "):
        row = sql.execute("""SELECT p.id,p.namespace_id,m.role FROM principals p JOIN members m ON p.id=m.id
             WHERE p.state='active' AND m.token_hash=?""", (token_digest(header[7:]),)).fetchone()
        if row:
            return Actor(row["id"],row["role"],row["namespace_id"])
    return identity(sql, header)


def member(sql, who):
    value = sql.execute("""SELECT m.role,p.display_name FROM principals p JOIN members m ON p.id=m.id
                           WHERE p.state='active' AND m.id=?""", (who,)).fetchone()
    if not value:
        raise denied(404)
    return value


def stop(sql, task, state):
    sql.execute("UPDATE assignments SET state=? WHERE id=?", (state,task))
    for row in sql.execute("SELECT principal_id FROM task_identities WHERE task_id=?", (task,)):
        for table in ("delegations","data_grants"):
            sql.execute(f"UPDATE {table} SET revoked_at=? WHERE principal_id=? AND revoked_at IS NULL", (now(),row[0]))
        sql.execute("UPDATE principals SET state='revoked' WHERE id=?", (row[0],))


def administer(sql, actor, cmd, issued):
    owner(actor)
    if isinstance(cmd, Invite):
        who = uid()
        sql.execute("INSERT INTO principals VALUES (?,?,?,?,?,?,?,?)",
                    (who,actor.namespace,"service",cmd.name,"active",None,None,now()))
        sql.execute("INSERT INTO members VALUES (?,?,?,?)",(who,cmd.role,token_digest(issued),now()))
        return {"member":who}
    if isinstance(cmd, Assign):
        role = member(sql,cmd.member)["role"]
        session = session_for(sql,actor,cmd.session)
        for share in cmd.shares:
            sid, selector = share.snapshot_id, share.selector
            if not active_binding(sql,session,sid) or selector.purpose != session["purpose"]:
                raise denied()
            grant_scope(sql,actor,sid,cmd.member,selector.purpose,share.capability)
            _,_,manifest = load_snapshot(sql,actor,sid)
            validated_selector(selector,manifest)
            if role == "reviewer" and share.capability == "compute":
                raise denied()
        if cmd.assistant_pr and role!="assistant":
            raise Problem(422,"INVALID_ROLE","Only assistant tasks use explicit PR permission")
        scope = cmd.model_dump()["shares"]
        if cmd.assistant_pr:
            scope = {"shares":scope,"assistant_pr":True}
        if cmd.programs:
            if len(cmd.shares)!=1 or cmd.assistant_pr or session["exploration_execution_policy"]!="auto_run_trusted_a0":
                raise denied()
            share=cmd.shares[0]
            if share.capability!="compute" or not share.selector.destination.startswith("node:"):
                raise denied()
            for method,fields in cmd.programs:
                if (len(set(fields))!=len(fields) or not set(fields)<=set(share.selector.columns)
                        or len(fields)!=(1 if method=="summary" else 2)):raise denied()
            scope={"shares":scope,"assistant_pr":False,"research":{"programs":cmd.programs,"results":cmd.results}}
        elif cmd.results!="member":
            raise denied()
        task = uid()
        sql.execute("INSERT INTO assignments VALUES (?,?,?,?,?,?,?,?)",
                    (task,cmd.member,cmd.session,cmd.title,"open",canonical(scope),
                     expiry(cmd.expires_at),now()))
        return {"task":task}
    if cmd.action in ("cancel","complete"):
        row = sql.execute("SELECT * FROM assignments WHERE id=?",(cmd.target,)).fetchone()
        if not row or row["state"] not in ("open","submitted"):
            raise denied(404)
        if cmd.action == "complete" and not sql.execute("""SELECT 1 FROM submissions s JOIN opinions o
           ON s.id=o.submission_id WHERE s.task_id=? AND o.decision='approved'""",(cmd.target,)).fetchone():
            raise Problem(409,"REVIEW_REQUIRED","Review the submitted work first")
        stop(sql,cmd.target,"completed" if cmd.action == "complete" else "cancelled")
        return {"task":cmd.target}
    member(sql,cmd.target)
    if cmd.action == "role" and not cmd.role:
        raise Problem(422,"ROLE_REQUIRED","Choose a role")
    for row in sql.execute("SELECT id FROM assignments WHERE member_id=? AND state IN ('open','submitted')",(cmd.target,)):
        stop(sql,row[0],"cancelled")
    if cmd.action == "role":
        sql.execute("UPDATE members SET role=? WHERE id=?", (cmd.role,cmd.target))
    elif cmd.action == "rotate":
        sql.execute("UPDATE members SET token_hash=? WHERE id=?", (token_digest(issued),cmd.target))
    else:
        sql.execute("UPDATE principals SET state='revoked' WHERE id=?", (cmd.target,))
    return {"member":cmd.target}


def issue(sql, actor, cmd, issued):
    member(sql,actor.id)
    task = sql.execute("""SELECT a.*,s.owner_id,s.purpose FROM assignments a
       JOIN research_sessions s ON a.session_id=s.id AND s.state='active'
       WHERE a.member_id=? AND a.id=? AND a.expires_at>? AND a.state IN ('open','submitted')""",
       (actor.id,cmd.task,now())).fetchone()
    if not task or (actor.kind=="reviewer" and cmd.action=="agent"):
        raise denied()
    session, principal, ts = task["session_id"],uid(),now()
    scopes = ["catalog","data"]
    if actor.kind != "reviewer":
        scopes += ["run","workspace"]
    shares,assistant_pr = task_scope(task["scope_json"])
    if actor.kind == "researcher" or (actor.kind=="assistant" and assistant_pr):
        scopes.append("change")
    sql.execute("INSERT INTO principals VALUES (?,?,?,?,?,?,?,?)",
                (principal,actor.namespace,"delegate",cmd.action,"active",None,None,ts))
    sql.execute("INSERT INTO task_identities VALUES (?,?,?,?)",(principal,cmd.task,cmd.action,ts))
    sql.execute("INSERT INTO delegations VALUES (?,?,?,?,?,?,?,?,?,?)",
                (uid(),principal,task["owner_id"],session,token_digest(issued),canonical(scopes),
                 ts,task["expires_at"],None,ts))
    grants = []
    for share in shares:
        if not active_binding(sql,sql.execute("SELECT * FROM research_sessions WHERE id=?",(session,)).fetchone(),
                              share["snapshot_id"]):
            raise Problem(409,"STALE_TASK","Update the task after rebinding")
        identifier = uid()
        sql.execute("INSERT INTO data_grants VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (identifier,principal,session,share["snapshot_id"],share["capability"],
                     canonical(share["selector"]),task["purpose"],share["selector"]["destination"],1,ts,
                     task["expires_at"],None,"explicit_grant",ts,ts))
        grants.append({"grant_id":identifier,**share})
    return {"principal_id":principal,"session":session,"task":cmd.task,"grants":grants,"kind":cmd.action}


def task_for(sql, principal):
    return sql.execute("""SELECT a.*,t.kind FROM task_identities t JOIN assignments a ON t.task_id=a.id
         WHERE t.principal_id=?""",(principal,)).fetchone()


def inspect_work(sql, kind, target):
    if kind in ("change","script"):
        script = kind=="script"
        table = "research_candidates" if script else "change_revisions"
        row = sql.execute(f"SELECT * FROM {table} WHERE id=?", (target,)).fetchone()
        if not row or row["state"]!="validated":
            raise denied(404)
        if script:
            preview = json.loads(row["preview_json"])
            return row["creator_id"],preview["bound_hash"],{"report":preview["report"],"recipe":json.loads(row["request_json"])["recipe"]}
        return row["creator_id"],row["validation_ref"],json.loads(row["diff_ref"])
    if kind=="run":
        row = sql.execute("""SELECT r.requester_id,r.mode,a.receipt_hash,a.technical_status FROM runs r
                              JOIN acceptance_receipts a ON r.id=a.run_id WHERE r.id=?""",(target,)).fetchone()
        if not row:
            raise denied(404)
        return row[0],row["receipt_hash"],dict(row)
    if kind=="handoff":
        row = sql.execute("SELECT * FROM workspace_checkpoints WHERE id=?",(target,)).fetchone()
        if not row:
            raise denied(404)
        return row["created_by"],digest(dict(row)),dict(row)
    return None,digest(target),{"requested":target}


def submit(sql, actor, cmd):
    task = task_for(sql,actor.id)
    if not task or member(sql,task["member_id"])["role"]=="reviewer":
        raise denied()
    author,bound,_ = inspect_work(sql,cmd.kind,cmd.target)
    if author and actor.id!=author:
        raise denied()
    identifier = uid()
    prior = sql.execute("SELECT id FROM submissions WHERE task_id=? AND kind=? AND target=? AND bound_hash=?",
                        (task["id"],cmd.kind,cmd.target,bound)).fetchone()
    if prior:
        return {"submission":prior[0],"bound_hash":bound}
    sql.execute("INSERT INTO submissions VALUES (?,?,?,?,?,?,?,?)",
                (identifier,task["id"],actor.id,cmd.kind,cmd.target,bound,cmd.note,now()))
    sql.execute("UPDATE assignments SET state='submitted' WHERE id=?",(task["id"],))
    return {"submission":identifier,"bound_hash":bound}


def reviewable(sql, actor, item):
    if actor.kind=="owner":
        return True
    if actor.kind!="reviewer" or item["member_id"]==actor.id or item["kind"]=="access":
        return False
    # A reviewer must hold a matching, active task with the same or wider explicit shares.
    shares,_ = task_scope(item["scope_json"])
    need = {canonical({**s,"capability":"download"}) for s in shares}
    if not need:
        return False
    return any(need <= {canonical(s) for s in task_scope(r[0])[0]} for r in sql.execute(
        """SELECT scope_json FROM assignments WHERE member_id=? AND session_id=? AND expires_at>?
           AND state IN ('open','submitted')""",(actor.id,item["session_id"],now())))


WORK = """SELECT s.*,a.member_id,a.scope_json,a.session_id,a.state,a.expires_at,o.decision,o.reason
          FROM submissions s JOIN assignments a ON a.id=s.task_id
          LEFT JOIN opinions o ON s.id=o.submission_id"""


def decide(sql, actor, cmd):
    item = sql.execute(WORK+" WHERE s.id=?",(cmd.submission,)).fetchone()
    if not item or not reviewable(sql,actor,item):
        raise denied(404)
    if item["decision"] or item["state"]!="submitted" or item["expires_at"]<=now():
        raise Problem(409,"REVIEW_CLOSED","Submission already decided or closed")
    _,bound,_ = inspect_work(sql,item["kind"],item["target"])
    if bound!=cmd.bound_hash or bound!=item["bound_hash"]:
        raise Problem(409,"PREVIEW_MISMATCH","Review the latest preview")
    sql.execute("INSERT INTO opinions VALUES (?,?,?,?,?,?)",
                (uid(),cmd.submission,actor.id,cmd.decision,cmd.reason,now()))
    return {"submission":cmd.submission,"decision":cmd.decision}


def require_review(sql, creator, target, bound):
    task = task_for(sql,creator)
    if not task:
        return
    if task["state"]!="submitted" or task["expires_at"]<=now():
        raise Problem(409,"REVIEW_REQUIRED","An active submitted task is required")
    for entry in task_scope(task["scope_json"])[0]:
        if not sql.execute("""SELECT 1 FROM data_grants g JOIN session_bindings b
                ON b.snapshot_id=g.snapshot_id AND b.session_id=g.session_id
                JOIN research_sessions r ON r.id=b.session_id AND r.data_binding_revision=b.revision
                WHERE g.principal_id=? AND g.snapshot_id=? AND g.capability=? AND g.revoked_at IS NULL
                AND g.expires_at>? AND r.state='active'""",(creator,entry["snapshot_id"],entry["capability"],now())).fetchone():
            raise denied()
    if not sql.execute("""SELECT 1 FROM submissions s JOIN opinions o ON s.id=o.submission_id
          JOIN assignments a ON a.id=s.task_id JOIN delegations d ON d.principal_id=s.author
          WHERE s.author=? AND s.target=? AND s.bound_hash=? AND o.decision='approved'
          AND d.revoked_at IS NULL AND d.expires_at>? AND a.state='submitted'""",
          (creator,target,bound,now())).fetchone():
        raise Problem(409,"REVIEW_REQUIRED","A human must review this exact submission before publication")


@router.post("")
def command(request: Request, body: Command, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    if not ledger.team:
        raise denied(404)
    with ledger.connection(write=True) as sql:
        actor = login(sql,authorization)
        token = None

        def apply(operation):
            nonlocal token
            if body.action in ("human","agent","invite","rotate"):
                token = secrets.token_urlsafe(32)
            if isinstance(body,Start):
                result = issue(sql,actor,body,token)
            elif isinstance(body,Submit):
                result = submit(sql,actor,body)
            elif isinstance(body,Decide):
                result = decide(sql,actor,body)
            else:
                result = administer(sql,actor,body,token)
            target = next(iter(result.values()))
            audit(sql,actor,"team_"+body.action,target,operation,{"request_hash":digest(body.model_dump())})
            return result
        result = journal(sql,actor.id,"team."+body.action,key,body.model_dump(),apply)
        return {**result,"token":token} if token else result


@router.get("")
def board(request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    if not ledger.team:
        raise denied(404)
    with ledger.connection() as sql:
        actor = login(sql,authorization)
        assignment = task_for(sql,actor.id)
        if actor.kind=="delegate" and not assignment:
            raise denied()
        boss = actor.kind=="owner"
        tasks = [dict(r) for r in sql.execute("""SELECT a.*,s.purpose,w.id workspace_id FROM assignments a
                 JOIN research_sessions s ON s.id=a.session_id JOIN workspaces w ON w.id=(SELECT id FROM workspaces WHERE session_id=s.id ORDER BY created_at,id LIMIT 1)
                 ORDER BY a.created_at""") if boss or r["member_id"]==actor.id or (assignment and r["id"]==assignment["id"])]
        for task in tasks:
            from .team63 import rule
            task["research"]=rule(task)
            task["shares"],task["assistant_pr"] = task_scope(task.pop("scope_json"))
        result = {"role":assignment["kind"] if assignment else actor.kind,"actor":actor.id,"tasks":tasks,"work":[]}
        if boss:
            result["requests"]=[json.loads(row[0]) for row in sql.execute(
                "SELECT result_ref FROM operation_journal WHERE operation_type='team.scope_request' AND result_ref IS NOT NULL")]
        for r in sql.execute(WORK+" ORDER BY s.created_at"):
            can_review = reviewable(sql,actor,r)
            if not can_review and r["member_id"]!=actor.id and r["author"]!=actor.id:
                continue
            item = dict(r)
            item.pop("scope_json")
            if can_review and not r["decision"] and r["state"]=="submitted":
                try:
                    item["preview"] = inspect_work(sql,r["kind"],r["target"])[2]
                except Problem:
                    item["stale"] = True
            result["work"].append(item)
        if boss:
            result["members"] = [dict(r) for r in sql.execute("""SELECT p.id,p.display_name,p.state,m.role
                    FROM principals p JOIN members m ON p.id=m.id ORDER BY m.created_at""")]
            result["sync_pending"] = sql.execute("SELECT count(*) FROM sync_outbox WHERE delivered_at IS NULL").fetchone()[0]
            result["audit"] = [dict(r) for r in sql.execute("""SELECT e.event_type,e.actor_id,a.member_id,t.kind,
                    e.target_ref,e.created_at FROM audit_events e LEFT JOIN task_identities t ON t.principal_id=e.actor_id
                    LEFT JOIN assignments a ON a.id=t.task_id ORDER BY e.created_at DESC LIMIT 50""")]
        return result


@router.get("/mine")
def mine(request: Request, authorization: Authorization=None):
    from argoism.run_contracts import environment
    ledger = request.app.state.ledger
    if not ledger.team:
        raise denied(404)
    with ledger.connection() as sql:
        actor = identity(sql,authorization)
        task = task_for(sql,actor.id)
        if not task:
            raise denied()
        def rows(query,*params):
            return [dict(r) for r in sql.execute(query,params)]
        return {
            "environment":environment(),
            "grants":rows("""SELECT g.id,g.snapshot_id,g.capability,g.purpose,g.destination,g.expires_at,
                         g.selector_json,d.dataset_id,d.version,d.dictionary_hash FROM data_grants g
                         JOIN dataset_snapshots d ON d.id=g.snapshot_id JOIN session_bindings b ON b.snapshot_id=d.id
                         AND b.session_id=g.session_id JOIN research_sessions s ON b.session_id=s.id
                         AND s.data_binding_revision=b.revision WHERE g.principal_id=? AND g.revoked_at IS NULL
                         AND g.expires_at>?""",actor.id,now()),
            "checkpoints":rows("""SELECT id,commit_id,code_bundle_sha256,data_lock_hash,created_at
                               FROM workspace_checkpoints WHERE created_by=? ORDER BY created_at""",actor.id),
            "runs":rows("SELECT id,state,mode,created_at FROM runs WHERE requester_id=? ORDER BY created_at",actor.id),
            "changes":rows("""SELECT id,kind,state,base_snapshot_id,validation_ref FROM change_revisions WHERE creator_id=?
                           UNION ALL SELECT id,'script',state,base_snapshot_id,NULL FROM research_candidates
                           WHERE creator_id=?""",actor.id,actor.id),
            "operations":rows("""SELECT operation_type,idempotency_key,state,target_ref,created_at
                           FROM operation_journal WHERE actor_id=? ORDER BY created_at DESC LIMIT 100""",actor.id)
        }


class Bundle(StrictModel):
    files: dict[str,str] = Field(min_length=1,max_length=32)


@router.post("/checkpoints")
def submit_code(request: Request, body: Bundle, key: Key, authorization: Authorization=None):
    """Freeze checked Python files without giving collaborators access to the Node filesystem."""
    from pathlib import Path
    from argoism.access import scoped, workspace_path
    from argoism.checkpoints import store_checkpoint, workspace_files, allowed_workspace_file, workspace_source
    from argoism.handoff import checkout
    from argoism.run_contracts import environment
    ledger = request.app.state.ledger
    if not ledger.team:
        raise denied(404)
    with ledger.connection(write=True) as sql:
        actor = scoped(identity(sql,authorization),"workspace")
        assignment = task_for(sql,actor.id)
        if not assignment:
            raise denied()
        session = session_for(sql,actor,assignment["session_id"])
        checked = {}
        for name,text in body.files.items():
            data = text.encode("utf-8")
            allowed_workspace_file(name,len(data))
            checked[name] = workspace_source(data)
        if len({key.casefold() for key in checked})!=len(checked):
            raise Problem(422,"DUPLICATE_FILE","Use distinct Python file names")

        def freeze(operation):
            wid = uid()
            source = sql.execute("SELECT workspace_root FROM workspaces WHERE session_id=? ORDER BY created_at LIMIT 1",
                                 (session["id"],)).fetchone()
            relative = (Path(source[0]).parent / wid).as_posix()
            root = workspace_path(ledger,{"workspace_root":relative})
            head = checkout(root,checked)
            if workspace_files(root)!=checked:
                raise Problem(409,"WORKSPACE_CHANGED","Workspace changed during upload")
            sql.execute("INSERT INTO workspaces VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (wid,session["id"],session["owner_id"],relative,relative,None,head,"clean",now(),now()))
            frozen = store_checkpoint(ledger,sql,actor,{"id":wid},session,head,checked,operation)
            sql.execute("UPDATE workspaces SET registered_checkpoint_id=? WHERE id=?",(frozen["checkpoint_id"],wid))
            return {**frozen,"workspace_id":wid,"environment_lock":environment()}
        return journal(sql,actor.id,"team.checkpoint",key,body.model_dump(),freeze)
