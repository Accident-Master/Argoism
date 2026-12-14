from dataclasses import dataclass, replace
import json
from pathlib import Path

from argoism.auth import full_change_access, identity, owner
from argoism.change_contracts import FileChange, MetadataChange, PatchChange, RestoreChange, change_payload
from argoism.contracts import Column, Manifest, SnapshotRef, Source
from argoism.core import Problem, audit, canonical, denied, digest, journal, now, sha, stable_id, uid
from argoism.datasets import (authority_file, consume, dictionary_hash, for_actor, insert_snapshot, load_snapshot,
                              object_reference, register_object, staged_file)
from argoism.storage import ObjectRef, corrupt
from argoism.tabular import cell, encode_csv, infer_type, invalid, read_csv


class NeedsRebase(Problem):
    def __init__(self):
        super().__init__(409, "NEEDS_REBASE", "The dataset head changed", next_action="Create and preview a new revision")


def change_actor(actor, kind):
    if kind == "restore_candidate":
        owner(actor)
    elif actor.kind != "owner" and not actor.can_change:
        raise denied()


def create_change(ledger, authorization, key, request, *, authorize_cda=None):
    with ledger.connection(write=True) as sql:
        actor = identity(sql, authorization)
        change_actor(actor, request.kind)

        dataset, _, base = load_snapshot(sql, actor, request.base_snapshot_id)
        if dataset["id"] != request.dataset_id or not full_change_access(sql, actor, base):
            raise denied(404)
        from argoism.mixed_policy import linked
        if linked(sql,request.base_snapshot_id):
            raise Problem(409,"JOINT_REQUIRED","请通过新的联合方案更新混合研究指标")
        if base.schema_version == 3:
            raise Problem(422,"RESEARCH_SCRIPT_REQUIRED","Manage a research master through a new script candidate")
        if base.schema_version == 2:
            owner(actor)
            if base.storage_format != "parquet" or request.kind not in {"file", "restore_candidate"}:
                raise Problem(422, "FEATURE_DISABLED_IN_PHASE", "Typed analysis versions support replacement and restoration")
        if isinstance(request, FileChange) and request.cda_origin:
            if authorize_cda is None:
                raise denied()
            authorize_cda(sql, actor)

        def create(operation):
            if isinstance(request, (PatchChange, MetadataChange)) and dataset["asset_type"] != "csv":
                raise Problem(422, "FEATURE_DISABLED_IN_PHASE", "Only CSV supports structured revisions")
            if isinstance(request, RestoreChange):
                _, _, target = load_snapshot(sql, actor, request.target_snapshot_id)
                if target.dataset_id != request.dataset_id or target.version >= base.version:
                    raise Problem(422, "INVALID_RESTORE", "Choose an earlier snapshot of the same dataset")
                backend = for_actor(ledger, sql, actor)
                from argoism.datasets import verify_files
                verify_files(backend, target)
            if isinstance(request, FileChange):
                backend = for_actor(ledger, sql, actor)
                upload, _ = staged_file(sql, backend, actor, request.file_token)
                expected_format = base.source_format if base.schema_version == 2 else dataset["asset_type"]
                if (Path(upload["logical_filename"]).suffix.lower() != "." + expected_format
                    or bool(upload["synthetic"]) != base.synthetic):
                    raise Problem(409, "CLASSIFICATION_MISMATCH", "Replacement format and classification must match")
                consume(sql, request.file_token)
            change_id, ts = uid(), now()
            sql.execute(
                """INSERT INTO change_revisions
                   (id,request_family_id,revision,kind,dataset_id,base_snapshot_id,payload_json,creator_id,state,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (change_id, change_id, 1, request.kind, dataset["id"], base.snapshot_id,
                 canonical(request.model_dump(mode="json", exclude_unset=True)), actor.id, "draft", ts, ts),
            )
            audit(sql, actor, "change_created", change_id, operation, {"kind": request.kind})
            return {"candidate_id": change_id, "revision": 1, "state": "draft"}

        return journal(sql, actor.id, "change.create", key, request.model_dump(mode="json", exclude_unset=True), create)


def revision(sql, actor, change_id):
    change = sql.execute("SELECT * FROM change_revisions WHERE id=?", (change_id,)).fetchone()
    if not change:
        raise denied(404)
    if actor.kind != "owner" and actor.id != change["creator_id"]:
        raise denied(404)
    change_actor(actor, change["kind"])
    return change


def review_candidate(ledger, header, change_id=None):
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        if change_id is None:
            rows = sql.execute("""SELECT c.id AS candidate_id,c.kind,c.base_snapshot_id,c.state,d.name
                                  FROM change_revisions c JOIN datasets d ON d.id=c.dataset_id
                                  WHERE d.owner_id=? AND c.state IN ('draft','validated','needs_rebase')
                                  ORDER BY c.created_at DESC,c.id""", (actor.id,))
            return {"candidates": [dict(row) for row in rows]}
        change = revision(sql, actor, change_id)
        dataset, _, manifest = load_snapshot(sql, actor, change["base_snapshot_id"])
        diff = json.loads(change["diff_ref"]) if change["diff_ref"] else None
        from argoism.research_lineage import preview_impact
        impact = preview_impact(sql,actor,manifest,diff) if diff else None
        edits = json.loads(change["payload_json"]).get("edits", []) if change["kind"] == "patch" else []
        patch = [{"key": {k: str(v) for k, v in edit["key"].items()}, "column": edit["column"],
                  "value": None if edit["value"] is None else str(edit["value"])} for edit in edits]
        published = sql.execute("""SELECT id AS snapshot_id,version,manifest_hash FROM dataset_snapshots
                                   WHERE dataset_id=? AND created_from_revision=?""", (dataset["id"], change_id)).fetchone()
        head = sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?", (dataset["id"],)).fetchone()
        return {"candidate_id": change["id"], "kind": change["kind"], "state": change["state"],
                "head_snapshot_id": head[0], "impact_hash": digest(impact), "patch": patch,
                "published": dict(published) if published else None,
                **({"research_impact":impact} if impact else {}),
                "dataset_id": dataset["id"], "name": dataset["name"], "base_version": manifest.version,
                "base_snapshot_id": manifest.snapshot_id, "bound_hash": change["validation_ref"],
                "diff_hash": digest(diff) if diff is not None else None, "diff": diff}


def revised_column(column, edits):
    before = column.model_dump(mode="json")
    after = {**before, **edits}
    if before == after:
        return column
    after["revision"] += 1
    return Column.model_validate(after)


def update_columns(columns, updates):
    known = {column.physical_name for column in columns}
    if updates.keys() - known or any(not fields.model_fields_set for fields in updates.values()):
        raise invalid("Metadata edits must name a known field and provide a value")
    return [revised_column(col, updates[col.physical_name].model_dump(mode="json", exclude_unset=True))
            if col.physical_name in updates else col for col in columns]


def update_cells(columns, rows, keys, edits):
    by_name = {col.physical_name: col.physical_type for col in columns}
    visited = set()
    for edit in edits:
        if set(edit.key) != set(keys) or edit.column not in by_name or edit.column in keys:
            raise invalid("Patch edits must identify a complete key and a non-key field")
        key = tuple(str(edit.key[field]) for field in keys)
        if key not in rows or (key, edit.column) in visited:
            raise invalid("Patch keys must exist and each cell may be edited once")
        visited.add((key, edit.column))
        raw = "" if edit.value is None else str(edit.value)
        physical = by_name[edit.column]
        if raw and physical != "string":
            inferred = infer_type([raw])
            if inferred != physical and (physical, inferred) != ("decimal", "integer"):
                raise invalid("Patch value does not match the field type")
        rows[key][edit.column] = raw


def keyed_diff(keys, before, after, old_columns, new_columns):
    changes = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        kind = "update" if old is not None and new is not None else ("insert" if new is not None else "delete")
        label_columns = new_columns if kind == "insert" else old_columns
        labels = {field: cell(value, label_columns[field]) for field, value in zip(keys, key, strict=True)}
        for name in sorted(old_columns.keys() | new_columns.keys()):
            if name in keys and kind == "update":
                continue
            old_raw, new_raw = (old or {}).get(name, ""), (new or {}).get(name, "")
            if old_raw != new_raw or kind != "update":
                changes.append({"operation": kind, "key": labels, "column": name,
                                "old": cell(old_raw, old_columns.get(name, "string")),
                                "new": cell(new_raw, new_columns.get(name, "string"))})
    return changes


def column_diff(before, after):
    changes = []
    for old, new in zip(before, after, strict=True):
        old_data, new_data = old.model_dump(), new.model_dump()
        if old_data != new_data:
            changes.append({"column": old.physical_name, "variable_id": old.variable_id,
                            "fields": {name: {"old": value, "new": new_data[name]}
                                       for name, value in old_data.items() if value != new_data[name]}})
    return changes


@dataclass(frozen=True)
class Plan:
    manifest: Manifest
    changes: dict
    content: bytes | None

    @property
    def manifest_hash(self):
        return digest(self.manifest.model_dump(mode="json"))

    @property
    def diff_hash(self):
        return digest(self.changes)

    def bound_hash(self, change):
        return digest({"candidate_id": change["id"], "revision": change["revision"], "kind": change["kind"],
                       "dataset_id": change["dataset_id"], "base_snapshot_id": change["base_snapshot_id"],
                       "payload": json.loads(change["payload_json"]), "manifest_hash": self.manifest_hash,
                       "diff_hash": self.diff_hash, "policy_revision": 1})


def plan_change(ledger, sql, actor, change):
    request = change_payload.validate_json(change["payload_json"])
    dataset, _, base = load_snapshot(sql, actor, request.base_snapshot_id)
    backend = for_actor(ledger, sql, actor)
    if base.schema_version == 2:
        from argoism.format_changes import plan_typed_change
        return plan_typed_change(ledger, sql, owner(actor), change, request, dataset, base, backend)
    file = base.files[0]
    original = backend.materialize_readonly(object_reference(file))
    columns = list(base.columns)
    objects = [file]
    sources = list(base.source_refs)
    refs = [SnapshotRef(dataset_id=base.dataset_id, snapshot_id=base.snapshot_id)]
    content = None
    changes = {"cells": [], "metadata": [], "file": None}
    if isinstance(request, MetadataChange):
        columns = update_columns(columns, request.columns_meta)
    elif isinstance(request, RestoreChange):
        _, _, target = load_snapshot(sql, actor, request.target_snapshot_id)
        if target.dataset_id != base.dataset_id:
            raise denied(404)
        objects = list(target.files)
        columns, sources = list(target.columns), list(target.source_refs)
        content = backend.materialize_readonly(object_reference(objects[0]))
        refs.append(SnapshotRef(dataset_id=target.dataset_id, snapshot_id=target.snapshot_id))
    elif isinstance(request, FileChange):
        uploader = replace(actor, id=change["creator_id"])
        upload, content = staged_file(sql, backend, uploader, request.file_token,
                                      allow_consumed=True, check_expiry=False)
        if not upload["consumed_at"] or bool(upload["synthetic"]) != base.synthetic:
            raise corrupt()
        objects = [authority_file(actor, file.logical_path, ObjectRef(sha(content), len(content)))]
        sources.append(Source(source_id=upload["file_token"], locator=upload["logical_filename"],
                              rights_note="Declared A0 replacement"))
        if request.cda_origin:
            origin = request.cda_origin
            _, _, external = load_snapshot(sql, actor, origin.external.snapshot_id)
            if external.dataset_id != origin.external.dataset_id or external.synthetic != base.synthetic:
                raise denied()
            refs.append(origin.external)
            sources.extend(external.source_refs)
            selection = origin.model_dump(include={"filled", "added"})
            sources.append(Source(source_id=origin.alignment_id, locator=f"cda:sha256:{origin.report_hash}",
                                  rights_note=canonical(selection)))
    else:
        names, rows = read_csv(original, base.key_fields)
        update_cells(columns, rows, base.key_fields, request.edits)
        content = encode_csv(names, rows)
        objects = [authority_file(actor, file.logical_path, ObjectRef(sha(content), len(content)))]
    if content is not None and dataset["asset_type"] == "csv":
        names, before = read_csv(original, base.key_fields)
        replacement_names, after = read_csv(content, base.key_fields)
        if set(names) != set(replacement_names):
            raise invalid("File revisions must retain the CSV field set")
        if isinstance(request, FileChange):
            for index, col in enumerate(columns):
                values = [row[col.physical_name] for row in after.values()]
                physical = infer_type(values) if any(values) else col.physical_type
                columns[index] = revised_column(col, {"physical_type": physical})
        changes["cells"] = keyed_diff(base.key_fields, before, after,
                                      {col.physical_name: col.physical_type for col in base.columns},
                                      {col.physical_name: col.physical_type for col in columns})
    if objects[0].sha256 != file.sha256:
        changes["file"] = {"old_sha256": file.sha256, "new_sha256": objects[0].sha256}
    changes["metadata"] = column_diff(base.columns, columns)
    if not any(changes.values()):
        raise invalid("The revision has no changes")
    manifest = Manifest(
        snapshot_id=stable_id(base.dataset_id, change["id"]), dataset_id=base.dataset_id, version=base.version + 1,
        parent_id=base.snapshot_id, data_layer=base.data_layer, synthetic=base.synthetic, grain=base.grain,
        key_fields=base.key_fields, files=objects, columns=columns, source_refs=sources, input_snapshot_refs=refs,
        transform_ref=change["id"], dictionary_hash=dictionary_hash(columns),
    )
    return Plan(manifest, changes, content if isinstance(request, (FileChange, PatchChange)) else None)


def preview_change(ledger, authorization, change_id, key):
    with ledger.connection(write=True) as sql:
        actor = identity(sql, authorization)

        change = revision(sql, actor, change_id)
        _, _, base = load_snapshot(sql, actor, change["base_snapshot_id"])
        if not full_change_access(sql, actor, base):
            raise denied(404)

        def preview(operation):
            if change["state"] not in {"draft", "validated"}:
                raise Problem(409, "INVALID_STATE", "This candidate cannot be previewed")
            plan = plan_change(ledger, sql, actor, change)
            bound = plan.bound_hash(change)
            sql.execute("""UPDATE change_revisions SET state='validated',candidate_manifest_hash=?,candidate_manifest_json=?,
                           diff_ref=?,validation_ref=?,updated_at=? WHERE id=?""",
                        (plan.manifest_hash, canonical(plan.manifest.model_dump(mode="json")),
                         canonical(plan.changes), bound, now(), change_id))
            audit(sql, actor, "change_previewed", change_id, operation, {"bound_hash": bound})
            from argoism.research_lineage import preview_impact
            impact = preview_impact(sql,actor,base,plan.changes) if actor.kind=="owner" else None
            return {"candidate_id": change_id, "state": "validated", "validation_status": "validated",
                    **({"research_impact":impact} if impact else {}),
                    "bound_hash": bound, "diff_hash": plan.diff_hash, "diff_ref": f"sha256:{plan.diff_hash}",
                    "manifest_hash": plan.manifest_hash, "diff": plan.changes}

        return journal(sql, actor.id, "change.preview", key, {"candidate_id": change_id}, preview)


def reserve_confirmation(sql, actor, change_id, key, body):
    operation_type = "change.confirm"
    expected = digest({"candidate_id": change_id, **body.model_dump(mode="json")})
    prior = sql.execute("""SELECT * FROM operation_journal
                           WHERE actor_id=? AND operation_type=? AND idempotency_key=?""",
                        (actor.id, operation_type, key)).fetchone()
    if prior:
        if prior["request_hash"] != expected:
            raise Problem(409, "IDEMPOTENCY_CONFLICT", "The key is already bound to a different request")
        return prior["id"]
    change = revision(sql, actor, change_id)
    if change["state"] == "needs_rebase":
        raise NeedsRebase()
    if change["state"] != "validated":
        raise Problem(409, "INVALID_STATE", "Preview the candidate before confirming")
    if change["base_snapshot_id"] != body.expected_base or change["validation_ref"] != body.expected_hash:
        raise Problem(409, "PREVIEW_MISMATCH", "Confirm the exact base and hash returned by preview")
    from argoism.team import require_review
    require_review(sql,change["creator_id"],change_id,body.expected_hash)
    ts, operation = now(), uid()
    sql.execute("INSERT INTO operation_journal VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (operation, actor.id, operation_type, key, expected, "pending", "prepared",
                 change_id, None, None, ts, ts))
    return operation


def publish_transaction(ledger, sql, actor, change_id, operation, body, before_commit):
    previous = sql.execute("SELECT * FROM operation_journal WHERE id=?", (operation,)).fetchone()
    if previous["state"] == "succeeded":
        return json.loads(previous["result_ref"])
    if previous["state"] == "failed":
        raise NeedsRebase()
    change = revision(sql, actor, change_id)
    if ledger.team:
        from argoism.team import require_review
        require_review(sql,change["creator_id"],change_id,body.expected_hash)
    head = sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?", (change["dataset_id"],)).fetchone()
    if not head or head["snapshot_id"] != body.expected_base:
        updated = sql.execute("""UPDATE dataset_heads SET snapshot_id=?
                                 WHERE dataset_id=? AND snapshot_id=?""",
                              (stable_id(change["dataset_id"], change_id), change["dataset_id"], body.expected_base))
        assert updated.rowcount == 0
        raise NeedsRebase()
    if change["state"] != "validated":
        raise Problem(409, "INVALID_STATE", "This candidate is no longer validated")
    plan = plan_change(ledger, sql, actor, change)
    if (plan.bound_hash(change) != body.expected_hash or change["validation_ref"] != body.expected_hash
        or plan.manifest_hash != change["candidate_manifest_hash"]
        or canonical(plan.manifest.model_dump(mode="json")) != change["candidate_manifest_json"]
        or canonical(plan.changes) != change["diff_ref"]):
        raise Problem(409, "PREVIEW_MISMATCH", "The preview changed. Preview the candidate again")

    if body.expected_impact is not None:
        from argoism.research_lineage import preview_impact
        _, _, base = load_snapshot(sql, actor, body.expected_base)
        if digest(preview_impact(sql, actor, base, plan.changes)) != body.expected_impact:
            raise Problem(409, "IMPACT_CHANGED", "下游依赖已变化，请重新预演")
    file = plan.manifest.files[0]
    backend = for_actor(ledger, sql, actor)
    if plan.manifest.schema_version == 2:
        from argoism.format_changes import seal_typed_change
        seal_typed_change(sql, backend, actor, plan)
    elif plan.content is not None:
        if backend.seal(plan.content) != object_reference(file):
            raise corrupt()
    else:
        backend.verify(object_reference(file))
    if plan.manifest.schema_version == 1:
        register_object(sql, actor, file)
    ts = now()
    sql.execute("INSERT INTO review_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (uid(), change_id, actor.id, "approved", body.expected_hash, body.expected_base, plan.diff_hash,
                 1, "owner_confirm", body.reason, ts))
    insert_snapshot(sql, backend, plan.manifest, change_id)
    updated = sql.execute("""UPDATE dataset_heads SET snapshot_id=?,updated_at=?
                             WHERE dataset_id=? AND snapshot_id=?""",
                          (plan.manifest.snapshot_id, ts, change["dataset_id"], body.expected_base)).rowcount
    if updated != 1:
        raise NeedsRebase()
    sql.execute("UPDATE change_revisions SET state='published',updated_at=? WHERE id=?", (ts, change_id))
    result = {"candidate_id": change_id, "snapshot_id": plan.manifest.snapshot_id, "version": plan.manifest.version,
              "state": "published", "manifest_hash": plan.manifest_hash}
    sql.execute("""UPDATE operation_journal SET state='succeeded',stage='committed',result_ref=?,updated_at=?
                   WHERE id=?""", (canonical(result), ts, operation))
    audit(sql, actor, "change_published", change_id, operation, {"snapshot_id": plan.manifest.snapshot_id})
    if before_commit:
        before_commit({"operation_id": operation, "candidate_id": change_id, "sha256": file.sha256})
    return result


def confirm_change(ledger, authorization, change_id, key, body, before_commit=None):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        operation = reserve_confirmation(sql, actor, change_id, key, body)
    try:
        with ledger.connection(write=True) as sql:
            actor = owner(identity(sql, authorization))
            return publish_transaction(ledger, sql, actor, change_id, operation, body, before_commit)
    except NeedsRebase:
        with ledger.connection(write=True) as sql:
            sql.execute("UPDATE change_revisions SET state='needs_rebase',updated_at=? WHERE id=? AND state='validated'",
                        (now(), change_id))
            sql.execute("""UPDATE operation_journal SET state='failed',stage='needs_rebase',error_code='NEEDS_REBASE',
                           updated_at=? WHERE id=? AND state='pending'""", (now(), operation))
        raise
