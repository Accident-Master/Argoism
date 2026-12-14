import csv
from decimal import Decimal, InvalidOperation
from io import StringIO
import re

from argoism.contracts import Column, ColumnMeta
from argoism.core import Problem, stable_id

INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)")
DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


def invalid(message):
    return Problem(422, "INVALID_DATASET", message)


def read_csv(body, keys):
    try:
        reader = csv.reader(StringIO(body.decode("utf-8-sig"), newline=""), strict=True)
        columns = next(reader, [])
        if (not columns or any(not col or col != col.strip() for col in columns)
            or len(columns) != len(set(columns)) or set(keys) - set(columns)):
            raise invalid("CSV headers must be non-empty and unique and contain the key fields")
        rows = {}
        for line in reader:
            if len(columns) != len(line):
                raise invalid("CSV row differs from the header width")
            record = dict(zip(columns, line, strict=True))
            key = tuple(record[field] for field in keys)
            if not all(value.strip() for value in key):
                raise invalid("Dataset keys cannot be empty")
            if key in rows:
                raise invalid("Dataset keys must be unique")
            rows[key] = record
    except (UnicodeDecodeError, csv.Error):
        raise invalid("Expected a valid UTF-8 CSV") from None
    return columns, rows


def encode_csv(columns, rows):
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows.values())
    return stream.getvalue().encode("utf-8")


def infer_type(values):
    present = [value for value in values if value != ""]
    if present and all(INTEGER.fullmatch(value) and len(value) <= 18 for value in present):
        return "integer"
    if present and all(DECIMAL.fullmatch(value) and len(value) <= 80 for value in present):
        try:
            if all(abs(Decimal(value).adjusted()) <= 1000 for value in present):
                return "decimal"
        except InvalidOperation:
            pass
    return "string"


def columns_for(dataset_id, names, rows, metadata):
    if metadata.keys() - set(names):
        raise invalid("Column metadata refers to an unknown CSV field")
    return [Column(variable_id=stable_id(dataset_id, name), revision=1, physical_name=name,
                   physical_type=infer_type(row[name] for row in rows.values()),
                   **metadata.get(name, ColumnMeta()).model_dump()) for name in names]


def cell(raw, physical_type):
    if raw == "":
        return None
    if physical_type == "integer":
        return int(raw)
    return raw

