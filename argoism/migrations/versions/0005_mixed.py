from alembic import op

revision = "0005_mixed"
down_revision = "0004_research_changes"


def upgrade():
    op.execute("""CREATE TABLE mixed_records (
        id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES principals(id),
        actor_id TEXT NOT NULL REFERENCES principals(id), kind TEXT NOT NULL,
        stream TEXT NOT NULL, version INTEGER NOT NULL CHECK(version > 0),
        previous TEXT REFERENCES mixed_records(id), body TEXT NOT NULL,
        fingerprint TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE(owner_id,kind,stream,version)
    )""")
    op.execute("""CREATE TABLE mixed_outputs (
        snapshot_id TEXT PRIMARY KEY REFERENCES dataset_snapshots(id),
        approval_id TEXT NOT NULL REFERENCES mixed_records(id),
        role TEXT NOT NULL CHECK(role IN ('indicator','master'))
    )""")


def downgrade():
    op.drop_table("mixed_outputs")
    op.drop_table("mixed_records")
