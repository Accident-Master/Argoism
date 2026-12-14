"""Checks shared by J1 planning, B4 approval, formal input locks and trace queries."""
import json

from argoism.core import denied, digest
from argoism.mixed_records import Records, check, unpack


def linked(sql, snapshot):
    return sql.execute("SELECT * FROM mixed_outputs WHERE snapshot_id=?",(snapshot,)).fetchone()


def plan_for(sql, snapshot):
    link = linked(sql,snapshot)
    if not link:
        return None
    approval = unpack(sql.execute("SELECT * FROM mixed_records WHERE id=?",(link["approval_id"],)).fetchone())
    return unpack(sql.execute("SELECT * FROM mixed_records WHERE id=?",(approval["body"]["plan"],)).fetchone())


def candidates(cities, alias, year):
    return sorted(r["id"] for r in cities if r["body"]["since"]<=year<=r["body"]["until"]
                  and alias in (r["body"]["name"],r["body"]["city_id"],*r["body"]["aliases"]))


def reasons(sql, plan):
    body = plan["body"]
    scope = body["scope"]
    changed = []
    if sql.execute("SELECT 1 FROM mixed_records WHERE kind='revoke' AND stream=?",(plan["id"],)).fetchone():
        changed.append("revoke")
    if not sql.execute("""SELECT 1 FROM research_sessions s JOIN session_bindings b ON s.id=b.session_id
            JOIN dataset_heads h ON h.snapshot_id=b.snapshot_id
            WHERE s.id=? AND s.state='active' AND s.data_binding_revision=b.revision AND b.revision=?
            AND s.purpose=? AND b.snapshot_id=?""",
            (scope["session"],body["binding_revision"],scope["purpose"],scope["panel"])).fetchone():
        changed.append("panel")
    for ref in body["dependencies"]:
        record = unpack(sql.execute("SELECT * FROM mixed_records WHERE id=?",(ref,)).fetchone())
        if sql.execute("""SELECT 1 FROM mixed_records WHERE owner_id=? AND kind=? AND stream=? AND version>?""",
                       (plan["owner_id"],record["kind"],record["stream"],record["version"])).fetchone():
            changed.append(record["kind"])
    cities = [unpack(row) for row in sql.execute("""SELECT * FROM mixed_records m WHERE owner_id=?
        AND kind='city' AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=m.id)""",(plan["owner_id"],))]
    for item in body["resolutions"]:
        if candidates(cities,item["alias"],item["year"]) != item["options"]:
            changed.append("alias")
    return sorted(set(changed))


def current(sql,snapshot):
    plan = plan_for(sql,snapshot)
    return not plan or not reasons(sql,plan)


def grant_scope(sql,actor,snapshot,principal,purpose,capability):
    plan = plan_for(sql,snapshot)
    if not plan:
        return
    if (actor.id!=plan["owner_id"] or principal!=actor.id or purpose!=plan["body"]["scope"]["purpose"]
            or capability!="compute" or linked(sql,snapshot)["role"]!="master" or reasons(sql,plan)):
        raise denied()


def construction(sql,actor,request):
    links = [r for s in request.sources.values() if (r:=linked(sql,s.snapshot_id))]
    base = linked(sql,request.base_snapshot_id)
    if not links and not base:
        return None
    if len(links)!=1 or links[0]["role"]!="indicator" or actor.kind!="owner":
        raise denied()
    approval = Records(sql,actor).get(links[0]["approval_id"],"disclose")
    if request.model_dump(mode="json") != approval["body"]["recipe"]:
        raise denied()
    plan = plan_for(sql,links[0]["snapshot_id"])
    check(not reasons(sql,plan),"联合使用条件已改变，需重新授权和披露审批","JOINT_STALE",409)
    return approval["id"]
