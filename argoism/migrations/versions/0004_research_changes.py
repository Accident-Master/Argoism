from alembic import op


revision = "0004_research_changes"
down_revision = "0003_research_fields"


def upgrade():
    op.execute("""CREATE TABLE research_candidates (
        id TEXT PRIMARY KEY,
        owner_id TEXT NOT NULL REFERENCES principals(id),
        creator_id TEXT NOT NULL REFERENCES principals(id),
        dataset_id TEXT NOT NULL,
        base_snapshot_id TEXT,
        state TEXT NOT NULL CHECK(state IN ('draft','validated','published','needs_rebase')),
        request_json TEXT NOT NULL,
        preview_json TEXT,
        conflict_json TEXT,
        published_snapshot_id TEXT REFERENCES dataset_snapshots(id),
        created_at TEXT NOT NULL,
        FOREIGN KEY(dataset_id,base_snapshot_id) REFERENCES dataset_snapshots(dataset_id,id)
    )""")


def downgrade():
    op.drop_table("research_candidates")
