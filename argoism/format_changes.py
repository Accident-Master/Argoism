from dataclasses import dataclass, replace

from argoism.change_contracts import FileChange, RestoreChange
from argoism.changes import Plan
from argoism.contracts import SnapshotRef, Source
from argoism.core import Problem, sha, stable_id
from argoism.datasets import authority_file, load_snapshot, object_reference, register_object, staged_file, verify_files
from argoism.format_contracts import FormatFile, FormatSource
from argoism.format_service import Original, json_cell, load_data, prepare, store_original
from argoism.storage import ObjectRef, corrupt


@dataclass(frozen=True)
class TypedPlan(Plan):
    original: Original | None
    request: FormatSource | None
    streams: dict[str, bytes]


def keyed(table, keys, metadata):
    missing = metadata.get('stata', {}).get('missing', {})
    rows = {}
    for index, row in enumerate(table.to_pylist()):
        for name, codes in missing.items():
            if str(index) in codes:
                row[name] = codes[str(index)]
        key = tuple(row[name] for name in keys)
        if key in rows:
            raise corrupt()
        rows[key] = row
    return rows


def differences(keys, left, right):
    cells = []
    for key in sorted(set(left) | set(right)):
        before, after = left.get(key), right.get(key)
        location = {name: json_cell(value) for name, value in zip(keys, key, strict=True)}
        if before is None or after is None:
            cells.append({'key':location, 'column':None, 'old':None if before is None else {k:json_cell(v) for k,v in before.items()},
                          'new':None if after is None else {k:json_cell(v) for k,v in after.items()},
                          'operation':'insert' if before is None else 'delete'})
        else:
            cells.extend({'key':location, 'column':name, 'old':json_cell(value), 'new':json_cell(after[name])}
                         for name, value in before.items() if name not in keys and value != after[name])
    return cells


def partition_changes(before, after):
    left = {obj.logical_path: obj for obj in before if obj.file_role == 'authority'}
    right = {obj.logical_path: obj for obj in after if obj.file_role == 'authority'}
    return [{'path': path, 'year': (right.get(path) or left[path]).partition_value,
             'old': left[path].model_dump() if path in left else None, 'new': right[path].model_dump() if path in right else None,
             'reused': path in left and path in right and left[path] == right[path]}
            for path in sorted(set(left) | set(right))]


def plan_typed_change(ledger, sql, actor, change, request, asset, base, backend):
    left, prior_meta = load_data(backend, base)
    original, source_request, streams = None, None, {}
    if isinstance(request, RestoreChange):
        _, _, target = load_snapshot(sql, actor, request.target_snapshot_id)
        if target.dataset_id != base.dataset_id or target.version >= base.version or target.schema_version != 2:
            raise Problem(422, 'INVALID_RESTORE', 'Choose a compatible earlier version of this dataset')
        right, next_meta = load_data(backend, target)
    elif isinstance(request, FileChange) and not request.cda_origin:
        uploader = replace(actor, id=change['creator_id'])
        upload, content = staged_file(sql, backend, uploader, request.file_token, allow_consumed=True, check_expiry=False)
        if not upload['consumed_at'] or bool(upload['synthetic']) != base.synthetic:
            raise corrupt()
        source_request = FormatSource(file_token=request.file_token, name=asset['name'], synthetic=base.synthetic,
                                      source_note=request.reason, options=base.transform_config)
        original = Original(base.source_format, upload['logical_filename'], content, None)
        planned = prepare(ledger, original, source_request)
        right, next_meta = planned.table, planned.annotations
        if right is None or not right.schema.equals(left.schema):
            raise Problem(422, 'FORMAT_SCHEMA_CHANGED', 'A replacement must preserve field order, types and precision')
        d0_ref = SnapshotRef(dataset_id=stable_id(change['id'], 'original.dataset'), snapshot_id=stable_id(change['id'], 'original.snapshot'))
        objects = []
        for path, year, data in planned.files:
            stored = authority_file(actor, path, ObjectRef(sha(data), len(data)))
            objects.append(FormatFile(**stored.model_dump(exclude={'file_role'}), partition_value=year,
                                      file_role='metadata' if path == 'metadata.json' else 'authority'))
            streams[path] = data
        target = base.model_copy(update={'files': objects, 'row_count': right.num_rows, 'input_snapshot_refs': [d0_ref],
                                         'source_refs': [Source(source_id=d0_ref.snapshot_id, locator=original.name,
                                                                rights_note=request.reason)]})
    else:
        raise Problem(422, 'FEATURE_DISABLED_IN_PHASE', 'Typed datasets support replacement and restoration')
    if right is None or not right.schema.equals(left.schema):
        raise Problem(422, 'FORMAT_SCHEMA_CHANGED', 'The target has a different typed schema')
    target = target.model_copy(update={'snapshot_id':stable_id(base.dataset_id,change['id']),
                                       'version':base.version+1,'parent_id':base.snapshot_id})
    cells = differences(base.key_fields, keyed(left, base.key_fields, prior_meta), keyed(right, base.key_fields, next_meta))
    changed_parts = partition_changes(base.files, target.files)
    changes = {'cells':cells, 'partitions':changed_parts, 'metadata':[], 'file':None}
    if prior_meta != next_meta:
        changes['metadata'] = [{'kind':'source_or_semantics', 'old_source_sha256':prior_meta['source_sha256'],
                                'new_source_sha256':next_meta['source_sha256']}]
    if isinstance(request, FileChange) and not cells and prior_meta == next_meta:
        raise Problem(422, 'FORMAT_INVALID', 'The replacement has no changes')
    return TypedPlan(target, changes, None, original, source_request, streams)


def seal_typed_change(sql, backend, actor, plan):
    if plan.original:
        store_original(sql, backend, actor, plan.original, plan.request, planned=plan.manifest.input_snapshot_refs[0])
        for item in plan.manifest.files:
            if backend.seal(plan.streams[item.logical_path]) != object_reference(item):
                raise corrupt()
            register_object(sql, actor, item)
    else:
        verify_files(backend, plan.manifest)
