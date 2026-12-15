"""Explicit import from a read-only personal SQLite database to a new team schema."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile

from argoism.auth import Actor, local_token, token_digest
from argoism.core import Ledger, Problem, audit, canonical, digest, now, relative_path, uid
from argoism.handoff import checkout
from argoism.mixed_records import Records, unpack
from argoism.portable import TABLES, insert
from argoism.postgres import configure
from argoism.storage import DvcBackend, ObjectRef, corrupt


def require(ok, message):
    if not ok:
        raise Problem(409,"SELECTION_INCOMPLETE",message)


def collect(db, selection):
    if not selection or set(selection)-{"datasets","sessions","records"}:
        raise ValueError("Select datasets, sessions and/or records by ID")
    rows = {}

    def pick(table, column, values, *, exact=False):
        values = set(values)
        rows[table] = [dict(r) for r in db.execute(f"SELECT * FROM {table}") if r[column] in values]
        if exact:
            require({r[column] for r in rows[table]}==values,"Unknown IDs in "+table)
        return rows[table]

    def ids(table, column="id"):
        return {r[column] for r in rows[table] if r[column] is not None}

    datasets = set(selection.get("datasets",[]))
    sessions = set(selection.get("sessions",[]))
    records = set(selection.get("records",[]))
    require(datasets or sessions or records,"Nothing selected")
    for d in pick("datasets","id",datasets,exact=True):
        require(d["access_tier"]=="A0" and d["lifecycle_state"]=="active","Only active A0 assets")
    for table in ("dataset_snapshots","dataset_heads","variable_revisions","snapshot_columns","catalog_search_index"):
        pick(table,"dataset_id",datasets)
    snapshots = ids("dataset_snapshots")
    rows["dataset_snapshots"].sort(key=lambda r:r["version"])
    for r in rows["dataset_snapshots"]:
        manifest = json.loads(r["manifest_json"])
        require(digest(manifest)==r["manifest_hash"],"Manifest hash mismatch")
        for ref in manifest.get("input_snapshot_refs",[]):
            require(ref["snapshot_id"] in snapshots,"Select upstream dataset "+ref["dataset_id"])
    for table in ("lineage_edges","snapshot_files","research_structures","mixed_outputs"):
        pick(table,"snapshot_id",snapshots)
    require(ids("lineage_edges","source_snapshot_id")<=snapshots,"Missing source columns")
    pick("change_revisions","id",ids("dataset_snapshots","created_from_revision"),exact=True)
    pick("review_decisions","change_revision_id",ids("change_revisions"))
    pick("research_candidates","published_snapshot_id",snapshots)
    pick("research_sessions","id",sessions,exact=True)
    for table in ("session_bindings","workspaces","runs"):
        pick(table,"session_id",sessions)
    require(ids("session_bindings","snapshot_id")<=snapshots,"Select all datasets bound to selected workspaces")
    require(not ids("runs","state")-{"succeeded","failed","cancelled","blocked"},"Finish active work first")
    pick("workspace_checkpoints","workspace_id",ids("workspaces"))
    for table in ("run_inputs","run_artifacts","acceptance_receipts"):
        pick(table,"run_id",ids("runs"))
    require(ids("run_inputs","snapshot_id")<=snapshots,"Missing run sources")
    pick("data_grants","id",ids("run_inputs","grant_id"),exact=True)
    for grant in rows["data_grants"]:
        grant["revoked_at"] = grant["revoked_at"] or grant["created_at"]
    pick("mixed_records","id",records,exact=True)
    rows["mixed_records"].sort(key=lambda r:(r["created_at"],r["version"]))
    require(ids("mixed_outputs","approval_id")<=records,"Explicitly select related qualitative records")
    known = {r[0] for r in db.execute("SELECT id FROM mixed_records")}
    objects = ids("snapshot_files","object_id") | ids("run_artifacts","object_id") | ids("workspace_checkpoints","code_bundle_ref")
    for record in rows["mixed_records"]:
        require(not record["kind"].startswith("v1_"),"V1 study projects are personal only")
        body = unpack(record)["body"]
        require(not any(i in record["body"] for i in known-records) and
                (not record["previous"] or record["previous"] in records),"Select all referenced qualitative records")
        if record["kind"]=="material":
            objects.add(body["object_id"])
        if record["kind"]=="case":
            require(body["policy"]=="J1","Non-shared materials cannot be transferred")
    pick("storage_objects","id",objects,exact=True)
    boss = dict(db.execute("SELECT * FROM principals WHERE kind='owner'").fetchone())
    people = {boss["id"]}
    for table, fields in (("change_revisions",["creator_id"]),("review_decisions",["reviewer_id"]),
             ("workspace_checkpoints",["created_by"]),("runs",["requester_id"]),("data_grants",["principal_id"]),
             ("acceptance_receipts",["decided_by"]),("mixed_records",["actor_id"])):
        for field in fields:
            people |= ids(table,field)
    pick("principals","id",people,exact=True)
    for p in rows["principals"]:
        p.update(owner_token_digest=None,display_name="Team owner" if p["kind"]=="owner" else "Archived contributor",
                 space_config_json=None,state="active" if p["kind"]=="owner" else "revoked")
    summary = {"datasets":[{"id":r["id"],"name":r["name"]} for r in rows["datasets"]],
               "sessions":sorted(sessions),"records":sorted(records),"counts":{t:len(v) for t,v in rows.items() if v},
               "bytes":sum(r["size_bytes"] for r in rows["storage_objects"]),
               "active_imported_grants":0,"selection_hash":digest(rows)}
    return rows,boss,summary


def transfer(source, destination, selection, confirm=None):
    source,destination = Path(source).resolve(),Path(destination).resolve()
    require(not (source/"team.schema").exists() and not destination.is_relative_to(source)
            and not destination.exists(),"Use an independent, new destination")
    with closing(sqlite3.connect((source/"argoism.sqlite").as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        rows,boss,summary = collect(db,selection)
    if not confirm:
        return summary
    require(confirm==summary["selection_hash"],"Selection changed. Preview again")
    destination.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        root = Path(temp)/"instance"
        configure(root)
        ledger = Ledger(root)
        ledger.migrate()
        actor = Actor(boss["id"],"owner",boss["namespace_id"])
        config = json.loads(boss["space_config_json"])
        for p in rows["principals"]:
            if p["id"]==actor.id:
                p.update(owner_token_digest=token_digest(local_token(root)),space_config_json=canonical(
                    dict(space_name="Team",data_root="data",workspace_root="workspaces",profile="P-Public")))
        old = DvcBackend(source/relative_path(config["data_root"]),actor.namespace,"standard")
        new = DvcBackend(root/"data",actor.namespace,"standard")
        for obj in rows["storage_objects"]:
            ref = ObjectRef(obj["sha256"],obj["size_bytes"])
            if obj["security_domain"]!=actor.namespace or obj["retention_domain"]!="standard" or new.seal(
                    old.materialize_readonly(ref))!=ref:
                raise corrupt()
        checkpoints = {r["id"]:r for r in rows["workspace_checkpoints"]}
        objects = {r["id"]:r for r in rows["storage_objects"]}
        for w in rows["workspaces"]:
            folder = "workspaces/"+w["id"]
            saved = checkpoints.get(w["registered_checkpoint_id"])
            files = {}
            if saved:
                obj = objects[saved["code_bundle_ref"]]
                files = json.loads(new.materialize_readonly(ObjectRef(saved["code_bundle_sha256"],obj["size_bytes"])))
            head = checkout(root/relative_path(folder),files)
            w.update(workspace_root=folder,repo_ref=folder,observed_head=head,reconcile_state="diverged" if saved else "clean")
        with ledger.connection(write=True) as sql:
            sql.execute("SET CONSTRAINTS ALL DEFERRED")
            for table in TABLES:
                if table in rows:
                    insert(sql,table,rows[table])
            store = Records(sql,actor)
            for plan in store.history("plan"):
                if not store.latest("revoke",plan["id"]):
                    store.append("revoke",dict(plan=plan["id"],reason="New team requires new approvals"),plan["id"])
            audit(sql,actor,"personal_selection_imported",actor.namespace,uid(),summary)
        root.rename(destination)
    return {**summary,"imported":True}
