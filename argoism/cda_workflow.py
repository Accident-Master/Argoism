from datetime import datetime, timedelta

from argoism.access import create_grant, create_session, effective_grant, materialize, workspace_path
from argoism.access_contracts import Checkpoint, Grant, Selector, Session
from argoism.auth import identity, owner
from argoism.cda import authorized_report, index_rows, invalid, normalized_key, snapshot_pair
from argoism.change_contracts import CDAOrigin, FileChange
from argoism.changes import create_change
from argoism.checkpoints import checkpoint
from argoism.contracts import SnapshotRef
from argoism.core import Problem, audit, denied, digest, journal, sha, stable_id
from argoism.datasets import for_actor, load_snapshot, object_reference, stage
from argoism.run_contracts import RunInput, RunRequest
from argoism.runs import assert_authority, submit
from argoism.storage import atomic_write
from argoism.tabular import encode_csv, read_csv


def context(ledger, header, key, operation, payload):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        def reserve(operation_id):
            identifier = stable_id(actor.id, operation, key)
            audit(sql, actor, operation, identifier, operation_id, {"request_hash": digest(payload)})
            return {"id": identifier}
        saved = journal(sql, actor.id, operation, key, payload, reserve)
        return actor.id, saved["id"]


def session_expiry(ledger, session_id):
    with ledger.connection() as sql:
        created = sql.execute("SELECT created_at FROM research_sessions WHERE id=?", (session_id,)).fetchone()[0]
    return (datetime.fromisoformat(created) + timedelta(days=1)).isoformat()


def ref(manifest):
    return SnapshotRef(dataset_id=manifest.dataset_id, snapshot_id=manifest.snapshot_id)


def start_access(ledger, header, key, body):
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        pair = [load_snapshot(sql, actor, identifier)[2] for identifier in snapshot_pair(body)]
        if pair[0].dataset_id == pair[1].dataset_id or any(not item.key_fields for item in pair):
            raise invalid("Choose two separate CSV panel assets")
    actor_id, operation = context(ledger, header, key, "cda.access_requested", body.model_dump())
    purpose = "CDA alignment and comparison"
    session = create_session(ledger, header, operation, Session(purpose=purpose, bindings=[ref(m) for m in pair]))
    session_id = session["session_id"]
    result = {**body.model_dump(), "session_id": session_id}
    for role, manifest in zip(("authority", "external"), pair, strict=True):
        selector = Selector(columns=[col.physical_name for col in manifest.columns], purpose=purpose, destination="local")
        request = Grant(principal_id=actor_id, session_id=session_id, snapshot_id=manifest.snapshot_id,
                        capability="download", selector=selector, purpose=purpose, destination="local",
                        expires_at=session_expiry(ledger, session_id))
        grant = create_grant(ledger, header, stable_id(operation, role), request)
        result[f"{role}_grant_id"] = grant["grant_id"]
    return result


def expected(report, body):
    if report["report_hash"] != body.expected_report_hash:
        raise Problem(409, "CDA_REPORT_CHANGED", "Review the authorized difference report again")


def adoption_bytes(sql, ledger, actor, record, left, right, report, body):
    if left.manifest.synthetic != right.manifest.synthetic:
        raise invalid("Both sources must have the same synthetic classification for adoption")
    names = [pair["authority_field"] for pair in record["keys"]]
    key_columns = left.columns

    def adoption_key(item):
        if set(item) != set(names):
            raise invalid("Adoption keys must match the authority key fields")
        return normalized_key(item, names, key_columns)

    fills = {(adoption_key(item.key), item.measure) for item in body.fill}
    additions = {adoption_key(item) for item in body.add}
    if len(fills) != len(body.fill) or len(additions) != len(body.add):
        raise invalid("Select each cell or new row at most once")
    if not fills and not additions:
        raise invalid("Select at least one fill or new row")
    base = left.manifest
    original = for_actor(ledger, sql, actor).materialize_readonly(object_reference(base.files[0]))
    columns, rows = read_csv(original, names)
    authority = index_rows(rows.values(), names, key_columns)
    if additions & authority.keys():
        raise invalid("The selected new key already exists in the authority snapshot")
    applied_fills = set()
    applied_additions = set()
    for cell in report["rows"]:
        if cell["converted_external"] is None:
            continue
        key = adoption_key(cell["key"])
        measure = cell["measure"]
        if cell["state"] == "authority_missing" and (key, measure) in fills:
            row = authority.get(key)
            if row is None or row[measure]:
                raise invalid("CDA fill may only replace a missing authority value")
            row[measure] = cell["converted_external"]
            applied_fills.add((key, measure))
        elif cell["state"] == "external_only" and key in additions:
            row = rows.setdefault(key, {**dict.fromkeys(columns, ""), **cell["key"]})
            row[measure] = cell["converted_external"]
            applied_additions.add(key)
    if applied_fills != fills or applied_additions != additions:
        raise invalid("Each selection must be a visible missing cell or a new external row")
    return encode_csv(columns, rows)


def adopt(ledger, header, key, identifier, body):
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        record, left, right, report = authorized_report(ledger, sql, actor, identifier, body)
        expected(report, body)
        payload = adoption_bytes(sql, ledger, actor, record, left, right, report, body)
    _, operation = context(ledger, header, key, "cda.adoption_requested",
                           {"alignment_id": identifier, **body.model_dump()})
    staged = stage(ledger, header, stable_id(operation, "stage"), "cda-replacement.csv", payload, left.manifest.synthetic)
    origin = CDAOrigin(alignment_id=identifier, report_hash=report["report_hash"], external=ref(right.manifest),
                       filled=body.fill, added=body.add)
    change = FileChange(kind="file", dataset_id=left.manifest.dataset_id, base_snapshot_id=left.manifest.snapshot_id,
                        file_token=staged["file_token"], reason=body.reason, cda_origin=origin)
    def verify(sql, actor):
        expected(authorized_report(ledger, sql, actor, identifier, body)[3], body)
    return create_change(ledger, header, operation, change, authorize_cda=verify)


def analysis_source(definition):
    city, start, end = repr(definition["city"]), repr(definition["from_year"]), repr(definition["to_year"])
    return f'''import csv
import decimal
import json
import sys

with open(sys.argv[1], encoding="utf-8", newline="") as source:
    values = {{}}
    count = 0
    max_year = None
    for row in csv.DictReader(source):
        if row["gdp"] and row["population"] and decimal.Decimal(row["population"]) > 0:
            year = int(row["year"])
            count += 1
            max_year = year if max_year is None else max(max_year, year)
            derived = decimal.Decimal(row["gdp"]) * 10000 / decimal.Decimal(row["population"])
            if row["city"] == {city} and year in ({start}, {end}):
                values[year] = derived
    before = values.get({start})
    after = values.get({end})
    effect = str(after - before) if before is not None and after is not None else None
with open(sys.argv[2], "w", encoding="utf-8") as target:
    json.dump({{"observations": count, "max_year": max_year, "city": {city},
                "from_year": {start}, "to_year": {end}, "effect_yuan_per_person": effect,
                "before_yuan_per_person": str(before) if before is not None else None,
                "after_yuan_per_person": str(after) if after is not None else None}}, target)
'''


def analysis_plan(ledger, sql, actor, identifier, body):
    record, left, right, report = authorized_report(ledger, sql, actor, identifier, body)
    expected(report, body)
    definition = record["analysis"]
    if not definition:
        raise invalid("Confirm an analysis definition before submitting")
    fields = (definition["numerator"], definition["denominator"])
    per_measure = {row["authority_field"]: row for row in record["measures"]}
    keys = record["keys"]
    selected = None
    if body.mode == "formal":
        _, _, source = load_snapshot(sql, actor, body.expected_snapshot_id)
        if source.dataset_id != left.manifest.dataset_id:
            raise Problem(409, "CANONICAL_REQUIRED", "Choose the current authority snapshot")
        assert_authority(sql, source.snapshot_id)
        dictionary = {col.physical_name: col for col in source.columns}
        for field in fields:
            col = dictionary.get(field)
            prior = per_measure[field]
            if not col or (col.unit, col.definition) != (prior["authority_unit"], prior["authority_definition"]):
                raise Problem(409, "CDA_MAPPING_CHANGED", "Confirm a new mapping for the revised dictionary")
        if set(source.key_fields) != {pair["authority_field"] for pair in keys}:
            raise Problem(409, "CDA_MAPPING_CHANGED", "Authority keys changed")
        for name in source.key_fields:
            pinned, current = left.columns[name], dictionary[name]
            if any(getattr(pinned, attr) != getattr(current, attr)
                   for attr in ("physical_type", "unit", "definition", "missing_semantics")):
                raise Problem(409, "CDA_MAPPING_CHANGED", f"Authority key semantics changed: {name}")
        field_names = [*[pair["authority_field"] for pair in keys], *fields]
        selector = left.selector.model_copy(update={"columns": field_names})
    else:
        source = right.manifest
        if body.expected_snapshot_id != source.snapshot_id:
            raise invalid("Exploration requires the confirmed external snapshot")
        field_names = [*[pair["external_field"] for pair in keys], *[per_measure[field]["external_field"] for field in fields]]
        selector = right.selector.model_copy(update={"columns": field_names})
        accepted = {}
        for cell in report["rows"]:
            if cell["measure"] in fields and cell["state"] in ("exact", "within_tolerance"):
                key = tuple(cell["key"][pair["authority_field"]] for pair in keys)
                accepted.setdefault(key, {})[cell["measure"]] = cell["converted_external"]
        selected = {key: values for key, values in accepted.items() if len(values) == len(fields)}
    policy = "published_authority" if selected is None else "external_pairs_within_confirmed_tolerance"
    lock = {"alignment_id": identifier, "mapping_hash": report["mapping_hash"], "report_hash": report["report_hash"],
            "definition": definition, "definition_hash": digest(definition), "input_policy": policy,
            "source": {"dataset_id": source.dataset_id, "snapshot_id": source.snapshot_id, "version": source.version,
                       "source_sha256": source.files[0].sha256, "dictionary_hash": source.dictionary_hash},
            "field_lineage": {"gdp_per_capita": {"formula": "gdp_亿元 * 10000 / population_万人",
                                               "source_fields": field_names[2:]}}}

    def normalize(payload, manifest):
        _, rows = read_csv(payload, manifest.key_fields)
        normalized = {}
        for row in rows.values():
            city, year = (row[name] for name in field_names[:2])
            rowkey = (city, str(int(year)))
            if selected is None:
                gdp, pop = (row[field] for field in field_names[2:])
            elif rowkey in selected:
                gdp, pop = (selected[rowkey][field] for field in fields)
            else:
                continue
            normalized[rowkey] = {"city": city, "year": year, "gdp": gdp, "population": pop}
        return encode_csv(("city", "year", "gdp", "population"), normalized), len(normalized)
    return source, selector, definition, lock, normalize


def launch(ledger, header, key, identifier, body):
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        source, selector, definition, lock, normalize = analysis_plan(ledger, sql, actor, identifier, body)
    actor_id, operation = context(ledger, header, key, "cda.analysis_requested",
                                  {"alignment_id": identifier, **body.model_dump()})
    purpose = "CDA GDP per capita"
    active = create_session(ledger, header, operation, Session(purpose=purpose, bindings=[ref(source)]))
    session_id = active["session_id"]
    selector = selector.model_copy(update={"purpose": purpose})
    grant_body = Grant(principal_id=actor_id, session_id=session_id, snapshot_id=source.snapshot_id,
                       capability="compute", selector=selector, purpose=purpose, destination=selector.destination,
                       expires_at=session_expiry(ledger, session_id))
    grant_id = create_grant(ledger, header, stable_id(operation, "compute"), grant_body)["grant_id"]
    filename = "cda_per_capita.py"
    script = workspace_path(ledger, active) / filename
    content = analysis_source(definition).encode("utf-8")
    atomic_write(script, content, replace=False)
    if script.read_bytes() != content:
        raise Problem(409, "CDA_RECIPE_CHANGED", "Frozen analysis code differs from the confirmed definition")
    frozen = checkpoint(ledger, header, stable_id(operation, "checkpoint"), Checkpoint(workspace_id=active["workspace_id"]))
    input_lock = {"name": "aligned_panel", "snapshot_id": source.snapshot_id, "grant_id": grant_id,
                  "selector": selector, "dictionary_hash": source.dictionary_hash}
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        grant = effective_grant(sql, actor, session_id, grant_id, source.snapshot_id, "compute")
        material = RunInput(**input_lock, view_hash="0" * 64)
        payload, _, _ = materialize(ledger, sql, actor, material, grant)
    normalized, _ = normalize(payload, source)
    request = RunRequest(schema_version=1, session_id=session_id, checkpoint_id=frozen["checkpoint_id"],
                         code_bundle_hash=frozen["code_bundle_hash"], mode=body.mode, entrypoint_script=filename,
                         inputs=[RunInput(**input_lock, view_hash=sha(normalized))],
                         environment_lock=frozen["environment_lock"], output_paths=["result.json"],
                         requested_purpose=purpose, seed=None, idempotency_key=operation)
    def verify(sql, actor):
        _, _, _, current, transform = analysis_plan(ledger, sql, actor, identifier, body)
        if current != lock:
            raise Problem(409, "CDA_REPORT_CHANGED", "Review the analysis lock again")
        return transform, lock
    return submit(ledger, header, operation, request, prepare_transform=verify)
