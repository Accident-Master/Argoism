"""Team assignments, scoped task identities, approval records and transactional delivery."""
from alembic import op

revision = "0006_team"
down_revision = "0005_mixed"

DDL = (
    """CREATE TABLE members (
      id TEXT PRIMARY KEY REFERENCES principals(id),
      role TEXT NOT NULL CHECK(role IN ('researcher','assistant','reviewer')),
      token_hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)""",
    """CREATE TABLE assignments (
      id TEXT PRIMARY KEY, member_id TEXT NOT NULL REFERENCES members(id),
      session_id TEXT NOT NULL REFERENCES research_sessions(id), title TEXT NOT NULL,
      state TEXT NOT NULL CHECK(state IN ('open','submitted','completed','cancelled')),
      scope_json TEXT NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE task_identities (
      principal_id TEXT PRIMARY KEY REFERENCES principals(id),
      task_id TEXT NOT NULL REFERENCES assignments(id),
      kind TEXT NOT NULL CHECK(kind IN ('human','agent')), created_at TEXT NOT NULL)""",
    """CREATE TABLE submissions (
      id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES assignments(id),
      author TEXT NOT NULL REFERENCES principals(id), kind TEXT NOT NULL
      CHECK(kind IN ('change','script','run','access','handoff')),
      target TEXT NOT NULL, bound_hash TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL,
      UNIQUE(task_id,kind,target,bound_hash))""",
    """CREATE TABLE opinions (
      id TEXT PRIMARY KEY, submission_id TEXT NOT NULL REFERENCES submissions(id),
      reviewer TEXT NOT NULL REFERENCES principals(id),
      decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')),
      reason TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(submission_id))""",
    """CREATE TABLE sync_outbox (
      seq INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE REFERENCES audit_events(id),
      created_at TEXT NOT NULL, delivered_at TEXT)""",
    """CREATE TABLE node_inbox (
      event_id TEXT PRIMARY KEY REFERENCES sync_outbox(event_id), received_at TEXT NOT NULL)""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION queue_audit() RETURNS trigger LANGUAGE plpgsql AS $$
          BEGIN
            INSERT INTO sync_outbox SELECT COALESCE(MAX(seq),0)+1,NEW.id,NEW.created_at,NULL FROM sync_outbox;
            RETURN NEW;
          END $$""")
        op.execute("""CREATE TRIGGER enqueue AFTER INSERT ON audit_events
                      FOR EACH ROW EXECUTE FUNCTION queue_audit()""")
    else:
        op.execute("""CREATE TRIGGER enqueue AFTER INSERT ON audit_events BEGIN
          INSERT INTO sync_outbox(event_id,created_at) VALUES(NEW.id,NEW.created_at);
          END""")


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to an independent directory")
