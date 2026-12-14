"""Fixed Stata OLS template on the common run queue."""

from decimal import Decimal
from math import isfinite
import os
import re
from pathlib import Path
import subprocess
import tempfile
from time import monotonic
from typing import Literal

from pydantic import Field

from argoism.access import effective_grant, git, materialize, scoped, session_for, workspace_path
from argoism.access_contracts import Prepare
from argoism.auth import identity
from argoism.checkpoints import store_checkpoint
from argoism.core import Problem, audit, canonical, digest, journal, sha, stable_id
from argoism.datasets import for_actor, load_snapshot
from argoism.run_contracts import StataRunRequest
from argoism.stata import batch, detect, file_sha256, find_stata, runtime_environment
from argoism.storage import atomic_write
from argoism.tabular import encode_csv, read_csv


TEMPLATE = "ols_cluster_v1"
ENTRYPOINT = "analysis.do"
DO_FILE = '''version 16.0
set more off
quietly import delimited using input.csv, varnames(1) numericcols(1/4) asdouble
quietly count if !missing(y, x, cluster_id)
if r(N) <= 2 exit 2001
quietly summarize x if !missing(y, x, cluster_id), meanonly
if r(min) == r(max) exit 459
quietly regress y x, vce(cluster cluster_id)
if e(df_m) != 1 | e(N_clust) < 2 exit 459
tempvar estimation_sample
quietly generate byte `estimation_sample' = e(sample)
file open model using model.tsv, write text
file write model %21.0f (e(N)) _n %21.0f (e(N_clust)) _n
foreach term in _cons x {
    local pvalue = cond(_se[`term']>0, 2*ttail(e(df_r), abs(_b[`term']/_se[`term'])), .)
    file write model %24.17g (_b[`term']) _n %24.17g (_se[`term']) _n %24.17g (`pvalue') _n
}
file close model
quietly export delimited row_id if `estimation_sample' using sample.csv, novarnames
'''


class StataAnalysis(Prepare):
    template: Literal["ols_cluster_v1"] = TEMPLATE
    outcome: str = Field(min_length=1, max_length=200)
    predictor: str = Field(min_length=1, max_length=200)
    cluster: str = Field(min_length=1, max_length=200)
    exploration_run_id: str | None = Field(default=None, min_length=1, max_length=80)
    expected_preview_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def environment_lock(ledger):
    probed = detect(ledger)
    if int(probed["version"].split(".")[0]) < 16:
        raise Problem(409, "STATA_VERSION_UNSUPPORTED", "The OLS template requires Stata 16 or newer")
    try:
        timeout = int(os.getenv("ARGOISM_STATA_TIMEOUT_SECONDS", "60"))
        if not 1 <= timeout <= 600:
            raise ValueError
    except ValueError:
        raise Problem(409, "STATA_CONFIG_INVALID", "Set the Stata analysis timeout to 1 through 600 seconds") from None
    return {"runner_type": "stata", "template_sha256": sha(DO_FILE.encode("utf-8")),
            "timeout_seconds": timeout,
            **{key: probed[key] for key in ("version", "edition", "binary_sha256", "adapter_version")}}


def numeric(text, native_missing=False, decimal_roundtrip=False):
    if text == "" or native_missing and re.fullmatch(r"\.[a-z]?", text):
        return "."
    exact = Decimal(text)
    value = float(exact)
    if (not isfinite(value) or abs(value) >= 8.98846567431158e307 or
        value == 0 and exact != 0 or exact == exact.to_integral_value() and value != exact or
        decimal_roundtrip and Decimal(str(value)) != exact):
        raise Problem(422, "STATA_DOUBLE_RANGE", "A selected value cannot be represented as a Stata double")
    return format(value, ".17g")


def prepare_input(payload, fields, keys, cluster_type, native_missing=False, decimal_roundtrip=False):
    _, rows = read_csv(payload, keys)
    normalized, group_codes, complete = {}, {}, []
    for i, (key, row) in enumerate(rows.items(), start=1):
        y, x = (numeric(row[fields[role]], native_missing, decimal_roundtrip) for role in ("outcome", "predictor"))
        cluster = row[fields["cluster"]]
        if cluster == "" or native_missing and cluster_type != "string" and re.fullmatch(r"\.[a-z]?", cluster):
            group = None
        else:
            group = cluster if cluster_type == "string" else Decimal(cluster)
        cluster_id = "." if group is None else group_codes.setdefault(group, len(group_codes) + 1)
        normalized[key] = {"row_id": i, "y": y, "x": x, "cluster_id": cluster_id}
        if y != "." and x != "." and cluster_id != ".":
            complete.append(i)
    return encode_csv(("row_id", "y", "x", "cluster_id"), normalized), list(rows), complete


def authorized_input(ledger, sql, actor, body):
    session = session_for(sql, actor, body.session_id)
    if body.selector.destination != "local":
        raise Problem(403, "ACCESS_DENIED", "Stata computation requires a local destination")
    grant = effective_grant(sql, actor, body.session_id, body.grant_id, body.snapshot_id, "compute")
    dataset, snapshot, manifest = load_snapshot(sql, actor, body.snapshot_id)
    if body.mode == "formal":
        from argoism.runs import assert_authority
        assert_authority(sql, body.snapshot_id)
        if manifest.schema_version == 3:
            from argoism.research_lineage import verify_sources
            verify_sources(ledger, sql, actor, manifest)
    formatted = manifest.schema_version in (2,3) and manifest.storage_format == "parquet"
    if (not formatted and dataset["asset_type"] != "csv") or not manifest.key_fields:
        raise Problem(422, "STATA_REQUIRES_CSV", "The OLS template requires a published analysis panel")
    payload, row_count, _ = materialize(ledger, sql, actor, body, grant)
    if not row_count:
        raise Problem(422, "EMPTY_INPUT", "Authorized input is empty")
    fields = {role: getattr(body, role) for role in ("outcome", "predictor", "cluster")}
    columns = {col.physical_name: col for col in manifest.columns if col.physical_name in body.selector.columns}
    if not set(fields.values()).issubset(columns):
        raise Problem(403, "ACCESS_DENIED", "The selected variables are outside the granted columns")
    numeric_types = ("integer", "decimal", "float")
    if body.outcome == body.predictor or any(columns[fields[role]].physical_type not in numeric_types
                                             for role in ("outcome", "predictor")):
        raise Problem(422, "STATA_MODEL_FIELDS", "Choose distinct numeric outcome and predictor columns")
    cluster_type = columns[body.cluster].physical_type
    if cluster_type not in (*numeric_types, "string"):
        raise Problem(422, "STATA_MODEL_FIELDS", "Use a numeric or text cluster column")
    native_missing = formatted and manifest.source_format == "dta"
    prepared, keys, complete = prepare_input(payload, fields, manifest.key_fields, cluster_type, native_missing, formatted)
    data = {"template": TEMPLATE, "fields": fields, "key_fields": manifest.key_fields,
            "cluster_type": cluster_type, "input_rows": row_count, "prepared_sha256": sha(prepared),
            "view_hash": sha(payload), "dictionary_hash": manifest.dictionary_hash, "manifest_hash": snapshot["manifest_hash"],
            "source_sha256": manifest.files[0].sha256, "snapshot_version": manifest.version,
            "source_refs": [source.model_dump(mode="json") for source in manifest.source_refs] if actor.kind == "owner" else [],
            "units": {role: columns[col].unit for role, col in fields.items()},
            "eligible_sample_keys_sha256": digest(sorted(keys[i - 1] for i in complete))}
    if formatted:
        from argoism.format_service import load_data
        _, annotations = load_data(for_actor(ledger, sql, actor), manifest)
        data.update(source_sha256=annotations.get("source_sha256",manifest.files[0].sha256), transform=manifest.transform_ref,
                    native_missing=native_missing, numeric_projection="binary64_decimal_roundtrip",
                    missing_policy="exclude rows missing outcome, predictor or cluster")
    if body.exploration_run_id:
        from argoism.runs import public_run, read_run_result, run_for
        mismatch = Problem(409, "STATA_EXPLORATION_MISMATCH", "Choose a successful exploration with the same snapshot, sample and variables")
        try:
            prior = public_run(sql, run_for(sql, actor, body.exploration_run_id))
        except Problem as error:
            if error.status == 404:
                raise mismatch from None
            raise
        if (body.mode != "formal" or prior["mode"] != "exploration" or prior["state"] != "succeeded" or
            not prior.get("stata_lock") or prior["input_locks"][0]["snapshot_id"] != body.snapshot_id or
            prior["stata_lock"]["prepared_sha256"] != data["prepared_sha256"] or prior["stata_lock"]["fields"] != fields):
            raise mismatch
        try:
            result = read_run_result(ledger, sql, actor, prior["run_id"]).get("result")
        except (OSError, ValueError):
            raise mismatch from None
        except Problem as error:
            if error.code == "STORAGE_INTEGRITY":
                raise mismatch from None
            raise
        if not isinstance(result, dict) or result.get("sample_keys_sha256") != data["eligible_sample_keys_sha256"]:
            raise mismatch
        data["exploration_run_id"] = prior["run_id"]
    return session, data, prepared


def preview_value(body, data, environment):
    bound = digest({"request": body.model_dump(mode="json", exclude={"expected_preview_hash"}),
                    "input": data, "environment": environment})
    return {"preview_hash": bound, "data": data, "environment_lock": environment,
            "do_file": DO_FILE, "snapshot_id": body.snapshot_id, "selector": body.selector.model_dump(mode="json")}


def preview(ledger, header, body):
    with ledger.connection() as sql:
        actor = scoped(identity(sql, header), "run")
        _, data, _ = authorized_input(ledger, sql, actor, body)
    return preview_value(body, data, environment_lock(ledger))


def freeze_template(ledger, sql, actor, session, key, operation):
    row = sql.execute("SELECT * FROM workspaces WHERE session_id=?", (session["id"],)).fetchone()
    root = workspace_path(ledger, row)
    blob = git(root, "hash-object", "-w", "--stdin", input_bytes=DO_FILE.encode("utf-8"))
    tree = git(root, "mktree", input_bytes=f"100644 blob {blob}\t{ENTRYPOINT}\n".encode("ascii"))
    commit = git(root, "-c", "commit.gpgsign=false", "commit-tree", tree, "-m", "Freeze Argoism Stata template")
    reference = f"refs/argoism/stata/{stable_id(actor.id, 'stata.launch', key)}"
    git(root, "-c", "core.hooksPath=.git/argoism-disabled-hooks", "update-ref", reference, commit)
    frozen = store_checkpoint(ledger, sql, actor, row, session, commit, {ENTRYPOINT: DO_FILE}, operation)
    return frozen, reference


def launch(ledger, header, key, body):
    from argoism.runs import public_run, run_for, submit_for

    with ledger.connection(write=True) as sql:
        actor = scoped(identity(sql, header), "run")
        effective_grant(sql, actor, body.session_id, body.grant_id, body.snapshot_id, "compute")

        def create(operation):
            session, data, prepared = authorized_input(ledger, sql, actor, body)
            environment = environment_lock(ledger)
            previewed = preview_value(body, data, environment)
            if body.expected_preview_hash and body.expected_preview_hash != previewed["preview_hash"]:
                raise Problem(409, "STATA_PREVIEW_MISMATCH", "Review the current frozen inputs and environment")
            checkpoint, reference = freeze_template(ledger, sql, actor, session, key, operation)
            run = StataRunRequest(schema_version=1, session_id=body.session_id, checkpoint_id=checkpoint["checkpoint_id"],
                                  code_bundle_hash=checkpoint["code_bundle_hash"], mode=body.mode,
                                  entrypoint_script=ENTRYPOINT, output_paths=["result.json"], seed=None,
                                  inputs=[{"name": "analysis", "snapshot_id": body.snapshot_id,
                                           "grant_id": body.grant_id, "selector": body.selector,
                                           "view_hash": data["view_hash"], "dictionary_hash": data["dictionary_hash"]}],
                                  environment_lock=environment, requested_purpose=session["purpose"], idempotency_key=key)
            lock = {**data, "commit_id": checkpoint["commit_id"], "git_ref": reference,
                    "do_sha256": environment["template_sha256"], "preview_hash": previewed["preview_hash"]}
            result = submit_for(ledger, sql, actor, key, run, stata=(lock, prepared))
            audit(sql, actor, "stata_run_frozen", result["run_id"], operation,
                  {"snapshot_id": body.snapshot_id, "prepared_sha256": lock["prepared_sha256"], "git_ref": reference})
            return {"run_id": result["run_id"]}

        result = journal(sql, actor.id, "stata.launch", key, body.model_dump(mode="json"), create)
        return public_run(sql, run_for(sql, actor, result["run_id"]))


def verify_frozen(ledger, sql, checkpoint, source, input_path, lock):
    workspace = sql.execute("SELECT * FROM workspaces WHERE id=?", (checkpoint["workspace_id"],)).fetchone()
    root = workspace_path(ledger, workspace)
    prepared = input_path.with_name("stata-input.csv")
    if (source != DO_FILE or sha(source.encode("utf-8")) != lock["do_sha256"] or
        checkpoint["commit_id"] != lock["commit_id"] or
        git(root, "rev-parse", "--verify", lock["git_ref"], missing_ok=True) != lock["commit_id"] or
        git(root, "show", f"{lock['commit_id']}:{ENTRYPOINT}", raw=True) != source.encode("utf-8") or
        not prepared.is_file() or file_sha256(prepared) != lock["prepared_sha256"]):
        raise Problem(409, "RUN_LOCK_MISMATCH", "The frozen Stata data or Git checkpoint changed")


def model_result(root, keys, eligible, lock, native):
    try:
        n, clusters, *terms = (root / "model.tsv").read_text().split()
        n, clusters = int(n), int(clusters)
        intercept, intercept_se, p_intercept, slope, slope_se, p_slope = terms
        estimates = [float(x) for x in (intercept, intercept_se, slope, slope_se)]
        p_values = [None if x == "." else float(x) for x in (p_intercept, p_slope)]
        ids = sorted(int(item) for item in (root / "sample.csv").read_text().splitlines())
        if (ids != eligible or n != len(ids) or not 2 <= clusters <= n or
            not all(isfinite(value) for value in estimates) or min(estimates[1::2]) < 0 or
            any(value is not None and not 0 <= value <= 1 for value in p_values)):
            raise ValueError
    except (OSError, ValueError):
        raise Problem(409, "STATA_OUTPUT_INVALID", "Stata produced an invalid model or estimation sample") from None
    sample_digest = digest(sorted(keys[i - 1] for i in ids))
    if sample_digest != lock["eligible_sample_keys_sha256"]:
        raise Problem(409, "STATA_SAMPLE_MISMATCH", "Stata estimation sample differs from the authorized input")
    return {"status": "estimated", "estimator": "OLS", "intercept": True, "variance": "clustered",
            "template": TEMPLATE, "variables": lock["fields"], "units": lock["units"],
            "observations": n, "excluded": len(keys) - n, "clusters": clusters, "sample_keys_sha256": sample_digest,
            "terms": [{"name": "_cons", "coefficient": estimates[0], "std_error": estimates[1], "p_value": p_values[0]},
                      {"name": lock["fields"]["predictor"], "coefficient": estimates[2], "std_error": estimates[3],
                       "p_value": p_values[1]}],
            "native": native}


def execute(ledger, run, spec, source, input_path, stop):
    from argoism.runs import WorkStopped, analysis_process, cancellation_pending

    lock = spec["stata_lock"]
    executable, _ = find_stata(ledger)
    if file_sha256(executable) != spec["environment_lock"]["binary_sha256"]:
        raise Problem(409, "RUN_LOCK_MISMATCH", "The Stata executable changed before execution")
    original = input_path.read_bytes()
    prepared, keys, eligible = prepare_input(original, lock["fields"], lock["key_fields"], lock["cluster_type"],
                                            lock.get("native_missing", False),
                                            lock.get("numeric_projection") == "binary64_decimal_roundtrip")
    if (sha(original) != lock["view_hash"] or sha(prepared) != lock["prepared_sha256"] or
        input_path.with_name("stata-input.csv").read_bytes() != prepared):
        raise Problem(409, "RUN_LOCK_MISMATCH", "The Stata input changed before execution")

    def supervise(args, root, timeout):
        with (root / "process.log").open("wb") as log, analysis_process(
            args, root, log, env=runtime_environment(executable, root)
        ) as child:
            (root / "native.pid").write_text(str(child.pid), encoding="ascii")
            deadline = monotonic() + timeout
            while child.poll() is None:
                if stop.wait(.05) or cancellation_pending(ledger, run["id"]):
                    raise WorkStopped()
                if monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(args, timeout)
            return child.returncode

    with tempfile.TemporaryDirectory(prefix="stata-batch-", dir=input_path.parent) as directory:
        root = Path(directory)
        (root / "input.csv").write_bytes(prepared)
        try:
            native = batch(executable, root, source, invoke=supervise, timeout=spec["environment_lock"]["timeout_seconds"],
                           products=("model.tsv", "sample.csv"))
        except Problem as error:
            atomic_write(input_path.parent / "output.log", (str(error) + "\n").encode("utf-8"))
            if error.code == "STATA_COMMAND_FAILED" and any(f"r({code})" in str(error) for code in (459, 2000, 2001)):
                raise Problem(422, "STATA_NOT_ESTIMABLE", "The selected sample has insufficient variation, clusters or observations") from None
            raise
        if any(native[name] != spec["environment_lock"][name] for name in ("version", "edition")):
            raise Problem(409, "RUN_LOCK_MISMATCH", "The Stata runtime environment changed")
        result = model_result(root, keys, eligible, lock, native)
        atomic_write(input_path.parent / "output.log", canonical({"stata": native, "observations": result["observations"],
                     "clusters": result["clusters"], "excluded": result["excluded"]}).encode("utf-8"))
        return canonical(result).encode("utf-8")
