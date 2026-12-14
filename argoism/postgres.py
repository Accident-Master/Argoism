"""One private schema per team. No DB URL in the instance or in backups."""
import os
import re
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool


def connection_errors():
    import psycopg
    from sqlalchemy import exc
    return (psycopg.OperationalError, psycopg.InterfaceError, exc.OperationalError, exc.InterfaceError)


def configure(root):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("Choose a new, empty team directory")
    schema = "argo_" + uuid4().hex
    with (root / "team.schema").open("x", encoding="ascii") as f:
        f.write(schema)
    return schema


def engine_for(schema):
    if not re.fullmatch("argo_[a-f0-9]{32}", schema):
        raise ValueError("Invalid team schema")
    url = make_url(os.environ["ARGOISM_DATABASE_URL"])
    if url.get_backend_name() != "postgresql" or not url.database:
        raise ValueError("Set ARGOISM_DATABASE_URL to a dedicated PostgreSQL database")
    return create_engine(url.set(drivername="postgresql+psycopg"), poolclass=NullPool,
                         connect_args={"options": f"-c search_path={schema}", "connect_timeout": 8})


class Record(tuple):
    """Match the indexing and mapping contract used by sqlite3.Row."""
    def keys(self):
        return self.names

    def __getitem__(self, key):
        return super().__getitem__(self.names.index(key) if isinstance(key, str) else key)


def records(cursor):
    names = tuple(c.name for c in cursor.description) if cursor.description else ()

    def make(values):
        row = Record(values)
        row.names = names
        return row
    return make


class Connection:
    def __init__(self, db, schema, write):
        self.db = db
        if write:
            # Match BEGIN IMMEDIATE across service, worker and maintenance clients.
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (schema,))
        else:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")

    @staticmethod
    def params(args):
        return tuple(int(x) if isinstance(x, bool) else x for x in args)

    def execute(self, sql, args=()):
        statement = sql.replace("%", "%%").replace("?", "%s")
        return self.db.cursor(row_factory=records).execute(statement, self.params(args))

    def executemany(self, sql, rows):
        self.db.cursor().executemany(sql.replace("?", "%s"), map(self.params, rows))
