from contextlib import contextmanager
from datetime import datetime
import json
import os
import shutil
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep

from argoism.access import effective_grant, materialize, scoped, session_for
from argoism.auth import Actor, identity, owner
from argoism.checkpoints import binding_hash, checkpoint_for, read_bundle, validate_script
from argoism.core import Problem, audit, canonical, denied, digest, journal, now, relative_path, sha, stable_id, uid
from argoism.datasets import authority_file, classification, for_actor, load_snapshot, register_object, verify_files
from argoism.run_contracts import environment
from argoism.storage import ObjectRef, atomic_write, corrupt

TERMINAL = frozenset({"succeeded", "failed", "cancelled", "blocked"})


def run_for(sql, actor, run_id, *, check_grants=True):
    row = sql.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise denied(404)
    session_for(sql, actor, row["session_id"])
    if actor.kind != "owner":
        if row["requester_id"] != actor.id:
            raise denied(404)
        if check_grants:
            for item in sql.execute("SELECT * FROM run_inputs WHERE run_id=?", (run_id,)):
                effective_grant(sql, actor, row["session_id"], item["grant_id"], item["snapshot_id"], "compute")
    return row


def public_run(sql, row):
    spec = json.loads(row["spec_json"])
    upstream_changed = sql.execute(
        """SELECT 1 FROM run_inputs i JOIN dataset_snapshots s ON s.id=i.snapshot_id
           JOIN dataset_heads h ON h.dataset_id=s.dataset_id
           WHERE i.run_id=? AND i.snapshot_id<>h.snapshot_id LIMIT 1""", (row["id"],)
    ).fetchone() is not None
    if not upstream_changed and "format_locks" in spec:
        from argoism.research_lineage import source_heads_current
        upstream_changed = any(not source_heads_current(sql,item["snapshot_id"]) for item in spec["inputs"])
    elapsed = (datetime.fromisoformat(row["ended_at"] or now()) - datetime.fromisoformat(row["started_at"])).total_seconds() if row["started_at"] else 0
    result = {"run_id": row["id"], "state": row["state"], "mode": row["mode"], "checkpoint_id": row["checkpoint_id"],
            "input_manifest_hash": row["input_manifest_hash"], "env_hash": row["env_hash"],
            "code_hash": spec["code_bundle_hash"], "created_at": row["created_at"],
            "started_at": row["started_at"], "ended_at": row["ended_at"], "upstream_changed": upstream_changed,
            "elapsed_seconds": round(elapsed, 3), "terminal_reason": row["terminal_reason"],
            "cancel_requested": row["cancel_requested_at"] is not None,
            "input_locks": spec["inputs"], "environment_lock": spec["environment_lock"],
            "entrypoint_script": spec["entrypoint_script"]}
    if "remote" in spec:
        result["remote"] = spec["remote"]
        claim = sql.execute("""SELECT result_ref FROM operation_journal WHERE operation_type='node.claim'
                               AND actor_id=? AND idempotency_key=?""", (row["requester_id"], row["id"])).fetchone()
        if claim:
            result["remote_runtime"] = json.loads(claim[0])["runtime"]
    if "analysis_lock" in spec:
        result["analysis_lock"] = spec["analysis_lock"]
    if "stata_lock" in spec:
        result["stata_lock"] = spec["stata_lock"]
    if "format_locks" in spec:
        result["format_locks"] = spec["format_locks"]
    return result


def job_root(ledger, identifier):
    return ledger.root / "jobs" / identifier


def assert_authority(sql, snapshot_id):
    if not sql.execute("SELECT 1 FROM dataset_heads WHERE snapshot_id=?", (snapshot_id,)).fetchone():
        raise Problem(409, "CANONICAL_REQUIRED", "Formal runs require current published inputs")
    from argoism.research_lineage import source_heads_current
    if not source_heads_current(sql,snapshot_id):
        raise Problem(409,"RESEARCH_SOURCE_STALE","Construct and approve a new master with current sources")


def input_digest(spec):
    if "format_locks" in spec:
        return digest({"inputs": spec["inputs"], "format_locks": spec["format_locks"]})
    return digest(spec["inputs"])


def submit(ledger, header, key, body, *, prepare_transform=None):
    classification(body.access_tier)
    if body.idempotency_key != key:
        raise Problem(422, "INVALID_REQUEST", "RunSpec idempotency_key must match Idempotency-Key")
    with ledger.connection(write=True) as sql:
        actor = scoped(identity(sql, header), "run")
        return submit_for(ledger, sql, actor, key, body, prepare_transform=prepare_transform)


def submit_for(ledger, sql, actor, key, body, *, prepare_transform=None, stata=None):
    session = session_for(sql, actor, body.session_id)
    checkpoint = checkpoint_for(sql, session, body.checkpoint_id)
    if ledger.team:
        from argoism.access import ensure_workspace_scope
        ensure_workspace_scope(sql,actor,body.checkpoint_id)
    grants = []
    for item in body.inputs:
        grants.append(effective_grant(sql, actor, body.session_id, item.grant_id, item.snapshot_id, "compute"))
        if body.mode == "formal":
            assert_authority(sql, item.snapshot_id)
    transform, analysis_lock = prepare_transform(sql, actor) if prepare_transform else (None, None)

    def prepare(operation):
        if checkpoint["data_lock_hash"] != binding_hash(sql, session):
            raise Problem(409, "VERSION_CONFLICT", "Checkpoint bindings changed")
        if body.requested_purpose != session["purpose"] or len({item.name for item in body.inputs}) != len(body.inputs):
            raise Problem(422, "INVALID_REQUEST", "Use session purpose and unique input names")
        if body.research_dependencies:
            selectors={item.name:set(item.selector.columns) for item in body.inputs}
            if any(name not in selectors or not set(deps.values+deps.sample).issubset(selectors[name])
                   for name,deps in body.research_dependencies.items()):
                raise Problem(422,"INVALID_REQUEST","Declare dependencies from the selected input columns")
        lock = body.environment_lock.model_dump() if stata else environment()
        if body.code_bundle_hash != checkpoint["code_bundle_sha256"] or body.environment_lock.model_dump() != lock:
            raise Problem(409, "RUN_LOCK_MISMATCH", "Code or environment does not match the frozen run request")
        source = read_bundle(ledger, sql, actor, checkpoint)
        entry = relative_path(body.entrypoint_script).as_posix()
        if entry not in source:
            raise Problem(422, "SCRIPT_NOT_ALLOWED", "Entrypoint must belong to the checkpoint")
        if ledger.team:
            from .team63 import enforce
            enforce(sql,actor,body,source[entry])
        if not stata:
            validate_script(source[entry])
        identifier = stable_id(actor.id, "run.submit", key)
        frozen, synthetic, formats = [], False, {}
        for item, grant in zip(body.inputs, grants, strict=True):
            payload, count, manifest = materialize(ledger, sql, actor, item, grant)
            if transform:
                payload, count = transform(payload, manifest)
            if count < 1:
                raise Problem(422, "EMPTY_INPUT", "Authorized input is empty")
            if sha(payload) != item.view_hash or manifest.dictionary_hash != item.dictionary_hash:
                raise Problem(409, "RUN_LOCK_MISMATCH", "Authorized input does not match the requested hashes")
            synthetic = synthetic or manifest.synthetic
            if manifest.schema_version in (2,3):
                if manifest.schema_version==3 and body.mode=="formal":
                    from argoism.research_lineage import verify_sources
                    verify_sources(ledger,sql,actor,manifest)
                if transform:
                    raise Problem(422, "FORMAT_TRANSFORM_UNSUPPORTED", "Use a supported typed-table analysis")
                formats[item.name] = {"manifest_sha256": digest(manifest.model_dump(mode="json")),
                                      "transform": manifest.transform_ref, "selected_rows": count, "projection": "CSV"}
            frozen.append((item.name, payload))
        for name, payload in frozen:
            atomic_write(job_root(ledger, identifier) / ("input-" + name + ".csv"), payload)
        status = "ready" if (body.mode == "exploration" and
                             session["exploration_execution_policy"] == "auto_run_trusted_a0") else "awaiting_owner_confirmation"
        spec = {**body.model_dump(mode="json", exclude={"access_tier"}), "synthetic": synthetic}
        if any(item.selector.destination.startswith("node:") for item in body.inputs):
            from argoism.remote_hub import placement
            spec["remote"] = placement(ledger, sql, actor, spec)
        if analysis_lock:
            spec["analysis_lock"] = analysis_lock
        if formats:
            spec["format_locks"] = formats
        if stata:
            spec["stata_lock"], prepared = stata
            atomic_write(job_root(ledger, identifier) / "stata-input.csv", prepared)
        inputs = spec["inputs"]
        ts = now()
        sql.execute("""INSERT INTO runs (id,session_id,requester_id,checkpoint_id,mode,state,spec_hash,spec_json,
                    env_hash,input_manifest_hash,approval_ref,idempotency_key,request_hash,
                    started_at,ended_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (identifier, session["id"], actor.id, checkpoint["id"], body.mode, status, digest(spec),
                     canonical(spec), digest(lock), input_digest(spec), None, key, digest(body.model_dump(mode="json")),
                     None, None, ts, ts))
        for item in inputs:
            sql.execute("INSERT INTO run_inputs VALUES (?,?,?,?,?,?,?,?)",
                        (identifier, item["name"], item["snapshot_id"], item["grant_id"], item["view_hash"],
                         item["dictionary_hash"], item["snapshot_id"], ts))
        audit(sql, actor, "run_submitted", identifier, operation, {"state": status, "mode": body.mode})
        row = sql.execute("SELECT * FROM runs WHERE id=?", (identifier,)).fetchone()
        return public_run(sql, row)
    request = body.model_dump(mode="json")
    if analysis_lock:
        request["analysis_lock"] = analysis_lock
    if stata:
        request["stata_lock"] = stata[0]
    return journal(sql, actor.id, "run.submit", key, request, prepare)


def approve_or_cancel(ledger, header, run_id, key, body=None):
    with ledger.connection(write=True) as sql:
        actor = scoped(identity(sql, header), "run")
        row = run_for(sql, actor, run_id, check_grants=body is not None)
        operation_type = "run.confirm" if body is not None else "run.cancel"
        if body is not None:
            owner(actor)
        def update(operation):
            ts = now()
            if body is not None:
                record = public_run(sql, row)
                if (row["state"] != "awaiting_owner_confirmation"
                    or (body.expected_input_hash, body.expected_code_hash, body.expected_env_hash) !=
                        (record["input_manifest_hash"], record["code_hash"], record["env_hash"])):
                    raise Problem(409, "CONFIRMATION_MISMATCH", "Run or frozen hashes changed")
                frozen_job(ledger, sql, row)
                state = "ready"
                sql.execute("UPDATE runs SET state=?,approval_ref=?,updated_at=? WHERE id=?", (state, operation, ts, run_id))
            else:
                if row["state"] in TERMINAL:
                    raise Problem(409, "INVALID_STATE", "Run is already terminal")
                sql.execute("UPDATE runs SET cancel_requested_at=COALESCE(cancel_requested_at,?) WHERE id=?", (ts, run_id))
                if row["state"] == "running" and "remote" not in json.loads(row["spec_json"]):
                    audit(sql, actor, "run_cancel_requested", run_id, operation, {})
                else:
                    terminate_run(sql, row, "cancelled", "cancelled_by_request", actor)
            current = sql.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if body is not None:
                audit(sql, actor, operation_type, run_id, operation, {"state": state})
            return public_run(sql, current)
        result = journal(sql, actor.id, operation_type, key,
                         {"run_id": run_id, **(body.model_dump(mode="json") if body else {})}, update)
    if body is None and result["state"] == "running":
        deadline = monotonic() + 5
        while monotonic() < deadline:
            with ledger.connection() as sql:
                current = sql.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
                if current["state"] in TERMINAL:
                    return public_run(sql, current)
            sleep(.05)
    return result


def requester(sql, run):
    row = sql.execute("SELECT * FROM principals WHERE id=? AND state='active'", (run["requester_id"],)).fetchone()
    if not row:
        raise denied()
    if row["kind"] == "owner":
        return Actor(row["id"], "owner", row["namespace_id"])
    ts = now()
    delegation = sql.execute("""SELECT * FROM delegations WHERE principal_id=? AND session_id=? AND valid_from<=?
                                AND expires_at>? AND revoked_at IS NULL""",
                             (row["id"], run["session_id"], ts, ts)).fetchone()
    if not delegation:
        raise denied()
    return Actor(row["id"], "delegate", row["namespace_id"], run["session_id"], delegation["delegator_id"],
                 frozenset(json.loads(delegation["scopes_json"])))


def trusted_environment(job):
    env = {"PYTHONIOENCODING": "utf-8", "TEMP": str(job), "TMP": str(job), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    return env


def frozen_job(ledger, sql, run):
    spec = json.loads(run["spec_json"])
    if (digest(spec) != run["spec_hash"] or input_digest(spec) != run["input_manifest_hash"]
        or digest(spec["environment_lock"]) != run["env_hash"]):
        raise Problem(409, "STORAGE_INTEGRITY", "Frozen run specification changed")
    actor = requester(sql, run)
    session = session_for(sql, actor, run["session_id"])
    checkpoint = checkpoint_for(sql, session, run["checkpoint_id"])
    stata_lock = spec.get("stata_lock")
    if stata_lock:
        from argoism.stata_analysis import environment_lock
        try:
            current_environment = environment_lock(ledger)
        except Problem as error:
            raise Problem(409, "RUN_LOCK_MISMATCH", f"The frozen Stata runtime is unavailable ({error.code})") from None
    else:
        current_environment = environment()
    if (checkpoint["data_lock_hash"] != binding_hash(sql, session) or
        checkpoint["code_bundle_sha256"] != spec["code_bundle_hash"] or current_environment != spec["environment_lock"]):
        raise Problem(409, "RUN_LOCK_MISMATCH", "Frozen bindings, code or environment changed")
    files = read_bundle(ledger, sql, actor, checkpoint)
    entry = relative_path(spec["entrypoint_script"]).as_posix()
    if entry not in files:
        raise Problem(409, "RUN_LOCK_MISMATCH", "Frozen entrypoint changed")
    if not stata_lock:
        validate_script(files[entry])
    paths = []
    for item in spec["inputs"]:
        effective_grant(sql, actor, session["id"], item["grant_id"], item["snapshot_id"], "compute")
        if run["mode"] == "formal":
            assert_authority(sql, item["snapshot_id"])
        _, snapshot, manifest = load_snapshot(sql, actor, item["snapshot_id"])
        if manifest.schema_version in (2,3):
            frozen = spec.get("format_locks", {}).get(item["name"], {})
            if frozen.get("manifest_sha256") != snapshot["manifest_hash"] or frozen.get("transform") != manifest.transform_ref:
                raise Problem(409, "RUN_LOCK_MISMATCH", "Frozen typed snapshot or transform changed")
            verify_files(for_actor(ledger, sql, actor), manifest)
            if manifest.schema_version==3 and run["mode"]=="formal":
                from argoism.research_lineage import verify_sources
                verify_sources(ledger,sql,actor,manifest)
        path = job_root(ledger, run["id"]) / ("input-" + item["name"] + ".csv")
        if not path.is_file() or sha(path.read_bytes()) != item["view_hash"] or manifest.dictionary_hash != item["dictionary_hash"]:
            raise Problem(409, "STORAGE_INTEGRITY", "Frozen input or dictionary changed")
        paths.append(path)
    if stata_lock:
        from argoism.stata_analysis import verify_frozen
        verify_frozen(ledger, sql, checkpoint, files[entry], paths[0], stata_lock)
    return actor, files[entry], paths


def cancellation_pending(ledger, run_id):
    with ledger.connection() as sql:
        return sql.execute("SELECT cancel_requested_at FROM runs WHERE id=?", (run_id,)).fetchone()[0] is not None


class WorkStopped(Exception):
    pass


@contextmanager
def analysis_process(args, root, log, *, env=None):
    # Use the base Python directly so a Windows venv redirector cannot outlive
    # the tracked worker. A job object also ends analysis on abrupt service exit.
    job = None
    if os.name == "nt":
        import win32api
        import win32con
        import win32job
        job = win32job.CreateJobObject(None, "")
    try:
        if job is not None:
            limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        with subprocess.Popen(args, cwd=root, env=env if env is not None else trusted_environment(root), stdin=subprocess.DEVNULL,
                              stdout=log, stderr=subprocess.STDOUT) as child:
            try:
                if job is not None and child.poll() is None:
                    try:
                        handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, child.pid)
                        try:
                            win32job.AssignProcessToJobObject(job, handle)
                        finally:
                            handle.Close()
                    except win32api.error:
                        if child.poll() is None:
                            raise OSError("Could not supervise the analysis worker") from None
                yield child
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
    finally:
        if job is not None:
            job.Close()


def call_worker(ledger, run, stop):
    root = job_root(ledger, run["id"])
    script, output = root / "frozen.py", root / "result.json"
    output.unlink(missing_ok=True)
    if cancellation_pending(ledger, run["id"]):
        raise WorkStopped()
    with ledger.connection() as sql:
        if run["mode"] == "formal" and not run["approval_ref"]:
            raise denied()
        actor, source, paths = frozen_job(ledger, sql, run)
    spec = json.loads(run["spec_json"])
    if spec.get("stata_lock"):
        from argoism.stata_analysis import execute
        return actor, execute(ledger, run, spec, source, paths[0], stop)
    atomic_write(script, source.encode("utf-8"))
    args = [sys._base_executable, "-I", "-B", "-S", str(script), str(paths[0]), str(output), *map(str, paths[1:])]
    try:
        with (root / "output.log").open("wb") as safe_log, analysis_process(args, root, safe_log) as child:
            deadline = monotonic() + 20
            while child.poll() is None:
                if stop.wait(.05) or cancellation_pending(ledger, run["id"]):
                    raise WorkStopped()
                if monotonic() >= deadline:
                    raise Problem(409, "EXECUTION_TIMEOUT", "Analysis timed out")
            if child.returncode or not output.is_file() or output.stat().st_size > 1_000_000:
                raise Problem(409, "EXECUTION_FAILED", "Analysis failed or no bounded JSON result was produced")
        payload = canonical(json.loads(output.read_text(encoding="utf-8")))
        check_output(payload, paths)
        return actor, payload.encode("utf-8")
    finally:
        output.unlink(missing_ok=True)


def complete(ledger, run, actor, payload):
    with ledger.connection(write=True) as sql:
        current = sql.execute("SELECT * FROM runs WHERE id=?", (run["id"],)).fetchone()
        if current["state"] != "running":
            return
        if current["cancel_requested_at"]:
            terminate_run(sql, current, "cancelled", "cancelled_by_request", actor)
            return
        requester(sql, run)
        spec = json.loads(run["spec_json"])
        for item in sql.execute("SELECT * FROM run_inputs WHERE run_id=?", (run["id"],)).fetchall():
            effective_grant(sql, actor, run["session_id"], item["grant_id"], item["snapshot_id"], "compute")
            if spec.get("stata_lock") and run["mode"] == "formal":
                assert_authority(sql, item["snapshot_id"])
        store_result(ledger, sql, run, actor, spec, payload)


def store_result(ledger, sql, run, actor, spec, payload):
    backend = for_actor(ledger, sql, actor)
    obj = authority_file(actor, "result.json", backend.seal(payload))
    register_object(sql, actor, obj)
    ts, rid = now(), run["id"]
    sql.execute("INSERT INTO run_artifacts VALUES (?,?,?,?,?,?,?)",
                (uid(), rid, obj.object_id, "result_table", "internal", ts, ts))
    receipt = digest({"spec_hash": run["spec_hash"], "run_id": rid, "result_sha256": obj.sha256,
                      "synthetic": spec["synthetic"]})
    sql.execute("INSERT INTO acceptance_receipts VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (uid(), rid, receipt, "passed", "pending", spec["synthetic"],
                 canonical([item["snapshot_id"] for item in spec["inputs"]]), None, None, ts, ts))
    sql.execute("UPDATE runs SET state='succeeded',ended_at=?,updated_at=? WHERE id=?", (ts, ts, rid))
    audit(sql, actor, "run_succeeded", rid, uid(), {"result_sha256": obj.sha256, "receipt_hash": receipt})


def check_output(payload, paths):
    # Inputs remain private worker files. Results are JSON, and must not
    # echo an entire input CSV as a JSON string.
    if any(json.dumps(path.read_bytes().decode("utf-8").rstrip("\r\n"), ensure_ascii=False)[1:-1] in payload
           for path in paths):
        raise Problem(422, "RAW_INPUT_OUTPUT", "Analysis result cannot contain its input CSV")


def terminate_run(sql, row, state, reason, actor=None):
    ts = now()
    updated = sql.execute("""UPDATE runs SET state=?,terminal_reason=?,ended_at=?,updated_at=?
                             WHERE id=? AND state=?""", (state, reason, ts, ts, row["id"], row["state"]))
    if updated.rowcount:
        audit(sql, actor or Actor(row["requester_id"], "worker", ""), f"run_{state}", row["id"], uid(), {"reason": reason})


@contextmanager
def worker(ledger):
    """One durable runner per instance, including across service restarts."""
    guard = (ledger.root / "worker.lock").open("a+b")
    guard.seek(0)
    if os.name == "nt":
        import msvcrt
        acquire = lambda: msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        acquire = lambda: fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    stop = Event()
    try:
        acquire()
        def reconcile_interruption():
            with ledger.connection(write=True) as sql:
                for row in sql.execute("SELECT * FROM runs WHERE state='running'").fetchall():
                    if "remote" in json.loads(row["spec_json"]):
                        continue  # A disconnected Node may still have a result in its outbox.
                    root = job_root(ledger, row["id"])
                    (root / "result.json").unlink(missing_ok=True)
                    for batch in root.glob("stata-batch-*"):
                        if batch.is_dir() and not batch.is_symlink() and not batch.is_junction():
                            shutil.rmtree(batch)
                    if row["cancel_requested_at"]:
                        terminate_run(sql, row, "cancelled", "cancelled_by_request")
                    else:
                        terminate_run(sql, row, "failed", "interrupted_on_restart")

        reconcile_interruption()
        def drain():
            due = 0
            local_only = " AND (spec_json::jsonb -> 'remote') IS NULL" if ledger.team else ""
            while not stop.wait(0.15):
                if ledger.team and monotonic() >= due:
                    from argoism.remote_hub import expire_claims
                    expire_claims(ledger)
                    due = monotonic() + 5
                with ledger.connection() as sql:
                    candidate = sql.execute("SELECT id FROM runs WHERE state='ready'" + local_only +
                                            " ORDER BY created_at LIMIT 1").fetchone()
                    queued = sql.execute("SELECT 1 FROM sync_outbox WHERE delivered_at IS NULL LIMIT 1").fetchone()
                if queued:
                    from argoism.delivery import deliver
                    with ledger.connection(write=True) as sql:
                        deliver(sql)
                if not candidate:
                    continue
                with ledger.connection(write=True) as sql:
                    if not ledger.team:
                        from .intent63 import locked
                        from .mixed_records import Records
                        from .study_service import actor_for
                        account=sql.execute("SELECT id FROM principals WHERE kind='owner' AND state='active'").fetchone()
                        if account and locked(Records(sql,actor_for(sql,account[0]))):continue
                    ts = now()
                    row = sql.execute("""UPDATE runs SET state='running',started_at=?,updated_at=?
                                         WHERE id=? AND state='ready' RETURNING *""", (ts, ts, candidate[0])).fetchone()
                if not row:
                    continue
                try:
                    actor, payload = call_worker(ledger, row, stop)
                    if stop.is_set():
                        raise WorkStopped()
                    complete(ledger, row, actor, payload)
                except (WorkStopped, Problem, OSError, ValueError, subprocess.SubprocessError) as error:
                    with ledger.connection(write=True) as sql:
                        current = sql.execute("SELECT * FROM runs WHERE id=?", (row["id"],)).fetchone()
                        if current["cancel_requested_at"]:
                            status, reason = "cancelled", "cancelled_by_request"
                        elif stop.is_set():
                            status, reason = "failed", "interrupted_on_shutdown"
                        elif isinstance(error, Problem) and error.code in ("ACCESS_DENIED", "CANONICAL_REQUIRED"):
                            status, reason = "blocked", error.code.lower()
                        else:
                            status = "failed"
                            reason = error.code.lower() if isinstance(error, Problem) else "execution_failed"
                        terminate_run(sql, current, status, reason)
        def supervise():
            from argoism.postgres import connection_errors
            failed = connection_errors()
            while not stop.is_set():
                try:
                    if ledger.offline.is_set():
                        reconcile_interruption()
                        ledger.offline.clear()
                    drain()
                except failed:
                    # A lost acknowledgement never authorizes a second compute attempt.
                    ledger.offline.set()
                    stop.wait(1)

        thread = Thread(target=supervise if ledger.team else drain, daemon=True, name="argoism-worker")
        thread.start()
        try:
            yield
        finally:
            stop.set()
            # The thread retains the OS lock until any in-flight claim has
            # finished, including its final SQL/object transaction.
            thread.join()
    finally:
        guard.close()


def list_runs(ledger, header):
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        rows = sql.execute("""SELECT r.id AS run_id,r.state,r.mode,r.created_at,r.session_id,s.purpose,
                              r.spec_json
                              FROM runs r JOIN research_sessions s ON s.id=r.session_id
                              WHERE s.owner_id=? ORDER BY r.created_at DESC,r.id""", (actor.id,))
        results = [dict(row) for row in rows]
        for item in results:
            item["runner_type"] = json.loads(item.pop("spec_json"))["environment_lock"].get("runner_type")
        return {"runs": results}


def read_run_result(ledger, sql, actor, run_id):
    receipt = sql.execute("SELECT * FROM acceptance_receipts WHERE run_id=?", (run_id,)).fetchone()
    if not receipt:
        return {}
    obj = sql.execute("""SELECT o.* FROM run_artifacts a JOIN storage_objects o ON o.id=a.object_id
                          WHERE a.run_id=? AND a.artifact_type='result_table'""", (run_id,)).fetchone()
    if not obj:
        raise corrupt()
    backend = for_actor(ledger, sql, actor)
    return {"result": json.loads(backend.materialize_readonly(ObjectRef(obj["sha256"], obj["size_bytes"]))),
            "receipt_hash": receipt["receipt_hash"], "human_decision": receipt["human_decision"],
            "synthetic": bool(receipt["synthetic"]), "artifact_sha256": obj["sha256"]}


def run_status(ledger, header, run_id, view):
    with ledger.connection() as sql:
        actor = scoped(identity(sql, header), "run")
        row = run_for(sql, actor, run_id)
        info = public_run(sql, row)
        if view == "logs":
            safe = {**info, "diagnostic": row["terminal_reason"] or row["state"]}
            local = job_root(ledger, run_id) / "output.log"
            if actor.kind == "owner" and local.is_file():
                with local.open("rb") as stream:
                    safe["log"] = stream.read(16384).decode("utf-8", errors="replace")
            return safe
        if view == "results":
            if ledger.team and actor.kind!="owner":
                from .team63 import rule,team
                policy=rule(team.task_for(sql,actor.id))
                if policy and policy["results"]!="member":raise denied()
            info.update(read_run_result(ledger, sql, actor, run_id))
        return info


def accept(ledger, header, run_id, key, body):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        row = run_for(sql, actor, run_id)
        def decide(operation):
            receipt = sql.execute("SELECT * FROM acceptance_receipts WHERE run_id=?", (run_id,)).fetchone()
            if (not receipt or receipt["human_decision"] != "pending" or
                receipt["receipt_hash"] != body.expected_receipt_hash or row["mode"] != "formal" or row["state"] != "succeeded"):
                raise Problem(409, "RECEIPT_MISMATCH", "Only a matching pending formal receipt may be decided")
            if ledger.team and body.decision=="accepted":
                from argoism.team import require_review
                require_review(sql,row["requester_id"],run_id,receipt["receipt_hash"])
            if body.decision == "accepted" and receipt["synthetic"]:
                raise Problem(403, "SYNTHETIC_EVIDENCE", "Synthetic results cannot be accepted as evidence")
            ts = now()
            sql.execute("""UPDATE acceptance_receipts SET human_decision=?,decided_by=?,decided_at=?,updated_at=?
                           WHERE run_id=?""", (body.decision, actor.id, ts, ts, run_id))
            audit(sql, actor, "receipt_decided", run_id, operation, {"decision": body.decision, "receipt": receipt["receipt_hash"]})
            return {"run_id": run_id, "receipt_hash": receipt["receipt_hash"], "human_decision": body.decision}
        return journal(sql, actor.id, "run.accept", key, {"run_id": run_id, **body.model_dump(mode="json")}, decide)
