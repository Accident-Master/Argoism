"""Frozen construction, review, publishing and replay through the common ledger."""
from dataclasses import dataclass
import json
from pathlib import Path
import platform

import pyarrow as pa

from argoism.access import effective_grant, includes, scoped, validated_selector, filter_contains
from argoism.access_contracts import Selector
from argoism.auth import Actor, identity, owner
from argoism.contracts import SnapshotRef
from argoism.core import Problem, audit, canonical, denied, digest, journal, now, sha, stable_id
from argoism.datasets import dictionary_hash, for_actor, insert_snapshot, load_snapshot
from argoism.format_contracts import TypedColumn
from argoism.format_io import classify, write_parquet
from argoism.format_service import Prepared, build_files, json_cell, load_data, register_initial
from argoism.format_views import wire_value
from argoism.research_contracts import Lag, ResearchManifest, ScriptChange
from argoism.research_engine import Table, execute, fields_for
from argoism.research_lineage import compare_columns, master_impact
from argoism.mixed_policy import construction
from argoism.research_structure import analytical_table, check_structure, invalid, source_table
from argoism.storage import corrupt


def environment():
    return {"engine":"argoism-recipe-1", "python":platform.python_version(),
            "pyarrow":pa.__version__, "lock_sha256":sha((Path(__file__).resolve().parents[1]/"uv.lock").read_bytes())}


def head(sql, dataset):
    result = sql.execute("SELECT snapshot_id FROM dataset_heads WHERE dataset_id=?", (dataset,)).fetchone()
    return result[0] if result else None


def conflicts(sql, request, dataset):
    checks = [("target",dataset,request.base_snapshot_id)]
    for role, source in request.sources.items():
        item = sql.execute("SELECT dataset_id FROM dataset_snapshots WHERE id=?", (source.snapshot_id,)).fetchone()
        if not item:
            raise denied(404)
        checks.append((role,item[0],source.snapshot_id))
    return [{"role":role,"expected":expected,"current":current}
            for role, ds, expected in checks if (current := head(sql,ds)) != expected]


def request_actor(sql, actor, entry, request):
    if entry["creator_id"] == actor.id:
        return actor
    row = sql.execute("""SELECT p.namespace_id,d.scopes_json FROM delegations d JOIN principals p ON p.id=d.principal_id
                        JOIN research_sessions s ON s.id=d.session_id
                        WHERE p.id=? AND s.id=? AND d.delegator_id=? AND d.revoked_at IS NULL
                        AND p.state='active' AND s.state='active' AND d.valid_from<=? AND d.expires_at>?""",
                      (entry["creator_id"],request.session_id,actor.id,now(),now())).fetchone()
    if not row:
        raise denied()
    return scoped(Actor(entry["creator_id"],"delegate",row["namespace_id"],request.session_id,
                        actor.id,frozenset(json.loads(row["scopes_json"]))),"change")


def scope_data(sql, actor, request, source, manifest, table, locked_scope):
    chosen = source.selector
    if locked_scope is not None:
        rules = locked_scope["filters"]
        limit = locked_scope["limit"]
        cols = locked_scope["columns"]
    elif chosen is not None:
        if not request.session_id or not source.grant_id:
            raise denied()
        grant = effective_grant(sql,actor,request.session_id,source.grant_id,source.snapshot_id,"compute")
        allowed = Selector.model_validate_json(grant["selector_json"])
        outer = validated_selector(allowed,manifest)
        inner = validated_selector(chosen,manifest)
        if (chosen.purpose != allowed.purpose or chosen.destination != allowed.destination or chosen.destination != "local"
            or not set(chosen.columns).issubset(allowed.columns)
            or (chosen.limit and allowed.limit and chosen.limit > allowed.limit)
            or any(field in outer and not filter_contains(outer[field], rule) for field,rule in inner.items())):
            raise denied()
        rules = [*outer.items(),*inner.items()]
        limit = chosen.limit or allowed.limit
        cols = chosen.columns
        if any(isinstance(step,Lag) for step in request.recipe.steps) and (limit or any(k == source.structure.wave for k,_ in rules)):
            raise Problem(403,"CONSTRUCTION_SCOPE","Lag needs access to preceding years; expand the source grant explicitly")
    else:
        if source.grant_id or actor.kind != "owner":
            raise denied()
        rules,limit,cols = [],None,table.column_names
    rows = []
    for row in table.select(cols).to_pylist():
        if all(includes(wire_value(row[name]),criterion) for name,criterion in rules):
            rows.append(row)
            if limit and len(rows)>=limit:
                break
    return rows, {"filters":rules,"limit":limit,"columns":cols,"grant_id":source.grant_id}


@dataclass
class Construction:
    data: bytes
    table: pa.Table
    fields: dict
    lock: dict
    report: dict
    source_refs: list
    synthetic: bool


def run(ledger, sql, actor, request, *, script=None, original=None):
    script = script if script is not None else canonical(request.recipe.model_dump(mode="json"))
    inputs, frames, source_refs, synthetic = {},{},[],False
    backend = for_actor(ledger,sql,actor)
    for role, source in request.sources.items():
        dataset, record, manifest = source_table(ledger,sql,actor,source.snapshot_id)
        if sum(file.size_bytes for file in manifest.files) > 16*1024*1024:
            raise invalid("Source exceeds the 16 MiB construction limit",sheet=role)
        table = analytical_table(backend,manifest)
        locked_scope = original["inputs"][role]["scope"] if original is not None else None
        rows,scope = scope_data(sql,actor,request,source,manifest,table,locked_scope)
        selected = pa.Table.from_pylist(rows, schema=table.select(scope["columns"]).schema)
        summary = check_structure(selected,source.structure,sheet=role)
        if set(summary["key_fields"]) != set(manifest.key_fields):
            raise invalid("Source statistical key differs from the published key",sheet=role)
        fields = {name:info for name,info in fields_for(table,role,manifest).items() if name in scope["columns"]}
        frames[role] = Table(rows,fields,source.structure)
        inputs[role] = {"dataset_id":dataset["id"],"snapshot_id":source.snapshot_id,
                        "manifest_hash":record["manifest_hash"],"dictionary_hash":manifest.dictionary_hash,
                        "objects":[file.sha256 for file in manifest.files],
                        "columns":[col.model_dump(mode="json") for col in manifest.columns if col.physical_name in fields],
                        "scope":scope,"row_count":len(rows)}
        source_refs.extend(manifest.source_refs)
        synthetic = synthetic or manifest.synthetic
    output,fields,report = execute(script,frames)
    key_names = report["structure"]["key_fields"]
    values = wire_rows(output)
    data = write_parquet(output)
    if len(data)>16*1024*1024:
        raise invalid("Output exceeds the 16 MiB construction limit")
    lock = {"inputs":inputs,"script_sha256":sha(script.encode()),"environment":environment(),
            "output_sha256":sha(data),"content_hash":digest({"schema":str(output.schema),"rows":values}),
            "keys_hash":digest([[row[name] for name in key_names] for row in values]),
            "rows":output.num_rows}
    return Construction(data,output,fields,lock,report,source_refs,synthetic)


def wire_rows(table):
    return [{name:json_cell(value) for name,value in row.items()} for row in table.to_pylist()]


def candidate(sql, actor, identifier):
    row = sql.execute("SELECT * FROM research_candidates WHERE id=?", (identifier,)).fetchone()
    if not row or row["owner_id"] != (actor.delegator_id or actor.id) or (actor.kind!="owner" and actor.id!=row["creator_id"]):
        raise denied(404)
    return row


def check_grants(sql, actor, request):
    if actor.kind != "owner":
        for source in request.sources.values():
            effective_grant(sql, actor, request.session_id, source.grant_id, source.snapshot_id, "compute")


def is_script(ledger, identifier):
    with ledger.connection() as sql:
        return bool(sql.execute("SELECT 1 FROM research_candidates WHERE id=?", (identifier,)).fetchone())


def create(ledger, header, key, request):
    with ledger.connection(write=True) as sql:
        actor = scoped(identity(sql,header),"change")
        if request.dataset_id:
            target, _, snap = load_snapshot(sql,actor,request.base_snapshot_id)
            if target["id"]!=request.dataset_id or snap.schema_version!=3:
                raise invalid("Use an existing research master as the target")
        construction(sql,actor,request)
        for source in request.sources.values():
            source_table(ledger,sql,actor,source.snapshot_id)
        check_grants(sql, actor, request)
        def make(operation):
            identifier = stable_id(actor.id,"research.candidate",key)
            dataset = request.dataset_id or stable_id(actor.namespace,"research.asset",identifier)
            sql.execute("INSERT INTO research_candidates VALUES (?,?,?,?,?,'draft',?,NULL,NULL,NULL,?)",
                        (identifier,actor.delegator_id or actor.id,actor.id,dataset,request.base_snapshot_id,
                         canonical(request.model_dump(mode="json")),now()))
            audit(sql,actor,"research_draft_created",identifier,operation,{})
            return {"candidate_id":identifier,"dataset_id":dataset,"kind":"script","state":"draft"}
        return journal(sql,actor.id,"research.create",key,request.model_dump(mode="json"),make)


def stage_location(backend, identifier):
    return backend.root/"staging"/(identifier+".bin")


def differences(old, output, keys):
    def index(data):
        return {tuple(row[name] for name in keys):row for row in data.to_pylist()}

    def label(key):
        return {name:json_cell(value) for name,value in zip(keys,key,strict=True)}

    if old is not None and any(old.schema.field(k).type != output.schema.field(k).type for k in keys):
        raise invalid("Changing a key type requires a new research master")
    left,right = (index(old) if old is not None else {}),index(output)
    cells = []
    for key in sorted(left.keys() & right.keys()):
        for field in sorted(set(left[key]) | set(right[key])):
            if left[key].get(field)!=right[key].get(field):
                cells.append({"key":label(key),"field":field,"before":json_cell(left[key].get(field)),
                              "after":json_cell(right[key].get(field))})
                if len(cells)>10000:
                    raise invalid("Review diff exceeds 10,000 changed cells")
    return {"added":[label(key) for key in sorted(right.keys()-left.keys())],
            "removed":[label(key) for key in sorted(left.keys()-right.keys())],"cells":cells}


def approval_hash(entry, review):
    return digest({"candidate_id":entry["id"], "dataset_id":entry["dataset_id"],
                   "request":json.loads(entry["request_json"]),
                   "review":{k:v for k,v in review.items() if k != "bound_hash"}})


def visibility(actor, entry, preview):
    value = {"candidate_id":entry["id"],"dataset_id":entry["dataset_id"],"base_snapshot_id":entry["base_snapshot_id"],
             "kind":"script","state":entry["state"],"name":json.loads(entry["request_json"])["name"],
             "published_snapshot_id":entry["published_snapshot_id"]}
    if preview and actor.kind=="owner":
        value.update(preview)
    elif preview:
        value.update(bound_hash=preview["bound_hash"],row_count=preview["lock"]["rows"])
    if entry["conflict_json"] and actor.kind=="owner":
        value["conflicts"]=json.loads(entry["conflict_json"])
    return value


def show(ledger, header, identifier):
    with ledger.connection() as sql:
        actor = scoped(identity(sql,header),"change")
        row = candidate(sql,actor,identifier)
        check_grants(sql, actor, ScriptChange.model_validate_json(row["request_json"]))
        result=visibility(actor,row,json.loads(row["preview_json"]) if row["preview_json"] else None)
        if actor.kind=="owner":
            result["request"]=json.loads(row["request_json"])
        return result


def list_candidates(ledger, header):
    with ledger.connection() as sql:
        actor=owner(identity(sql,header))
        rows=sql.execute("""SELECT * FROM research_candidates WHERE owner_id=?
                        ORDER BY created_at DESC LIMIT 100""",(actor.id,))
        return {"candidates":[visibility(actor,row,None) for row in rows]}


def preview(ledger, header, key, identifier):
    with ledger.connection(write=True) as sql:
        actor = scoped(identity(sql,header),"change")
        entry = candidate(sql,actor,identifier)
        request = ScriptChange.model_validate_json(entry["request_json"])
        creator = request_actor(sql,actor,entry,request)
        check_grants(sql, creator, request)
        def inspect(operation):
            if entry["state"] not in ("draft","validated"):
                raise Problem(409,"NEEDS_REBASE","Create a new revision")
            if conflicts(sql,request,entry["dataset_id"]):
                raise Problem(409,"NEEDS_REBASE","A source or target version has changed")
            construction(sql,actor,request)
            script = canonical(request.recipe.model_dump(mode="json"))
            result = run(ledger,sql,creator,request,script=script)
            backend = for_actor(ledger,sql,actor)
            old = base = None
            if request.base_snapshot_id:
                _, _, base = load_snapshot(sql,actor,request.base_snapshot_id)
                if base.structure != request.recipe.output_structure:
                    raise invalid("Changing the key definition requires a new research master")
                old,_ = load_data(backend,base)
            diff = differences(old,result.table,result.report["structure"]["key_fields"])
            review = {"script":script,"definition_hash":digest(json.loads(script)), "lock":result.lock,
                      "report":result.report,"diff":diff,"execution":{"status":"succeeded","steps":result.report["steps"]}}
            review["sample"] = wire_rows(result.table.slice(0, 20))
            columns = proposed_columns(entry["dataset_id"],base,result.fields)
            changes = compare_columns(base,old,columns,result.table) if base else []
            # Use the candidate owner's downstream records. visibility() withholds
            # the entire review from delegates, including when reopening a draft.
            custodian = Actor(entry["owner_id"],"owner",actor.namespace)
            review["research_impact"] = master_impact(sql,custodian,request.base_snapshot_id,changes)
            review["bound_hash"] = approval_hash(entry,review)
            backend.stage(identifier,result.data)
            sql.execute("UPDATE research_candidates SET state='validated',preview_json=? WHERE id=?",(canonical(review),identifier))
            audit(sql,actor,"research_previewed",identifier,operation,{"output_sha256":result.lock["output_sha256"]})
            return {"candidate_id":identifier,"preview":review}
        record=journal(sql,actor.id,"research.preview",key,{"id":identifier},inspect)
        return visibility(actor,candidate(sql,actor,identifier),record["preview"])


def proposed_columns(dataset, base, fields):
    previous = {column.variable_id:column for column in base.columns} if base else {}
    columns = []
    for name, info in fields.items():
        identity_key = stable_id(dataset,info.identity)
        prior = previous.get(identity_key)
        proposed = TypedColumn(variable_id=identity_key, physical_name=name, physical_type=classify(info.dtype),
                               encoding=str(info.dtype),definition=info.definition,unit=info.unit)
        if prior:
            # A physical rename does not redefine the variable.
            relevant=("physical_type","encoding","definition","unit")
            proposed = proposed.model_copy(update={"revision":prior.revision+int(any(
                getattr(prior,k)!=getattr(proposed,k) for k in relevant))})
        columns.append(proposed)
    return columns


def publish_snapshot(sql, backend, actor, entry, request, run_result, review, operation, body):
    disclosure = construction(sql,actor,request)
    dataset = entry["dataset_id"]
    base = load_snapshot(sql,actor,request.base_snapshot_id)[2] if request.base_snapshot_id else None
    columns = proposed_columns(dataset,base,run_result.fields)
    identifier = stable_id(dataset,entry["id"])
    metadata = {"script":review["script"],"request":request.model_dump(mode="json"),
                "lock":review["lock"],"report":review["report"],"execution":review["execution"]}
    prepared=Prepared({},run_result.table,[("data.parquet",None,run_result.data),
                                           ("metadata.json",None,canonical(metadata).encode())],{})
    manifest=ResearchManifest(dataset_id=dataset,snapshot_id=identifier,version=base.version+1 if base else 1,
        parent_id=request.base_snapshot_id,grain=request.recipe.output_structure.kind,synthetic=run_result.synthetic,
        key_fields=run_result.report["structure"]["key_fields"],files=build_files(sql,backend,actor,prepared),
        columns=columns,dictionary_hash=dictionary_hash(columns),source_refs=run_result.source_refs,
        input_snapshot_refs=[SnapshotRef(dataset_id=pair["dataset_id"],snapshot_id=pair["snapshot_id"])
                             for pair in review["lock"]["inputs"].values()],
        transform_ref=review["definition_hash"],structure=request.recipe.output_structure,
        recipe_hash=review["definition_hash"],lock_hash=digest(review["lock"]),content_hash=review["lock"]["content_hash"],
        row_count=run_result.table.num_rows)
    if base is None:
        register_initial(sql,backend,actor,manifest,request.name)
    else:
        if base.synthetic!=manifest.synthetic:
            raise invalid("Use a separate master when source classification changes")
        insert_snapshot(sql,backend,manifest)
        changed=sql.execute("UPDATE dataset_heads SET snapshot_id=?,updated_at=? WHERE dataset_id=? AND snapshot_id=?",
                            (identifier,now(),dataset,request.base_snapshot_id)).rowcount
        if changed!=1:
            raise Problem(409,"NEEDS_REBASE","The target has changed")
    if disclosure:
        sql.execute("INSERT INTO mixed_outputs VALUES (?,?,?)",(identifier,disclosure,"master"))
    for name, info in run_result.fields.items():
        sql.executemany("INSERT INTO lineage_edges VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            [(identifier,name,review["lock"]["inputs"][role]["snapshot_id"],field,step,relation)
             for role,field,step,relation in sorted(info.dependencies)])
    sql.execute("UPDATE research_candidates SET state='published',published_snapshot_id=? WHERE id=?",(identifier,entry["id"]))
    audit(sql,actor,"research_published",identifier,operation,{"candidate_id":entry["id"],"bound_hash":review["bound_hash"],
          "lock_hash":manifest.lock_hash,"approval":"owner_confirm","reason":body.reason,"accept_loss":body.accept_loss})
    return {"snapshot_id":identifier,"dataset_id":dataset,"version":manifest.version,"content_hash":manifest.content_hash,
            "manifest_hash":digest(manifest.model_dump(mode="json")),"dictionary_hash":manifest.dictionary_hash}


def confirm(ledger, header, key, identifier, body, before_commit=None):
    conflict = None
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql,header))
        entry = candidate(sql,actor,identifier)
        request = ScriptChange.model_validate_json(entry["request_json"])
        def publish(operation):
            nonlocal conflict
            if entry["state"]=="needs_rebase":
                raise Problem(409,"NEEDS_REBASE","Create a new revision")
            if entry["state"]!="validated":
                raise Problem(409,"PREVIEW_MISMATCH","Preview this candidate before confirming")
            if ledger.team:
                from argoism.team import require_review
                require_review(sql,entry["creator_id"],identifier,body.expected_hash)
            review=json.loads(entry["preview_json"])
            if (body.expected_base != entry["base_snapshot_id"] or body.expected_hash != approval_hash(entry,review)
                or body.expected_hash != review["bound_hash"]):
                raise Problem(409,"PREVIEW_MISMATCH","Confirm the exact reviewed candidate")
            if any(join["left_only"] or join["right_only"] for join in review["report"]["joins"]) and not body.accept_loss:
                raise Problem(409,"MATCH_LOSS_REVIEW","Explicitly confirm matching losses")
            conflict=conflicts(sql,request,entry["dataset_id"])
            if conflict:
                raise Problem(409,"NEEDS_REBASE","A source or target version has changed")
            creator=request_actor(sql,actor,entry,request)
            backend=for_actor(ledger,sql,actor)
            try:
                staged=stage_location(backend,identifier).read_bytes()
            except OSError:
                raise corrupt() from None
            result=run(ledger,sql,creator,request,script=review["script"])
            if canonical(result.lock)!=canonical(review["lock"]) or sha(staged)!=result.lock["output_sha256"]:
                raise Problem(409,"PREVIEW_MISMATCH","The frozen inputs, script or output changed")
            publication=publish_snapshot(sql,backend,actor,entry,request,result,review,operation,body)
            if before_commit:
                before_commit({"candidate_id":identifier,"snapshot_id":publication["snapshot_id"],"operation_id":operation})
            return publication
        try:
            return journal(sql,actor.id,"research.confirm",key,{"candidate":identifier,**body.model_dump(mode="json")},publish)
        except Problem as error:
            if not conflict or error.code!="NEEDS_REBASE":
                raise
            sql.execute("UPDATE research_candidates SET state='needs_rebase',conflict_json=? WHERE id=?",
                        (canonical(conflict),identifier))
    raise Problem(409,"NEEDS_REBASE","A source or target version has changed")


def reconstruct(ledger, header, snapshot):
    with ledger.connection() as sql:
        actor = owner(identity(sql,header))
        _, _, manifest = load_snapshot(sql,actor,snapshot)
        if manifest.schema_version!=3:
            raise invalid("Select a research master")
        backend=for_actor(ledger,sql,actor)
        _, metadata=load_data(backend,manifest)
        if digest(metadata["lock"])!=manifest.lock_hash:
            raise corrupt()
        request=ScriptChange.model_validate(metadata["request"])
        result=run(ledger,sql,actor,request,script=metadata["script"],original=metadata["lock"])
        if canonical(result.lock)!=canonical(metadata["lock"]):
            raise Problem(409,"RECONSTRUCTION_MISMATCH","Frozen sources or environment no longer match the lock")
        return {"snapshot_id":snapshot,"content_hash":manifest.content_hash,"lock":result.lock,"report":result.report}
