"""Portable A0 backup. The same schema and verification path serve both engines."""
from contextlib import closing
import sqlite3

from argoism.core import Ledger

# Parent keys precede children except the two explicitly deferrable cyclic links.
TABLES = """principals research_sessions delegations staged_uploads datasets dataset_snapshots
dataset_heads storage_objects snapshot_files catalog_search_index session_bindings data_grants
change_revisions review_decisions workspaces workspace_checkpoints runs run_inputs run_artifacts
acceptance_receipts audit_events operation_journal variable_revisions snapshot_columns lineage_edges
research_structures research_candidates mixed_records mixed_outputs members assignments task_identities
submissions opinions sync_outbox node_inbox""".split()


def insert(dest, table, rows):
    if table == "sync_outbox":
        # Audit triggers generated entries during restore. Replace with the frozen delivery ledger.
        dest.execute("DELETE FROM sync_outbox")
    if not rows:
        return
    keys = list(rows[0].keys())
    if not all(k.isidentifier() for k in keys):
        raise ValueError("Invalid archive columns")
    marks = ",".join("?" for _ in keys)
    dest.executemany(f"INSERT INTO {table} ({','.join(keys)}) VALUES ({marks})",
                     [tuple(row[k] for k in keys) for row in rows])


def freeze(sql, root):
    ledger = Ledger(root)
    ledger.migrate()
    with ledger.connection(write=True) as dest:
        dest.execute("PRAGMA defer_foreign_keys=ON")
        for table in TABLES:
            insert(dest, table, sql.execute(f"SELECT * FROM {table}").fetchall())
        if dest.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Incomplete archive")
    with closing(sqlite3.connect(ledger.path)) as db:
        db.execute("PRAGMA journal_mode=DELETE")


def thaw(root):
    from argoism.postgres import configure
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory(dir=root.parent) as folder:
        configure(folder)
        ledger = Ledger(folder)
        ledger.migrate()
        with closing(sqlite3.connect(root/"argoism.sqlite")) as source, ledger.connection(write=True) as dest:
            source.row_factory = sqlite3.Row
            dest.execute("SET CONSTRAINTS ALL DEFERRED")
            for table in TABLES:
                order = {"mixed_records":" ORDER BY created_at,version",
                         "dataset_snapshots":" ORDER BY version"}.get(table,"")
                insert(dest,table,source.execute(f"SELECT * FROM {table}"+order).fetchall())
        for name in ("team.schema","team.ready"):
            (Path(folder)/name).rename(root/name)
    (root/"argoism.sqlite").unlink()
