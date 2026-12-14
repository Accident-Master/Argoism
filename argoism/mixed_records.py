"""Append-only A0 research records. Each stream has a compare-and-swap head."""
import json

from argoism.core import Problem, canonical, denied, digest, now, uid
from argoism.storage import corrupt


def check(condition, message, code="MIXED_INVALID", status=422):
    if not condition:
        raise Problem(status,code,message)


def unpack(row):
    if not row:
        raise denied(404)
    value = dict(row)
    value["body"] = json.loads(value["body"])
    if digest([value[k] for k in ("id","owner_id","actor_id","kind","stream","version","previous","body")]) != value["fingerprint"]:
        raise corrupt()
    return value


class Records:
    def __init__(self, sql, actor):
        self.sql = sql
        self.actor = actor
        self.owner = actor.delegator_id or actor.id

    def get(self, identifier, kind=None):
        row = self.sql.execute("SELECT * FROM mixed_records WHERE owner_id=? AND id=?",
                               (self.owner,identifier)).fetchone()
        if not row or (kind and row["kind"] != kind):
            raise denied(404)
        return unpack(row)

    def latest(self, kind, stream):
        row = self.sql.execute("""SELECT * FROM mixed_records WHERE owner_id=? AND kind=? AND stream=?
                                  ORDER BY version DESC LIMIT 1""",(self.owner,kind,stream)).fetchone()
        return unpack(row) if row else None

    def history(self, kind=None):
        query = "SELECT * FROM mixed_records WHERE owner_id=?"
        args = [self.owner]
        if kind:
            query += " AND kind=?"
            args.append(kind)
        return [unpack(row) for row in self.sql.execute(query+" ORDER BY created_at,id",args)]

    def heads(self, kind):
        return list({r["stream"]:r for r in self.history(kind)}.values())

    def current(self, record):
        return self.latest(record["kind"],record["stream"])["id"] == record["id"]

    def append(self, kind, body, stream=None, previous=None):
        identifier = uid()
        stream = stream or identifier
        head = self.latest(kind,stream)
        check((head and head["id"]) == previous,"记录已有新版本，请重新审阅","MIXED_STALE",409)
        version = head["version"]+1 if head else 1
        parts = [identifier,self.owner,self.actor.id,kind,stream,version,previous]
        self.sql.execute("INSERT INTO mixed_records VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (*parts,canonical(body),digest([*parts,body]),now()))
        return self.get(identifier)
