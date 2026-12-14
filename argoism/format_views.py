from argoism.core import Problem, canonical
from argoism.format_service import json_cell, load_data
from argoism.tabular import encode_csv


def wire_value(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return str(value)


def projected_rows(backend, manifest, columns, filters):
    if manifest.storage_format != 'parquet' or manifest.data_layer not in ('D1','D2'):
        raise Problem(422, 'FORMAT_NOT_ANALYZABLE', 'Generate a D1 table from the source original')
    from argoism.access import includes
    table, metadata = load_data(backend, manifest)
    field_info = {item.physical_name: item for item in manifest.columns}
    missing = metadata.get('stata', {}).get('missing', {})
    for index, row in enumerate(table.select(columns).to_pylist()):
        if not all(includes(wire_value(row[name]), condition) for name, condition in filters):
            continue
        values = []
        for name in columns:
            value = row[name]
            info = field_info[name]
            if info.missing_semantics == 'stata_native':
                if value is None:
                    value = missing.get(name, {}).get(str(index), '.')
                elif info.physical_type == 'string' and value == '':
                    value = None
            values.append(value)
        yield values


def format_view(backend, manifest, columns, filters, limit, capability):
    field_info = {item.physical_name: item for item in manifest.columns}
    selected, typed = {}, []
    literal_empty = False
    formula_warning = False
    for index, values in enumerate(projected_rows(backend, manifest, columns, filters)):
        typed_row, csv_row = {}, {}
        for name, value in zip(columns, values, strict=True):
            info = field_info[name]
            if value == '':
                literal_empty = True
            if info.physical_type == 'string' and isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r')):
                formula_warning = True
            typed_row[name], csv_row[name] = json_cell(value), wire_value(value)
        typed.append(typed_row)
        selected[index] = csv_row
        if limit and len(typed) >= limit:
            break
    fields = [{'name': name, 'type': field_info[name].physical_type, 'encoding': field_info[name].encoding,
               'missing_semantics': field_info[name].missing_semantics} for name in columns]
    if literal_empty:
        if capability != 'download':
            raise Problem(422, 'FORMAT_LOSSY_PROJECTION', 'CSV computation cannot distinguish empty text from null')
        payload, media = canonical({'fields':fields, 'rows':typed}).encode('utf-8'), 'application/json'
    else:
        payload, media = encode_csv(columns, selected), 'text/csv'
    return payload, len(typed), {'media_type':media, 'fields':fields,
                                 'spreadsheet_formula_warning': formula_warning and media == 'text/csv'}
