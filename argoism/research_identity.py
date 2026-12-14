"""Immutable field bindings alongside the original manifest and dictionary."""
import json

from argoism.core import canonical, digest


def bind_columns(sql, dataset_id, snapshot_id, columns):
    revisions = []
    for ordinal, value in enumerate(columns):
        fingerprint = digest(value)
        variable = value["variable_id"]
        revision = value["revision"]
        sql.execute(
            "INSERT INTO variable_revisions VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
            (dataset_id, variable, revision, fingerprint, canonical(value)),
        )
        revisions.append((snapshot_id, dataset_id, value["physical_name"], ordinal, variable, revision, fingerprint))
    sql.executemany("INSERT INTO snapshot_columns VALUES (?,?,?,?,?,?,?)", revisions)


def backfill(sql):
    for row in sql.execute("SELECT id,dataset_id,manifest_json FROM dataset_snapshots ORDER BY dataset_id,version"):
        bind_columns(sql, row[1], row[0], json.loads(row[2])["columns"])
