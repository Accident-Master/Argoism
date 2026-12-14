from alembic import op

from argoism.research_identity import backfill


revision = "0003_research_fields"
down_revision = "0002_run_termination"

DDL = (
    """CREATE TABLE variable_revisions (
        dataset_id TEXT NOT NULL REFERENCES datasets(id),
        variable_id TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision>0),
        definition_hash TEXT NOT NULL,
        column_json TEXT NOT NULL,
        PRIMARY KEY(dataset_id,variable_id,revision,definition_hash)
    )""",
    """CREATE TABLE snapshot_columns (
        snapshot_id TEXT NOT NULL,
        dataset_id TEXT NOT NULL,
        field TEXT NOT NULL,
        ordinal INTEGER NOT NULL CHECK(ordinal>=0),
        variable_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        definition_hash TEXT NOT NULL,
        PRIMARY KEY(snapshot_id,field),
        UNIQUE(snapshot_id,ordinal),
        FOREIGN KEY(dataset_id,snapshot_id) REFERENCES dataset_snapshots(dataset_id,id),
        FOREIGN KEY(dataset_id,variable_id,revision,definition_hash)
            REFERENCES variable_revisions(dataset_id,variable_id,revision,definition_hash)
    )""",
    """CREATE TABLE lineage_edges (
        snapshot_id TEXT NOT NULL,
        field TEXT NOT NULL,
        source_snapshot_id TEXT NOT NULL,
        source_field TEXT NOT NULL,
        step INTEGER NOT NULL CHECK(step>=0),
        role TEXT NOT NULL CHECK(role IN ('value','join','group','weight','filter','time','sample')),
        PRIMARY KEY(snapshot_id,field,source_snapshot_id,source_field,step,role),
        FOREIGN KEY(snapshot_id,field) REFERENCES snapshot_columns(snapshot_id,field),
        FOREIGN KEY(source_snapshot_id,source_field) REFERENCES snapshot_columns(snapshot_id,field)
    )""",
    "CREATE INDEX lineage_upstream ON lineage_edges(source_snapshot_id,source_field)",
    """CREATE TABLE research_structures (
        snapshot_id TEXT NOT NULL REFERENCES dataset_snapshots(id),
        declaration_hash TEXT NOT NULL,
        definition_json TEXT NOT NULL,
        PRIMARY KEY(snapshot_id,declaration_hash)
    )""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)
    backfill(op.get_bind().connection.driver_connection)


def downgrade():
    for table in ("research_structures", "lineage_edges", "snapshot_columns", "variable_revisions"):
        op.drop_table(table)
