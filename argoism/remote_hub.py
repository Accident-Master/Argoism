"""A0 team dispatch. The runs row remains the sole queue and receipt authority."""
import base64
import json
from typing import Literal
from uuid import UUID

from pydantic import Field

from argoism import runs
from argoism.access import scoped
from argoism.checkpoints import checkpoint_for, read_bundle
from argoism.contracts import StrictModel
from argoism.core import Problem, audit, canonical, denied, digest, journal, now, sha
from argoism.remote_wire import MAX_JOB, encode, runner_hash
from argoism.run_contracts import EnvironmentLock, environment
from argoism.team import task_for

LEASE = 300


class Runtime(StrictModel):
    system: str = Field(min_length=1, max_length=32)
    release: str = Field(max_length=64)
    machine: str = Field(max_length=32)
    environment: EnvironmentLock
    runner: str


class Claim(StrictModel):
    action: Literal["claim"]
    attempt: str
    runtime: Runtime


class Finish(StrictModel):
    action: Literal["finish"]
    attempt: str
    run_id: str
    binding: str
    error: Literal["node_interrupted", "execution_timeout", "execution_failed"] | None
    result: object = None
    result_hash: str | None = None


def placement(ledger, sql, actor, spec):
    node = getattr(ledger, "remote_node", None)
    if not ledger.team or not node or "stata_lock" in spec or any(
            item["selector"]["destination"] != "node:" + node for item in spec["inputs"]):
        raise Problem(409, "NODE_UNAVAILABLE", "Use one explicitly paired team Python destination")
    scoped(actor, "run")
    task = task_for(sql, actor.id)
    if (not task or task["state"] not in ("open", "submitted") or task["expires_at"] <= now()
            or task["session_id"] != spec["session_id"]):
        raise denied()
    return dict(node=node, task=task["id"], requester=actor.id, runner=runner_hash())


def frozen(ledger, sql, row):
    spec = json.loads(row["spec_json"])
    if (row["mode"] == "formal" and not row["approval_ref"]) or row["cancel_requested_at"]:
        raise denied()
    actor, _, paths = runs.frozen_job(ledger, sql, row)
    if placement(ledger, sql, actor, spec) != spec["remote"]:
        raise denied()
    for item in spec["inputs"]:
        grant = sql.execute("SELECT destination FROM data_grants WHERE id=?", (item["grant_id"],)).fetchone()
        if grant[0] != "node:" + ledger.remote_node:
            raise denied()
    return actor, spec, paths


def expire_claims(ledger):
    condition = """state='running' AND started_at<=? AND (spec_json::jsonb -> 'remote') IS NOT NULL"""
    args = (now(-LEASE),)
    with ledger.connection() as sql:
        if not sql.execute("SELECT 1 FROM runs WHERE " + condition + " LIMIT 1", args).fetchone():
            return
    with ledger.connection(write=True) as sql:
        for row in sql.execute("SELECT * FROM runs WHERE " + condition, args).fetchall():
            runs.terminate_run(sql, row, "failed", "node_delivery_timeout")


def claim(ledger, sql, request):
    runtime = request.runtime.model_dump()
    if runtime["environment"] != environment() or runtime["runner"] != runner_hash():
        raise denied()
    previous = sql.execute("""SELECT idempotency_key AS run_id FROM operation_journal
        WHERE operation_type='node.claim' AND result_ref::jsonb ->> 'attempt'=?""", (request.attempt,)).fetchone()
    if previous:
        row = sql.execute("SELECT * FROM runs WHERE id=?", (previous[0],)).fetchone()
        if not row or row["state"] != "running":
            return dict(status="closed")
        if row["started_at"] <= now(-LEASE):
            runs.terminate_run(sql, row, "failed", "node_delivery_timeout")
            return dict(status="closed")
    else:
        row = sql.execute("""SELECT * FROM runs WHERE state IN ('ready','running')
             AND spec_json::jsonb -> 'remote' ->> 'node'=? ORDER BY
             CASE WHEN state='running' THEN 0 ELSE 1 END,created_at,id LIMIT 1""", (ledger.remote_node,)).fetchone()
        if not row or row["state"] == "running":
            return dict(status="idle")
    try:
        actor, spec, paths = frozen(ledger, sql, row)
        cp = checkpoint_for(sql, {"id": row["session_id"]}, row["checkpoint_id"])
        files = read_bundle(ledger, sql, actor, cp)
        if sum(path.stat().st_size for path in paths) > MAX_JOB * 3 // 4:
            raise Problem(413, "NODE_JOB_TOO_LARGE", "Reduce the authorized projection")
        lock = dict(run_id=row["id"], spec_hash=row["spec_hash"], input_hash=row["input_manifest_hash"],
                    approval=row["approval_ref"])
        binding = digest(dict(**lock, attempt=request.attempt, runtime=runtime))
        job = dict(**lock, binding=binding, spec=spec, files=files,
                   data=[base64.b64encode(path.read_bytes()).decode("ascii") for path in paths])
        reply = dict(status="claimed", job=job)
        if len(encode(reply)) > MAX_JOB:
            raise Problem(413, "NODE_JOB_TOO_LARGE", "Reduce the authorized projection")
    except Problem as error:
        runs.terminate_run(sql, row, "blocked", error.code.lower())
        return dict(status="closed")

    def start(operation):
        ts = now()
        sql.execute("UPDATE runs SET state='running',started_at=?,updated_at=? WHERE id=? AND state='ready'",
                    (ts, ts, row["id"]))
        record = dict(attempt=request.attempt, runtime=runtime, binding=binding, node=ledger.remote_node)
        audit(sql, actor, "node_claimed", row["id"], operation, record)
        return record
    journal(sql, actor.id, "node.claim", row["id"], request.model_dump(), start)
    return reply


def finish(ledger, sql, request):
    row = sql.execute("SELECT * FROM runs WHERE id=?", (request.run_id,)).fetchone()
    if not row:
        raise denied()
    saved = sql.execute("""SELECT result_ref FROM operation_journal WHERE operation_type='node.claim'
        AND actor_id=? AND idempotency_key=?""", (row["requester_id"], row["id"])).fetchone()
    if not saved:
        raise denied()
    claim_record = json.loads(saved[0])
    if (claim_record["node"], claim_record["attempt"], claim_record["binding"]) != (
            ledger.remote_node, request.attempt, request.binding):
        raise denied()

    def commit(operation):
        ack = dict(status="closed", run_id=row["id"], state=row["state"])
        if row["state"] != "running":
            return ack
        if row["started_at"] <= now(-LEASE) or request.error:
            reason = "node_delivery_timeout" if row["started_at"] <= now(-LEASE) else request.error
            runs.terminate_run(sql, row, "failed", reason)
            return dict(ack, state="failed")
        payload = canonical(request.result)
        if sha(payload.encode()) != request.result_hash:
            raise denied()
        try:
            actor, spec, paths = frozen(ledger, sql, row)
            runs.check_output(payload, paths)
        except Problem as error:
            runs.terminate_run(sql, row, "blocked", error.code.lower())
            return dict(ack, state="blocked")
        runs.store_result(ledger, sql, row, actor, spec, payload.encode())
        return dict(ack, state="succeeded", result_hash=request.result_hash)
    return journal(sql, row["requester_id"], "node.finish", row["id"], request.model_dump(), commit)


def dispatch(ledger, raw):
    if not ledger.team or not getattr(ledger, "remote_node", None) or not isinstance(raw, dict):
        raise denied()
    model, handler = (Claim, claim) if raw.get("action") == "claim" else (Finish, finish)
    request = model.model_validate(raw)
    if str(UUID(request.attempt)) != request.attempt:
        raise denied()
    with ledger.connection(write=True) as sql:
        return handler(ledger, sql, request)
