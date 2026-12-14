"""Declared statistical observations and typed inputs for controlled construction."""
from decimal import Decimal
from time import monotonic
from typing import Literal

from pydantic import Field

from argoism.auth import identity, owner
from argoism.contracts import StrictModel
from argoism.core import canonical, digest, journal
from argoism.datasets import for_actor, load_snapshot, object_reference
from argoism.format_contracts import ImportOptions
from argoism.format_io import FormatProblem, check_limits, typed_rows
from argoism.format_service import load_data
from argoism.tabular import read_csv


class Structure(StrictModel):
    kind: Literal["cross_section", "panel", "repeated_cross_section", "pseudo_panel"]
    entity: list[str] = Field(min_length=1, max_length=19)
    wave: str | None = None


UNITS = {
    "cross_section": "One observed unit in a single cross-section",
    "panel": "One entity in one period",
    "repeated_cross_section": "One independently sampled observation per wave",
    "pseudo_panel": "One cohort per wave; not an individual longitudinal record",
}


def invalid(message, *, row=None, field=None, sheet=None):
    return FormatProblem("RESEARCH_INVALID", message, row=row, field=field, sheet=sheet)


def structure_keys(declaration):
    if (declaration.kind == "cross_section") != (declaration.wave is None):
        raise invalid("Declare a wave for longitudinal or repeated data only", field="wave")
    names = [*declaration.entity]
    if declaration.wave is not None:
        names.append(declaration.wave)
    if len(set(names)) != len(names):
        raise invalid("Statistical key fields must be distinct")
    return names


def check_structure(table, declaration, *, sheet=None):
    keys = structure_keys(declaration)
    if set(keys) - set(table.column_names):
        raise invalid("Statistical key field is absent", field=sorted(set(keys) - set(table.column_names))[0], sheet=sheet)
    seen = {}
    for index, row in enumerate(table.select(keys).to_pylist(), 1):
        for field in keys:
            value = row[field]
            if value is None or isinstance(value, str) and not value.strip():
                raise invalid("Statistical key cannot be empty", row=index, field=field, sheet=sheet)
        if declaration.kind == "panel" and type(row[declaration.wave]) is not int:
            raise invalid("Panel time must be an integer year", row=index, field=declaration.wave, sheet=sheet)
        key = tuple(row[name] for name in keys)
        if key in seen:
            raise invalid(f"Statistical key also occurs in row {seen[key]}", row=index, field=", ".join(keys), sheet=sheet)
        seen[key] = index
    return {"unit_of_observation": UNITS[declaration.kind], "key_fields": keys, "row_count": table.num_rows}


def analytical_table(backend, manifest):
    clock = monotonic()
    if manifest.schema_version == 2 and manifest.storage_format == "parquet":
        table, metadata = load_data(backend, manifest)
        for field, missing in metadata.get("stata", {}).get("missing", {}).items():
            if missing:
                raise invalid("Construction cannot preserve extended Stata missing codes",
                              row=min(map(int,missing))+1, field=field, sheet=manifest.snapshot_id)
        for column in manifest.columns:
            if column.missing_semantics == "stata_native" and column.physical_type == "string":
                field = column.physical_name
                for row, value in enumerate(table[field].to_pylist(), 1):
                    if value == "":
                        raise invalid("Construction cannot preserve the Stata empty string missing rule",
                                      row=row, field=field, sheet=manifest.snapshot_id)
        check_limits(table.num_rows, table.num_columns, clock)
        return table
    if manifest.schema_version != 1 or not manifest.key_fields:
        raise invalid("Use a published CSV or typed analysis table")
    names, records = read_csv(backend.materialize_readonly(object_reference(manifest.files[0])), manifest.key_fields)
    kinds = {column.physical_name: column.physical_type for column in manifest.columns}
    coercers = {"integer":int, "decimal":Decimal, "string":str}
    data = ((n, [coercers[kinds[name]](row[name]) if row[name] != "" else None for name in names])
            for n, row in enumerate(records.values(), 1))
    return typed_rows(names, data, ImportOptions(types=kinds), clock)[0]


def source_table(ledger, sql, actor, snapshot_id):
    dataset, record, manifest = load_snapshot(sql, actor, snapshot_id)
    if dataset["data_layer"] != "D1" or manifest.data_layer != "D1":
        raise invalid("Construction requires a published D1 source")
    return dataset, record, manifest


def declare(ledger, authorization, key, snapshot_id, declaration):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        _, record, manifest = source_table(ledger, sql, actor, snapshot_id)
        definition = declaration.model_dump(mode="json")
        def write(_):
            summary = check_structure(analytical_table(for_actor(ledger, sql, actor), manifest), declaration, sheet=snapshot_id)
            if set(summary["key_fields"]) != set(manifest.key_fields):
                raise invalid("Declaration must match the published key", field="key_fields", sheet=snapshot_id)
            fingerprint = digest(definition)
            sql.execute("INSERT INTO research_structures VALUES (?,?,?) ON CONFLICT DO NOTHING",
                        (snapshot_id, fingerprint, canonical(definition)))
            return {**summary, "definition":definition, "declaration_hash":fingerprint,
                    "snapshot_id":snapshot_id, "manifest_hash":record["manifest_hash"]}
        return journal(sql, actor.id, "research.structure", key, {"snapshot":snapshot_id,"definition":definition}, write)
