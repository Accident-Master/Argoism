"""Bounded, read-only snapshot projection. Never combine or create grants."""

from argoism.access import effective_grant, includes, scoped, validated_selector
from argoism.access_contracts import Selector
from argoism.auth import identity
from argoism.core import Problem, denied
from argoism.datasets import for_actor, load_snapshot, object_reference
from argoism.tabular import read_csv


def table_preview(ledger, header, snapshot, grant_id, offset, limit):
    with ledger.connection() as sql:
        actor = identity(sql, header)
        grant = None
        if actor.kind != "owner":
            scoped(actor, "data")
            if not grant_id:
                raise denied()
            grant = effective_grant(sql, actor, actor.session_id, grant_id, snapshot, "download")
        asset, _, manifest = load_snapshot(sql, actor, snapshot)
        columns = {c.physical_name: c for c in manifest.columns}
        fields, filters, cap = list(columns), {}, None
        if grant:
            selector = Selector.model_validate_json(grant["selector_json"])
            fields, cap = selector.columns, selector.limit
            filters = validated_selector(selector, manifest)
        backend = for_actor(ledger, sql, actor)
        csv = manifest.schema_version == 1 and asset["asset_type"] == "csv"
        if csv:
            _, source = read_csv(backend.materialize_readonly(object_reference(manifest.files[0])), manifest.key_fields)
            rows = ([row[f] if row[f] != "" else None for f in fields] for row in source.values()
                    if all(includes(row[f], rule) for f, rule in filters.items()))
        elif manifest.schema_version in (2, 3) and manifest.storage_format == "parquet":
            from argoism.format_views import projected_rows, wire_value
            rows = ([None if v is None else wire_value(v) for v in values]
                    for values in projected_rows(backend, manifest, fields, list(filters.items())))
        else:
            raise Problem(422, "TABLE_UNAVAILABLE", "原件没有可读表格，请先生成分析表")
        from argoism.mixed_policy import linked
        editable = not grant and csv and not linked(sql, snapshot)
        keys = list(manifest.key_fields)
        if not set(keys).issubset(fields):
            raise denied()
        counts = [0] * len(fields)
        first = [None] * len(fields)
        page, total, cities, years = [], 0, set(), set()
        for values in rows:
            missing = []
            for j, val in enumerate(values):
                if val is None or (getattr(columns[fields[j]], "missing_semantics", "") == "stata_native"
                                   and columns[fields[j]].physical_type != "string" and val.startswith(".")
                                   and (val == "." or len(val) == 2 and val[1].islower())):
                    missing.append(j)
                    counts[j] += 1
                    if first[j] is None:
                        first[j] = total
            if "city_id" in keys:
                cities.add(values[fields.index("city_id")])
            if "year" in keys:
                year = values[fields.index("year")]
                if year and year.isdigit() and len(year) == 4:
                    years.add(year)
            if offset <= total < offset + limit:
                page.append(dict(values=values, missing=missing))
            total += 1
            if cap and total >= cap:
                break
        return dict(snapshot_id=snapshot, version=manifest.version, name=asset["name"], synthetic=manifest.synthetic,
                    scope="grant" if grant else "snapshot", fields=fields, keys=keys, editable=editable,
                    types=[columns[f].physical_type for f in fields], rows=page, offset=offset, total=total,
                    missing=counts, first_missing=first, cities=len(cities) or None,
                    years=[min(years), max(years)] if years else None)
