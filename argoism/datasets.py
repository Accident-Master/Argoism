import json
from pathlib import Path

from argoism.auth import can_see, catalog_columns, identity, owner
from argoism.contracts import Manifest, SnapshotFile, Source
from argoism.format_contracts import FormatManifest
from argoism.core import audit, canonical, denied, digest, journal, now, relative_path, sha, stable_id, uid, Problem
from argoism.storage import DvcBackend, ObjectRef, corrupt
from argoism.research_identity import bind_columns
from argoism.tabular import columns_for, invalid, read_csv


def classification(access_tier):
    if access_tier != "A0":
        raise Problem(403, "CONSENT_RESTRICTED", "Only A0 data is admitted")


def for_actor(ledger, sql, actor):
    principal = sql.execute("SELECT space_config_json FROM principals WHERE id=?",
                            (actor.delegator_id or actor.id,)).fetchone()
    config = json.loads(principal["space_config_json"])
    root = ledger.root.joinpath(*relative_path(config["data_root"]).parts).resolve()
    if not root.is_relative_to(ledger.root):
        raise Problem(422, "INVALID_PATH", "Data root leaves the instance")
    return DvcBackend(root, actor.namespace, "standard")


def may_stage(actor):
    if actor.kind != "owner" and not actor.can_change:
        raise denied()


def stage(ledger, authorization, key, filename, body, synthetic):
    if not filename or len(filename) > 180 or len(relative_path(filename).parts) != 1:
        raise Problem(422, "INVALID_PATH", "Use a filename")
    suffix = Path(filename).suffix.lower()
    if suffix not in {".csv", ".dta", ".xlsx", ".parquet", ".jsonl"}:
        raise Problem(422, "UNSUPPORTED_FORMAT", "Use CSV, DTA, XLSX, Parquet or JSONL")
    digest_bytes = sha(body)
    with ledger.connection(write=True) as sql:
        actor = identity(sql, authorization)
        may_stage(actor)
        if suffix in {".xlsx", ".parquet", ".jsonl"}:
            owner(actor)
        backend = for_actor(ledger, sql, actor)

        def write(operation):
            token = stable_id(actor.id, "stage", key)
            relative = backend.stage(token, body)
            ts = now()
            sql.execute("INSERT INTO staged_uploads VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (token, actor.id, filename, relative, digest_bytes, len(body), "A0", synthetic,
                         now(86400), None, ts, ts))
            audit(sql, actor, "upload_staged", token, operation, {"size_bytes": len(body)})
            result = {"file_token": token, "sha256": digest_bytes, "size_bytes": len(body)}
            if suffix in {".xlsx", ".parquet", ".jsonl"}:
                result["source_format"] = suffix[1:]
            return result

        return journal(sql, actor.id, "upload.stage", key,
                       {"name": filename, "sha256": digest_bytes, "synthetic": synthetic}, write)


def staged_file(sql, backend, actor, token, *, allow_consumed=False, check_expiry=True):
    row = sql.execute("SELECT * FROM staged_uploads WHERE file_token=? AND uploader_id=?", (token, actor.id)).fetchone()
    if not row or (check_expiry and row["expires_at"] <= now()):
        raise denied(404)
    if row["consumed_at"] and not allow_consumed:
        raise Problem(409, "UPLOAD_CONSUMED", "The upload has already been used")
    try:
        path = backend.root.joinpath(*relative_path(row["staged_path"]).parts).resolve()
        if not path.is_relative_to(backend.root):
            raise corrupt()
        body = path.read_bytes()
    except OSError:
        raise corrupt() from None
    if len(body) != row["size_bytes"] or sha(body) != row["sha256"]:
        raise corrupt()
    return row, body


def consume(sql, file_token):
    ts = now()
    sql.execute("UPDATE staged_uploads SET consumed_at=?,updated_at=? WHERE file_token=?", (ts, ts, file_token))


def authority_file(actor, name, ref):
    return SnapshotFile(logical_path=name, object_id=stable_id(actor.namespace, "standard", ref.sha256),
                        sha256=ref.sha256, size_bytes=ref.size_bytes)


def register_object(sql, actor, item):
    ts = now()
    sql.execute(
        """INSERT INTO storage_objects VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
        (item.object_id, "dvc", item.sha256, item.sha256, item.size_bytes, actor.namespace, "standard", "sealed", ts, ts),
    )


def dictionary_hash(columns):
    return digest([column.model_dump(mode="json") for column in columns])


def insert_snapshot(sql, backend, manifest, revision_id=None):
    snapshot = manifest.snapshot_id
    body = manifest.model_dump(mode="json")
    ts = now()
    sql.execute("INSERT INTO dataset_snapshots VALUES (?,?,?,?,?,?,?,?,?,?)",
                (snapshot, manifest.dataset_id, manifest.version, manifest.parent_id, digest(body),
                 canonical(body), manifest.dictionary_hash, revision_id, ts, ts))
    bind_columns(sql, manifest.dataset_id, snapshot, body["columns"])
    for file in manifest.files:
        backend.pin(sql, snapshot, file.logical_path, file.object_id, file.file_role)
    for column in manifest.columns:
        sql.execute("INSERT INTO catalog_search_index VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uid(), manifest.dataset_id, snapshot, column.variable_id, column.physical_name,
                     canonical(column.aliases), column.unit, column.definition, manifest.dictionary_hash,
                     manifest.access_tier, manifest.synthetic, ts))


def import_dataset_in_tx(sql, ledger, actor, key, request, *, before_publish=None, after_insert=None,
                         journal_op="dataset.import", journal_payload=None, audit_action="dataset_imported"):
    """Transactional D1 import helper shared by legacy /datasets/import and atomic R5 admitted imports."""
    classification(request.access_tier)
    if request.data_layer in ("D2", "D3"):
        raise Problem(422, "LAYER_REQUIRES_CONSTRUCTION", "Use research construction or an authorized analysis view")
    backend = for_actor(ledger, sql, actor)

    def publish(operation):
        upload, body = staged_file(sql, backend, actor, request.file_token)
        if upload["synthetic"] != request.synthetic:
            raise Problem(409, "CLASSIFICATION_MISMATCH", "Import classification must match the upload")
        asset_type = Path(upload["logical_filename"]).suffix.lower().removeprefix(".")
        if asset_type not in {"csv", "dta"}:
            raise Problem(422, "FORMAT_PREVIEW_REQUIRED", "Preview and confirm this format before publishing")
        dataset_id, snapshot_id = uid(), uid()
        keys, columns = [], []
        if asset_type == "csv":
            if request.grain != "panel" or request.key_spec is None:
                raise invalid("CSV requires panel grain and a key specification")
            keys = request.key_spec.key_fields
            if len(set(keys)) != len(keys):
                raise invalid("Key fields must be unique")
            names, rows = read_csv(body, keys)
            columns = columns_for(dataset_id, names, rows, request.columns_meta)
        elif request.grain != "opaque" or request.data_layer != "D0" or request.key_spec or request.columns_meta:
            raise Problem(422, "FEATURE_DISABLED_IN_PHASE", "DTA supports D0 original registration only")

        dict_hash = dictionary_hash(columns)
        pre_obj = SnapshotFile(
            logical_path=upload["logical_filename"],
            object_id=stable_id(actor.namespace, "standard", upload["sha256"]),
            sha256=upload["sha256"],
            size_bytes=len(body),
        )
        if before_publish is not None:
            before_publish(sql, actor, upload, body, pre_obj, dict_hash, len(columns))

        obj = authority_file(actor, upload["logical_filename"], backend.seal(body))
        register_object(sql, actor, obj)
        manifest = Manifest(snapshot_id=snapshot_id, dataset_id=dataset_id, version=1, parent_id=None,
                            data_layer=request.data_layer, synthetic=request.synthetic, grain=request.grain,
                            key_fields=keys, files=[obj], columns=columns, dictionary_hash=dict_hash,
                            source_refs=[Source(source_id=upload["file_token"], locator=upload["logical_filename"],
                                                rights_note=request.source_note)])
        manifest_hash = digest(manifest.model_dump(mode="json"))
        ts = now()
        sql.execute("INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (dataset_id, actor.id, actor.namespace, actor.namespace, actor.namespace, request.name,
                     asset_type, request.data_layer, "A0", request.synthetic, request.grain, canonical(keys),
                     "active", ts, ts))
        insert_snapshot(sql, backend, manifest)
        inserted = sql.execute("INSERT INTO dataset_heads VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                               (dataset_id, snapshot_id, ts, ts)).rowcount
        if inserted != 1:
            raise Problem(409, "VERSION_CONFLICT", "The dataset already has a head")
        consume(sql, request.file_token)
        result = {"dataset_id": dataset_id, "snapshot_id": snapshot_id,
                  "dictionary_hash": manifest.dictionary_hash, "manifest_hash": manifest_hash}
        if after_insert is not None:
            extra = after_insert(sql, actor, dataset_id, snapshot_id, manifest, manifest_hash)
            if isinstance(extra, dict):
                result.update(extra)
        audit(sql, actor, audit_action, dataset_id, operation,
              {"snapshot_id": snapshot_id, "data_sha256": obj.sha256})
        return result

    j_payload = journal_payload if journal_payload is not None else request.model_dump(mode="json")
    return journal(sql, actor.id, journal_op, key, j_payload, publish)


def import_dataset(ledger, authorization, key, request):
    classification(request.access_tier)
    if request.data_layer in ("D2", "D3"):
        raise Problem(422, "LAYER_REQUIRES_CONSTRUCTION", "Use research construction or an authorized analysis view")
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        return import_dataset_in_tx(sql, ledger, actor, key, request)


def load_snapshot(sql, actor, snapshot_id):
    row = sql.execute("SELECT * FROM dataset_snapshots WHERE id=?", (snapshot_id,)).fetchone()
    if not row:
        raise denied(404)
    dataset = sql.execute("SELECT * FROM datasets WHERE id=?", (row["dataset_id"],)).fetchone()
    if not can_see(sql, actor, dataset, snapshot_id):
        raise denied(404)
    try:
        raw = json.loads(row["manifest_json"])
        if raw.get("schema_version") == 3:
            from argoism.research_contracts import ResearchManifest
            model = ResearchManifest
        else:
            model = FormatManifest if raw.get("schema_version") == 2 else Manifest
        manifest = model.model_validate(raw)
    except (ValueError, AttributeError):
        raise corrupt() from None
    if digest(manifest.model_dump(mode="json")) != row["manifest_hash"]:
        raise corrupt()
    pinned = {(item["logical_path"], item["file_role"]): item for item in sql.execute(
        """SELECT f.logical_path,f.file_role,o.* FROM snapshot_files f JOIN storage_objects o ON o.id=f.object_id
           WHERE f.snapshot_id=?""", (snapshot_id,))}
    if (len(pinned) != len(manifest.files) or manifest.snapshot_id != row["id"] or manifest.dataset_id != row["dataset_id"]
        or manifest.version != row["version"] or manifest.parent_id != row["parent_id"]
        or dictionary_hash(manifest.columns) != row["dictionary_hash"] or
        manifest.dictionary_hash != row["dictionary_hash"]):
        raise corrupt()
    for file in manifest.files:
        relative_path(file.logical_path)
        item = pinned.get((file.logical_path, file.file_role))
        if (not item or item["id"] != file.object_id or item["sha256"] != file.sha256
            or item["size_bytes"] != file.size_bytes or item["security_domain"] != actor.namespace
            or item["retention_domain"] != "standard" or item["backend_type"] != "dvc"
            or item["backend_ref"] != file.sha256 or item["state"] != "sealed"):
            raise corrupt()
    if manifest.schema_version in (2,3):
        for ref in manifest.input_snapshot_refs:
            source = sql.execute("""SELECT d.* FROM dataset_snapshots s JOIN datasets d ON d.id=s.dataset_id
                                    WHERE s.id=? AND d.id=?""", (ref.snapshot_id, ref.dataset_id)).fetchone()
            expected_layer = "D0" if manifest.schema_version == 2 else "D1"
            if (not source or source["data_layer"] != expected_layer or source["namespace_id"] != actor.namespace
                or source["security_domain"] != actor.namespace or source["owner_id"] != dataset["owner_id"]
                or (manifest.schema_version == 2 and bool(source["synthetic"]) != manifest.synthetic)
                or (source["synthetic"] and not manifest.synthetic)):
                raise corrupt()
    return dataset, row, manifest


def object_reference(file):
    return ObjectRef(file.sha256, file.size_bytes)


def verify_files(backend, manifest):
    for item in manifest.files:
        backend.verify(object_reference(item))


def describe(ledger, authorization, snapshot_id):
    with ledger.connection() as sql:
        actor = identity(sql, authorization)
        dataset, row, manifest = load_snapshot(sql, actor, snapshot_id)
        verify_files(for_actor(ledger, sql, actor), manifest)
        permitted = catalog_columns(sql, actor, snapshot_id, describe=True)
        result = manifest.model_dump(mode="json")
        if permitted is not None:
            result["columns"] = [col for col in result["columns"] if col["physical_name"] in permitted]
            result["source_refs"] = []
            if manifest.schema_version in (2,3):
                result.update(files=[], input_snapshot_refs=[], transform_config={})
            if manifest.schema_version == 3:
                for key in ("recipe_hash","lock_hash","content_hash"):
                    result.pop(key)
        return {**result, "name": dataset["name"], "asset_type": dataset["asset_type"],
                "manifest_hash": row["manifest_hash"]}


def history(ledger, authorization, dataset_id):
    with ledger.connection() as sql:
        actor = owner(identity(sql, authorization))
        head = sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?", (dataset_id,)).fetchone()
        if not head:
            raise denied(404)
        dataset, _, _ = load_snapshot(sql, actor, head[0])
        versions = sql.execute("""SELECT id AS snapshot_id,version,dictionary_hash,created_at
                                  FROM dataset_snapshots WHERE dataset_id=? ORDER BY version DESC""", (dataset_id,))
        return {"name": dataset["name"], "head_snapshot_id": head[0], "versions": [dict(row) for row in versions]}


def catalog(ledger, authorization, query, cursor):
    with ledger.connection() as sql:
        actor = identity(sql, authorization)
        if actor.kind != "owner" and "catalog" not in actor.scopes:
            raise denied()
        if actor.kind == "owner":
            assets = sql.execute(
                """SELECT d.*,h.snapshot_id FROM datasets d JOIN dataset_heads h ON h.dataset_id=d.id
                   WHERE d.owner_id=? ORDER BY d.name,d.id""", (actor.id,))
        else:
            assets = sql.execute(
                """SELECT d.*,b.snapshot_id FROM datasets d JOIN session_bindings b ON b.dataset_id=d.id
                   WHERE b.session_id=? ORDER BY d.name,d.id""", (actor.session_id,))
        needle = query.strip().casefold()
        matches = []
        for asset in assets:
            snapshot_id = asset["snapshot_id"]
            if not can_see(sql, actor, asset, snapshot_id):
                continue
            summary = {"dataset_id": asset["id"], "name": asset["name"], "snapshot_id": snapshot_id,
                       "asset_type": asset["asset_type"], "data_layer": asset["data_layer"]}
            cols = sql.execute("SELECT * FROM catalog_search_index WHERE snapshot_id=? ORDER BY variable_name",
                               (snapshot_id,)).fetchall()
            permitted = catalog_columns(sql, actor, snapshot_id)
            if not cols and needle in asset["name"].casefold():
                matches.append(summary)
            for col in cols:
                if permitted is not None and col["variable_name"] not in permitted:
                    continue
                aliases = json.loads(col["aliases_json"])
                if any(needle in field.casefold() for field in [asset["name"], col["variable_name"], *aliases]):
                    matches.append({**summary, "variable_id": col["variable_id"], "variable_name": col["variable_name"],
                                    "aliases": aliases, "unit": col["unit"], "definition": col["definition"],
                                    "dictionary_hash": col["dictionary_hash"]})
        end = cursor + 50
        return {"matches": matches[cursor:end], "next_cursor": end if len(matches) > end else None}
