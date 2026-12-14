from alembic import op
import sqlalchemy as sa

revision = "0002_run_termination"
down_revision = "0001_p0a"


def upgrade():
    op.add_column("runs", sa.Column("cancel_requested_at", sa.Text()))
    op.add_column("runs", sa.Column("terminal_reason", sa.Text()))


def downgrade():
    op.drop_column("runs", "terminal_reason")
    op.drop_column("runs", "cancel_requested_at")
