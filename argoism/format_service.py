from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import json
from pathlib import Path

import pyarrow as pa
from pyarrow import compute
import pyarrow.parquet as pq

from argoism.auth import identity, owner
from argoism.contracts import Manifest, SnapshotRef, Source
from argoism.core import Problem, audit, canonical, digest, journal, now, sha, stable_id, uid
from argoism.datasets import authority_file, classification, consume, dictionary_hash, for_actor, insert_snapshot, load_snapshot, object_reference, register_object, staged_file
from argoism.format_contracts import FormatFile, FormatManifest, TypedColumn
from argoism.format_io import VERSION, classify, load_table, refused, validate_keys, write_parquet
from argoism.storage import corrupt


@dataclass(frozen=True)
class Original:
    kind: str
    name: str
    content: bytes
    reference: SnapshotRef | None


@dataclass(frozen=True)
class Prepared:
    preview: dict
    table: pa.Table | None
    files: list[tuple[str, int | None, bytes]]
    annotations: dict


def scoped_original(ledger, sql, actor, request):
    backend = for_actor(ledger, sql, actor)
    if request.file_token:
        upload, content = staged_file(sql, backend, actor, request.file_token)
        kind = Path(upload['logical_filename']).suffix.lower()[1:]
        name, synthetic = upload['logical_filename'], bool(upload['synthetic'])
        ref = None
    else:
        asset, _, stored = load_snapshot(sql, actor, request.d0_snapshot_id)
        if stored.data_layer != 'D0':
            raise refused('Select an original D0 snapshot')
        kind = getattr(stored, 'source_format', asset['asset_type'])
        file = stored.files[0]
        content = backend.materialize_readonly(object_reference(file))
        name, synthetic = file.logical_path, stored.synthetic
        ref = SnapshotRef(snapshot_id=stored.snapshot_id, dataset_id=stored.dataset_id)
    if synthetic != request.synthetic:
        raise Problem(409, 'CLASSIFICATION_MISMATCH', 'The original classification must be preserved')
    if kind not in ('xlsx', 'parquet', 'jsonl', 'dta'):
        raise Problem(422, 'UNSUPPORTED_FORMAT', 'Use the legacy import path for CSV')
    return Original(kind, name, content, ref)


def json_cell(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal) or type(value) is int and abs(value) >= 2**53:
        return str(value)
    return value


def partitions(table, options):
    if options.partition_by is None:
        return [('data.parquet', None, write_parquet(table))]
    column = table[options.partition_by]
    ordered = [(name, 'ascending') for name in options.key_fields]
    return [(f'data/year={value:04}.parquet', value,
             write_parquet(table.filter(compute.equal(column, value)).sort_by(ordered)))
            for value in sorted(set(column.to_pylist()))]


def prepare(ledger, original, request):
    options = request.options
    if original.kind == 'dta':
        from argoism.format_dta import convert
        table, locations, details, extra = convert(ledger, original.content, options)
    else:
        table, locations, details = load_table(original.kind, original.content, options)
        extra = {}
    desc = {'source': {'format': original.kind, 'sha256': sha(original.content), 'size_bytes': len(original.content),
                       'snapshot_id': original.reference.snapshot_id if original.reference else None},
            'details': details, 'options': options.model_dump(mode='json'), 'parser_version': VERSION}
    if table is None or not options.key_fields:
        suggested = [{'name': field.name, 'type': classify(field.type), 'encoding': str(field.type)} for field in table.schema] if table is not None else []
        return Prepared({**desc, 'state': 'selection_required', 'columns': suggested}, table, [], {})
    validate_keys(table, options, locations, details.get('sheet'))
    table = table.combine_chunks()
    annotations = {'parser_version': VERSION, 'source_sha256': desc['source']['sha256'], 'details': details, **extra}
    if original.kind == 'dta' and options.partition_by is not None:
        annotations['stata_row_keys'] = [[json_cell(row[name]) for name in options.key_fields]
                                         for row in table.select(options.key_fields).to_pylist()]
    files = partitions(table, options)
    files.append(('metadata.json', None, canonical(annotations).encode('utf-8')))
    desc['columns'] = [{'name': field.name, 'type': classify(field.type), 'encoding': str(field.type),
                        'null_count': table[field.name].null_count} for field in table.schema]
    desc['row_count'] = table.num_rows
    desc['objects'] = [{'logical_path': path, 'partition_value': year, 'sha256': sha(data)} for path, year, data in files]
    bound = digest({'plan': desc, 'request': request.model_dump(mode='json', exclude={'expected_hash'})})
    return Prepared({**desc, 'state': 'ready', 'expected_hash': bound,
                     'sample': [{'row': n, 'values': {k: json_cell(v) for k, v in row.items()}}
                                for n, row in zip(locations[:10], table.slice(0, 10).to_pylist(), strict=True)]},
                    table, files, annotations)


def preview(ledger, header, request):
    classification(request.access_tier)
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        original = scoped_original(ledger, sql, actor, request)
    return prepare(ledger, original, request).preview


def register_initial(sql, backend, actor, manifest, name, asset_type='other'):
    ts = now()
    sql.execute("INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (manifest.dataset_id, actor.id, actor.namespace, actor.namespace, actor.namespace, name,
                 asset_type, manifest.data_layer, 'A0', manifest.synthetic, manifest.grain, canonical(manifest.key_fields),
                 'active', ts, ts))
    insert_snapshot(sql, backend, manifest)
    sql.execute('INSERT INTO dataset_heads VALUES (?,?,?,?)', (manifest.dataset_id, manifest.snapshot_id, ts, ts))


def store_original(sql, backend, actor, original, request, *, planned=None):
    if original.reference:
        return original.reference
    snapshot, dataset = (planned.snapshot_id, planned.dataset_id) if planned else (uid(), uid())
    stored = authority_file(actor, original.name, backend.seal(original.content))
    register_object(sql, actor, stored)
    source = Source(source_id=request.file_token, locator=original.name, rights_note=request.source_note)
    fields = dict(dataset_id=dataset, snapshot_id=snapshot, version=1, parent_id=None, data_layer='D0',
                  grain='opaque', synthetic=request.synthetic, key_fields=[], columns=[], source_refs=[source],
                  dictionary_hash=dictionary_hash([]))
    if original.kind == 'dta':
        manifest = Manifest(**fields, files=[stored])
    else:
        manifest = FormatManifest(**fields, files=[FormatFile(**stored.model_dump())], source_format=original.kind,
                                  row_count=0, storage_format='original')
    register_initial(sql, backend, actor, manifest, request.name + ' · 原件', 'dta' if original.kind == 'dta' else 'other')
    return SnapshotRef(dataset_id=dataset, snapshot_id=snapshot)


def build_files(sql, backend, actor, prepared):
    files = []
    for path, year, data in prepared.files:
        stored = authority_file(actor, path, backend.seal(data))
        register_object(sql, actor, stored)
        files.append(FormatFile(**stored.model_dump(exclude={'file_role'}), partition_value=year,
                                file_role='metadata' if path == 'metadata.json' else 'authority'))
    return files


def create_manifest(sql, backend, actor, original, request, prepared, d0_ref, *, base=None):
    dataset = uid() if base is None else base.dataset_id
    columns = base.columns if base else [
        TypedColumn(variable_id=stable_id(dataset, field.name), physical_name=field.name,
                    physical_type=classify(field.type), encoding=str(field.type),
                    missing_semantics='stata_native' if original.kind == 'dta' else 'null')
        for field in prepared.table.schema]
    return FormatManifest(dataset_id=dataset, snapshot_id=uid(), version=1 if base is None else base.version + 1,
                          parent_id=None if base is None else base.snapshot_id, data_layer='D1', grain='panel',
                          synthetic=request.synthetic, key_fields=request.options.key_fields, columns=columns,
                          files=build_files(sql, backend, actor, prepared), source_format=original.kind,
                          row_count=prepared.table.num_rows, partition_by=request.options.partition_by, storage_format='parquet',
                          dictionary_hash=dictionary_hash(columns), input_snapshot_refs=[d0_ref],
                          source_refs=[Source(source_id=d0_ref.snapshot_id, locator=original.name, rights_note=request.source_note)],
                          transform_ref=VERSION, transform_config=request.options.model_dump(mode='json'))


def confirm(ledger, header, key, request, *, before_commit=None):
    classification(request.access_tier)
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        backend = for_actor(ledger, sql, actor)

        def publish(operation):
            original = scoped_original(ledger, sql, actor, request)
            prepared = prepare(ledger, original, request)
            if prepared.preview.get('expected_hash') != request.expected_hash:
                raise Problem(409, 'FORMAT_PREVIEW_MISMATCH', 'Preview current source and settings before confirming')
            d0_ref = store_original(sql, backend, actor, original, request)
            manifest = create_manifest(sql, backend, actor, original, request, prepared, d0_ref)
            register_initial(sql, backend, actor, manifest, request.name)
            if request.file_token:
                consume(sql, request.file_token)
            audit(sql, actor, 'formatted_dataset_imported', manifest.dataset_id, operation,
                  {'snapshot_id': manifest.snapshot_id, 'original': d0_ref.snapshot_id, 'source_sha256': prepared.preview['source']['sha256']})
            if before_commit:
                before_commit({'operation_id': operation, 'snapshot_id': manifest.snapshot_id,
                               'sha256': prepared.preview['source']['sha256']})
            return {'dataset_id': manifest.dataset_id, 'snapshot_id': manifest.snapshot_id, 'd0_snapshot_id': d0_ref.snapshot_id,
                    'd0_dataset_id': d0_ref.dataset_id, 'manifest_hash': digest(manifest.model_dump(mode='json')),
                    'dictionary_hash': manifest.dictionary_hash, 'row_count': manifest.row_count}

        return journal(sql, actor.id, 'formats.import', key, request.model_dump(mode='json'), publish)


def load_data(backend, manifest):
    batches, annotation = [], None
    for item in manifest.files:
        payload = backend.materialize_readonly(object_reference(item))
        try:
            if item.file_role == 'metadata':
                if annotation is not None:
                    raise corrupt()
                annotation = json.loads(payload)
                continue
            table = pq.read_table(pa.BufferReader(payload), use_threads=False)
            if [(f.name, str(f.type)) for f in table.schema] != [(c.physical_name, c.encoding) for c in manifest.columns]:
                raise corrupt()
            if item.partition_value is not None and set(table[manifest.partition_by].to_pylist()) != {item.partition_value}:
                raise corrupt()
            batches.append(table)
        except (pa.ArrowException, ValueError, OSError):
            raise corrupt() from None
    combined = pa.concat_tables(batches)
    if not isinstance(annotation, dict) or combined.num_rows != manifest.row_count:
        raise corrupt()
    if manifest.source_format == 'dta' and manifest.partition_by is not None:
        keys = manifest.key_fields
        physical = {tuple(json_cell(row[name]) for name in keys): i
                    for i, row in enumerate(combined.select(keys).to_pylist())}
        try:
            order = [physical[tuple(key)] for key in annotation['stata_row_keys']]
        except (KeyError, TypeError):
            raise corrupt() from None
        if len(order) != combined.num_rows or len(set(order)) != combined.num_rows:
            raise corrupt()
        combined = combined.take(order)
    return combined, annotation


def export_snapshot(ledger, header, snapshot_id, mode):
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        _, _, manifest = load_snapshot(sql, actor, snapshot_id)
        backend = for_actor(ledger, sql, actor)
        if mode == 'original':
            if manifest.data_layer != 'D0':
                raise refused('Select a D0 original')
            return backend.materialize_readonly(object_reference(manifest.files[0]))
        if manifest.schema_version != 2 or manifest.source_format != 'dta' or manifest.storage_format != 'parquet':
            raise refused('Select an analysis snapshot derived from DTA')
        data, metadata = load_data(backend, manifest)
    if mode == 'verification':
        return {'snapshot_id': snapshot_id, 'source_sha256': metadata['source_sha256'], **metadata['details'],
                'profile': metadata['stata']['profile']}
    from tempfile import TemporaryDirectory
    from argoism.format_dta import rebuild_bytes
    from argoism.stata import find_stata
    with TemporaryDirectory(prefix='arg-stata-rebuild-') as directory:
        exe, _ = find_stata(ledger)
        rebuilt, _, _ = rebuild_bytes(exe, Path(directory) / 'rebuild', data, metadata['stata'])
        return rebuilt
