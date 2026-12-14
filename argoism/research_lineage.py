"""Paths between frozen fields and impact based on observed or declared dependencies."""
from collections import defaultdict
import json

from argoism.auth import Actor, catalog_columns, identity, owner
from argoism.core import Problem, denied, digest
from argoism.datasets import for_actor, load_snapshot, verify_files
from argoism.format_service import load_data
from argoism.research_structure import analytical_table, invalid
from argoism.storage import corrupt


def source_heads_current(sql, snapshot_id):
    row=sql.execute("SELECT manifest_json FROM dataset_snapshots WHERE id=?", (snapshot_id,)).fetchone()
    if not row:
        return False
    manifest=json.loads(row[0])
    if manifest["schema_version"]!=3:
        return True
    from argoism.mixed_policy import current
    if not current(sql,snapshot_id):
        return False
    for item in manifest["input_snapshot_refs"]:
        head=sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?", (item["dataset_id"],)).fetchone()
        if not head or head[0]!=item["snapshot_id"]:
            return False
    return True


def verify_sources(ledger, sql, actor, manifest):
    if not source_heads_current(sql,manifest.snapshot_id):
        raise Problem(409,"RESEARCH_SOURCE_STALE","Construct and approve a new research master with current sources")
    custodian=Actor(actor.delegator_id or actor.id,"owner",actor.namespace)
    backend=for_actor(ledger,sql,custodian)
    _, meta=load_data(backend,manifest)
    if digest(meta["lock"])!=manifest.lock_hash:
        raise corrupt()
    for item in meta["lock"]["inputs"].values():
        _, row, old=load_snapshot(sql,custodian,item["snapshot_id"])
        if row["manifest_hash"]!=item["manifest_hash"] or row["dictionary_hash"]!=item["dictionary_hash"]:
            raise corrupt()
        verify_files(backend,old)


def field_visible(sql, actor, snapshot, field):
    try:
        _, _, manifest=load_snapshot(sql,actor,snapshot)
        names={col.physical_name for col in manifest.columns}
        visible=catalog_columns(sql,actor,snapshot,describe=True)
    except Problem as error:
        if error.status in (403,404):
            return False
        raise
    return field in names and (visible is None or field in visible)


def walk(sql, actor, origin, *, reverse):
    result, seen, queue = [], {origin}, [origin]
    while queue:
        current=queue.pop(0)
        if reverse:
            rows=sql.execute("SELECT * FROM lineage_edges WHERE source_snapshot_id=? AND source_field=?",current)
        else:
            rows=sql.execute("SELECT * FROM lineage_edges WHERE snapshot_id=? AND field=?",current)
        for row in rows:
            dest=((row["snapshot_id"],row["field"]) if reverse else (row["source_snapshot_id"],row["source_field"]))
            if not field_visible(sql,actor,*dest):
                continue
            edge = dict(row)
            for prefix in ("source_", ""):
                binding = sql.execute(
                    "SELECT variable_id,revision FROM snapshot_columns WHERE snapshot_id=? AND field=?",
                    (row[prefix+"snapshot_id"],row[prefix+"field"]),
                ).fetchone()
                edge[prefix+"variable_id"] = binding["variable_id"]
                edge[prefix+"revision"] = binding["revision"]
            result.append(edge)
            if dest not in seen:
                seen.add(dest)
                queue.append(dest)
    return result


def lineage(ledger, header, snapshot, field):
    with ledger.connection() as sql:
        actor=identity(sql,header)
        if not field_visible(sql,actor,snapshot,field):
            raise denied(404)
        key=(snapshot,field)
        anchor=sql.execute("SELECT * FROM snapshot_columns WHERE snapshot_id=? AND field=?",key).fetchone()
        revisions, originals = [], []
        upstream = walk(sql,actor,key,reverse=False)
        if actor.kind=="owner":
            rows=sql.execute("""SELECT c.*,r.column_json FROM snapshot_columns c JOIN variable_revisions r
                             USING(dataset_id,variable_id,revision,definition_hash)
                             JOIN dataset_snapshots s ON s.id=c.snapshot_id
                             WHERE c.dataset_id=? AND c.variable_id=? ORDER BY s.version""",
                             (anchor["dataset_id"],anchor["variable_id"]))
            revisions=[{**dict(row),"column":json.loads(row["column_json"])} for row in rows]
            for source_id in sorted({edge["source_snapshot_id"] for edge in upstream}):
                _,_,source=load_snapshot(sql,actor,source_id)
                originals.append({"snapshot_id":source_id,
                                  "originals":[item.model_dump(mode="json") for item in source.input_snapshot_refs],
                                  "sources":[item.model_dump(mode="json") for item in source.source_refs]})
        downstream = walk(sql,actor,key,reverse=True)
        uses = {"views":[], "runs":[]}
        if actor.kind == "owner":
            uses = consumers(sql,actor,snapshot,[field],downstream)
        return {"field":dict(anchor),"history":revisions,"upstream":upstream,"original_sources":originals,
                "downstream":downstream, **uses, "visibility":"owner" if actor.kind=="owner" else "authorized"}


def changed_fields(ledger,sql,actor,before,after):
    backend=for_actor(ledger,sql,actor)
    _,_,left=load_snapshot(sql,actor,before)
    _,_,right=load_snapshot(sql,actor,after)
    if left.dataset_id!=right.dataset_id or left.key_fields!=right.key_fields:
        raise invalid("Choose versions of the same asset with the same declared key")
    old=load_data(backend,left)[0] if left.schema_version==3 else analytical_table(backend,left)
    new=load_data(backend,right)[0] if right.schema_version==3 else analytical_table(backend,right)
    return compare_columns(left,old,right.columns,new)


def compare_columns(left,old,columns,new):
    """Compare the same variable bindings for a proposed or published snapshot."""
    def data(table):
        return {tuple(row[name] for name in left.key_fields):row for row in table.to_pylist()}
    old_rows,new_rows=data(old),data(new)
    left_cols={v.variable_id:v for v in left.columns}
    right_cols={v.variable_id:v for v in columns}
    changed=[]
    for identifier,col in left_cols.items():
        later=right_cols.get(identifier)
        field=col.physical_name
        values=(later is None or old_rows.keys()!=new_rows.keys() or
                any(row[field]!=new_rows[key][later.physical_name] for key,row in old_rows.items()))
        semantic=later is None or (col.unit,col.definition,col.physical_type)!=(later.unit,later.definition,later.physical_type)
        renamed=later is not None and later.physical_name!=field
        if values or semantic or renamed:
            item = {"field":field,"values_changed":values,"definition_changed":semantic,"renamed":renamed}
            if left.schema_version == 3:
                item["sample_changed"] = old_rows.keys() != new_rows.keys()
                if later and col.unit != later.unit:
                    item.update(old_unit=col.unit,new_unit=later.unit)
            changed.append(item)
    return changed


def classify_run(spec, affected):
    statuses = set()
    for item in spec["inputs"]:
        changed=affected.get(item["snapshot_id"],set())
        declared=spec.get("research_dependencies",{}).get(item["name"])
        if spec.get("stata_lock"):
            model=set(spec["stata_lock"]["fields"].values())
            statuses.add("affected" if model & changed else "unaffected")
        elif declared:
            refs=set(declared["values"]) | set(declared["sample"])
            if refs & changed:
                statuses.add("affected")
            elif declared["unknown"] and changed.intersection(item["selector"]["columns"]):
                statuses.add("unknown")
            elif set(declared["mentions"]) & changed:
                statuses.add("mention_only")
            else:
                statuses.add("unaffected")
        else:
            statuses.add("unknown" if changed.intersection(item["selector"]["columns"]) else "unaffected")
    return next((name for name in ("affected","unknown","mention_only") if name in statuses),"unaffected")


def consumers(sql, actor, before, fields, paths):
    """Resolve recorded projections and frozen run inputs without re-reading live data."""
    owner(actor)
    affected = defaultdict(set)
    affected[before].update(fields)
    for edge in paths:
        affected[edge["snapshot_id"]].add(edge["field"])
    views, runs = [], []
    for row in sql.execute("""SELECT result_ref FROM operation_journal
                              WHERE operation_type='input.prepare' ORDER BY created_at,id"""):
        view = json.loads(row[0])
        snapshot = view["snapshot_id"]
        selected = {column["name"] for column in view.get("fields", [])}
        matches = sorted(affected.get(snapshot, set()) & selected)
        if matches:
            views.append({"view_ref":view["view_ref"], "snapshot_id":snapshot, "fields":matches,
                          "row_count":view["row_count"], "view_hash":view["view_hash"]})
    for row in sql.execute("""SELECT r.id,r.state,r.spec_json FROM runs r
                              JOIN research_sessions s ON s.id=r.session_id
                              WHERE s.owner_id=? ORDER BY r.created_at,r.id""",(actor.id,)):
        spec = json.loads(row["spec_json"])
        matched = [item for item in spec["inputs"] if item["snapshot_id"] in affected]
        if not matched:
            continue
        inputs = []
        for item in matched:
            declaration = spec.get("research_dependencies",{}).get(item["name"])
            changes = affected[item["snapshot_id"]]
            if spec.get("stata_lock"):
                basis = "stata_template"
                values = set(spec["stata_lock"]["fields"].values())
            else:
                basis = "declared" if declaration else "unknown"
                values = set((declaration or {}).get("values",[]))
            inputs.append({"name":item["name"],"snapshot_id":item["snapshot_id"],"view_hash":item["view_hash"],
                           "basis":basis,"values":sorted(changes & values),
                           "sample":sorted(changes.intersection((declaration or {}).get("sample",[]))),
                           "mentions":sorted(changes.intersection((declaration or {}).get("mentions",[]))),
                           "selected":sorted(changes.intersection(item["selector"]["columns"]))})
        runs.append({"run_id":row["id"],"state":row["state"],"impact":classify_run(spec,affected),"inputs":inputs})
    return {"views":views,"runs":runs}


def propagation(sql, actor, snapshot, fields):
    owner(actor)
    paths = [edge for field in sorted(fields) for edge in walk(sql,actor,(snapshot,field),reverse=True)]
    return {"paths":paths, **consumers(sql,actor,snapshot,fields,paths)}


def preview_impact(sql, actor, manifest, diff):
    fields = {change["column"] for change in diff["cells"]}
    if None in fields:
        fields = {col.physical_name for col in manifest.columns}
    fields.update(change["column"] for change in diff["metadata"] if "column" in change)
    if not fields or not sql.execute("SELECT 1 FROM lineage_edges WHERE source_snapshot_id=?",
                                     (manifest.snapshot_id,)).fetchone():
        return None
    return {"fields":sorted(fields), **propagation(sql,actor,manifest.snapshot_id,fields)}


def master_impact(sql, actor, before, changes):
    if not before:
        return {"before":before,"fields":[],"paths":[],"views":[],"runs":[]}
    fields = {item["field"] for item in changes}
    return {"before":before,"fields":changes, **propagation(sql,actor,before,fields)}


def impact(ledger, header, before, after):
    with ledger.connection() as sql:
        actor = owner(identity(sql,header))
        changes = changed_fields(ledger,sql,actor,before,after)
        return {"after":after, **master_impact(sql,actor,before,changes)}
