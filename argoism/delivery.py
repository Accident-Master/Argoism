"""Crash-safe delivery from the single Hub to its local Node."""
from argoism.core import now


def deliver(sql, after_receive=None):
    rows = sql.execute("""SELECT event_id FROM sync_outbox WHERE delivered_at IS NULL
                          ORDER BY seq LIMIT 128""").fetchall()
    for row in rows:
        sql.execute("INSERT INTO node_inbox VALUES (?,?) ON CONFLICT DO NOTHING", (row[0],now()))
        if after_receive:
            after_receive(row[0])
        sql.execute("UPDATE sync_outbox SET delivered_at=? WHERE event_id=?", (now(),row[0]))
    return len(rows)
