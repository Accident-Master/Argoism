from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import uuid

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool


class Problem(Exception):
    def __init__(self, status, code, message, *, retryable=False, next_action=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retryable = retryable
        self.next_action = next_action


def denied(status=403):
    return Problem(status, "ACCESS_DENIED", "Access denied" if status != 404 else "Resource unavailable")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha(canonical(value).encode("utf-8"))


def uid():
    return str(uuid.uuid4())


def stable_id(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, canonical(parts)))


def now(offset=0):
    return (datetime.now(UTC) + timedelta(seconds=offset)).isoformat(timespec="microseconds")


def relative_path(value):
    path = PurePosixPath(value)
    win = PureWindowsPath(value)
    if (not value or "\\" in value or ":" in value or win.drive or path.is_absolute()
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or any(part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
               for part in path.parts)):
        raise Problem(422, "INVALID_PATH", "Use a safe relative path")
    return path


class Ledger:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "argoism.sqlite"
        marker = self.root / "team.schema"
        self.team = marker.is_file()
        if not self.team and (self.root / "team.ready").exists():
            raise RuntimeError("Missing team.schema, refusing to create a new personal ledger")
        if self.team:
            from argoism.postgres import engine_for
            from threading import Event
            self.offline = Event()
            self.schema = marker.read_text("ascii")
            self.engine = engine_for(self.schema)
            return
        self.engine = create_engine(URL.create("sqlite", database=str(self.path)), poolclass=NullPool,
                                    connect_args={"timeout": 90, "check_same_thread": False})

        @event.listens_for(self.engine, "connect")
        def configure_connection(connection, _):
            import sqlite3

            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=90000")

    def migrate(self):
        with self.engine.connect() as connection:
            if self.team:
                connection.exec_driver_sql(f"SELECT pg_advisory_xact_lock(hashtextextended('{self.schema}',0))")
                exists = connection.exec_driver_sql("SELECT current_schema()").scalar()
                if exists is None:
                    if (self.root / "team.ready").exists():
                        raise RuntimeError("Team database missing, refusing to initialize")
                    connection.exec_driver_sql(f'CREATE SCHEMA "{self.schema}"')
                elif exists != self.schema:
                    raise RuntimeError("Unexpected PostgreSQL schema")
            else:
                connection.exec_driver_sql("PRAGMA journal_mode=WAL")
                connection.commit()
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            config = Config()
            config.set_main_option("script_location", str(Path(__file__).parent / "migrations").replace("%", "%%"))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            connection.commit()
            if self.team:
                (self.root / "team.ready").touch()

    @contextmanager
    def connection(self, *, write=False):
        proxy = self.engine.raw_connection()
        sql = proxy.driver_connection
        try:
            if self.team:
                from argoism.postgres import Connection
                yield Connection(sql, self.schema, write)
            else:
                sql.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield sql
            sql.commit()
        except BaseException:
            sql.rollback()
            raise
        finally:
            proxy.close()


def audit(sql, actor, event_type, target, operation, detail):
    sql.execute(
        """INSERT INTO audit_events VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (uid(), actor.id, actor.delegator_id, event_type, target, "success", 1, operation,
         canonical(detail), now()),
    )


def journal(sql, actor_id, operation, key, payload, action):
    request_hash = digest(payload)
    previous = sql.execute(
        """SELECT request_hash,result_ref FROM operation_journal
           WHERE actor_id=? AND operation_type=? AND idempotency_key=?""",
        (actor_id, operation, key),
    ).fetchone()
    if previous:
        if previous["request_hash"] != request_hash:
            raise Problem(409, "IDEMPOTENCY_CONFLICT", "The key is already bound to a different request")
        return json.loads(previous["result_ref"])
    operation_id = uid()
    result = action(operation_id)
    ts = now()
    sql.execute(
        """INSERT INTO operation_journal VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (operation_id, actor_id, operation, key, request_hash, "succeeded", "committed",
         result.get("view_ref") or result.get("snapshot_id") or result.get("candidate_id") or result.get("alignment_id"),
         canonical(result), None, ts, ts),
    )
    return result
