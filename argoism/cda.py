from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
import json
import unicodedata

from argoism.access import effective_grant, materialize, scoped
from argoism.access_contracts import Prepare, Selector
from argoism.auth import identity, owner
from argoism.cda_contracts import Tolerance
from argoism.contracts import Manifest
from argoism.core import Problem, audit, denied, digest, journal, stable_id, uid
from argoism.tabular import DECIMAL, read_csv

UNIT_SCALES = {
    "元": ("currency", 1), "万元": ("currency", 10000), "亿元": ("currency", 100000000),
    "人": ("population", 1), "万人": ("population", 10000), "年": ("year", 1),
}
NUMERIC = {"integer", "decimal"}


def invalid(message):
    return Problem(422, "CDA_INVALID", message)


def number(value):
    try:
        if len(value) <= 80 and DECIMAL.fullmatch(value):
            decimal = Decimal(value)
            if abs(decimal.adjusted()) <= 1000:
                return Fraction(decimal)
    except (InvalidOperation, ValueError):
        pass
    raise invalid("Use finite decimal values in the supported range")


def display(value):
    if value is None:
        return None
    with localcontext() as ctx:
        # Preserve finite input decimals and unit conversions exactly. Only
        # recurring statistical ratios use the fixed display precision.
        ctx.prec = max(40, len(str(abs(value.numerator))) + len(str(value.denominator)) * 4)
        return format((Decimal(value.numerator) / Decimal(value.denominator)).normalize(), "f")


def normalized(value):
    return unicodedata.normalize("NFKC", value or "").strip().casefold()


def unit_factor(left, right):
    if left == right and left:
        return Fraction(1)
    central, external = UNIT_SCALES.get(left), UNIT_SCALES.get(right)
    if central and external and central[0] == external[0]:
        return Fraction(external[1], central[1])
    return None


def match_basis(left, right):
    if normalized(left.physical_name) == normalized(right.physical_name):
        return "same_field_name"
    left_names = {normalized(name) for name in [left.physical_name, *left.aliases]}
    right_names = {normalized(name) for name in [right.physical_name, *right.aliases]}
    return "shared_alias" if (left_names & right_names) - {""} else None


def definition_conflict(left, right):
    central, external = normalized(left.definition), normalized(right.definition)
    if not central or not external:
        return "missing_definition"
    if central == external:
        return None
    for first, second, reason in (("名义", "实际", "nominal_vs_real"),
                                  ("常住", "户籍", "resident_vs_registered")):
        if (first in central and second in external) or (second in central and first in external):
            return reason
    return "definition_mismatch"


@dataclass(frozen=True)
class Side:
    manifest: Manifest
    selector: Selector
    grant_id: str
    rows: dict
    disclose_sources: bool

    @property
    def columns(self):
        return {col.physical_name: col for col in self.manifest.columns if col.physical_name in self.selector.columns}

    def evidence(self):
        m = self.manifest
        return {"dataset_id": m.dataset_id, "snapshot_id": m.snapshot_id, "version": m.version,
                "source_sha256": m.files[0].sha256, "dictionary_hash": m.dictionary_hash,
                "source_refs": [entry.model_dump() for entry in m.source_refs] if self.disclose_sources else [],
                "grant_id": self.grant_id,
                "selector": self.selector.model_dump(mode="json"), "visible_rows": len(self.rows)}


def sides(ledger, sql, actor, body, pair):
    scoped(actor, "data")
    result = []
    for grant_id, snapshot_id in zip((body.authority_grant_id, body.external_grant_id), pair, strict=True):
        grant = effective_grant(sql, actor, body.session_id, grant_id, snapshot_id, "download")
        selector = Selector.model_validate_json(grant["selector_json"])
        request = Prepare(session_id=body.session_id, grant_id=grant_id, snapshot_id=snapshot_id, selector=selector)
        from argoism.datasets import load_snapshot
        _, _, selected = load_snapshot(sql, actor, snapshot_id)
        if selected.schema_version != 1:
            raise invalid("CDA currently requires the legacy CSV panel format")
        payload, _, manifest = materialize(ledger, sql, actor, request, grant)
        if not manifest.key_fields or manifest.grain != "panel":
            raise invalid("CDA requires published CSV panel snapshots with primary keys")
        _, rows = read_csv(payload, manifest.key_fields)
        result.append(Side(manifest, selector, grant_id, rows, actor.kind == "owner"))
    if result[0].manifest.dataset_id == result[1].manifest.dataset_id:
        raise invalid("Choose separate authority and external assets")
    return result


def candidates(left, right):
    keys, measures = [], []
    left_keys, right_keys = left.manifest.key_fields, right.manifest.key_fields
    for name, source in left.columns.items():
        for other, target in right.columns.items():
            basis = match_basis(source, target)
            if not basis:
                continue
            detail = {"authority_field": name, "external_field": other, "basis": basis,
                      "authority_definition": source.definition, "external_definition": target.definition,
                      "authority_unit": source.unit, "external_unit": target.unit}
            if name in left_keys or other in right_keys:
                if (name in left_keys and other in right_keys and source.physical_type == target.physical_type
                    and not (source.definition and target.definition and definition_conflict(source, target))
                    and not (source.unit and target.unit and source.unit != target.unit)):
                    keys.append(detail)
                continue
            factor = unit_factor(source.unit, target.unit)
            reason = definition_conflict(source, target)
            if not reason and (source.physical_type not in NUMERIC or target.physical_type not in NUMERIC):
                reason = "non_numeric_measure"
            if not reason and factor is None:
                reason = "unit_mismatch"
            strict = source.unit == "年" or "政策年份" in normalized(source.definition)
            if strict and (source.physical_type != "integer" or target.physical_type != "integer" or factor != 1):
                reason = reason or "integer_policy_year_required"
            measures.append({**detail, "eligible": reason is None, "reason": reason,
                             "factor": display(factor), "policy": "integer_exact" if strict else "numeric"})
    return {"keys": keys, "measures": measures, "authority": left.evidence(), "external": right.evidence()}


def snapshot_pair(body):
    return body.authority_snapshot_id, body.external_snapshot_id


def suggestions(ledger, header, body):
    with ledger.connection() as sql:
        return candidates(*sides(ledger, sql, identity(sql, header), body, snapshot_pair(body)))


def tolerances(policy):
    bounds = tuple(number(value) for value in (policy.absolute, policy.relative, policy.near_zero))
    if any(value < 0 for value in bounds):
        raise invalid("Tolerances must be finite and nonnegative")
    return bounds


def confirm(ledger, header, key, body):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        left, right = sides(ledger, sql, actor, body, snapshot_pair(body))
        proposal = candidates(left, right)
        proposed_keys = {(row["authority_field"], row["external_field"]): row for row in proposal["keys"]}
        proposed_measures = {(row["authority_field"], row["external_field"]): row for row in proposal["measures"]}
        if (len(body.keys) != len(left.manifest.key_fields) or len(body.keys) != len(right.manifest.key_fields)
            or {row.authority_field for row in body.keys} != set(left.manifest.key_fields)
            or {row.external_field for row in body.keys} != set(right.manifest.key_fields)):
            raise invalid("Confirm one to one mapping for every key field")
        keys = []
        for pair in body.keys:
            accepted = proposed_keys.get((pair.authority_field, pair.external_field))
            if not accepted:
                raise invalid("Key names or aliases and types must agree")
            keys.append(accepted)
        keys.sort(key=lambda row: left.manifest.key_fields.index(row["authority_field"]))
        measures = []
        if len({row.authority_field for row in body.measures}) != len(body.measures) or len(
            {row.external_field for row in body.measures}
        ) != len(body.measures):
            raise invalid("Measures require a one to one mapping")
        for pair in body.measures:
            accepted = proposed_measures.get((pair.authority_field, pair.external_field))
            if not accepted or not accepted["eligible"] or pair.policy != accepted["policy"]:
                raise invalid("Select compatible proposed measures and preserve the comparison policy")
            tolerances(pair.tolerance)
            measures.append({**accepted, "tolerance": pair.tolerance.model_dump()})
        analysis = body.analysis
        if analysis:
            by_field = {row["authority_field"]: row for row in measures}
            if (len(keys) != 2 or left.columns[keys[0]["authority_field"]].physical_type != "string"
                or left.columns[keys[1]["authority_field"]].physical_type != "integer"
                or not (by_field.get(analysis.numerator, {}).get("authority_unit") == "亿元"
                        and by_field.get(analysis.denominator, {}).get("authority_unit") == "万人")
                or analysis.from_year >= analysis.to_year or not analysis.city.strip()):
                raise invalid("The GDP per capita recipe requires city/year keys, GDP in 亿元 and population in 万人")

        def save(operation):
            identifier = stable_id(actor.id, "cda.confirm", key)
            record = {"alignment_id": identifier, "owner_id": actor.id, "reason": body.reason,
                      "authority": proposal["authority"], "external": proposal["external"], "keys": keys,
                      "measures": measures, "analysis": analysis.model_dump() if analysis else None}
            audit(sql, actor, "cda_mapping_confirmed", identifier, operation,
                  {"mapping_hash": digest(record), "reason": body.reason})
            return record
        return journal(sql, actor.id, "cda.confirm", key, body.model_dump(mode="json"), save)


def alignment(sql, actor, identifier):
    row = sql.execute("""SELECT result_ref FROM operation_journal WHERE operation_type='cda.confirm'
                         AND target_ref=? AND actor_id=?""", (identifier, actor.delegator_id or actor.id)).fetchone()
    if not row:
        raise denied(404)
    return json.loads(row["result_ref"])


def normalized_key(row, names, columns):
    try:
        return tuple(str(int(row[name])) if columns[name].physical_type == "integer" else row[name]
                     for name in names)
    except ValueError:
        raise invalid("Invalid integer primary key") from None


def index_rows(rows, names, columns):
    keyed = {}
    for row in rows:
        key = normalized_key(row, names, columns)
        if key in keyed:
            raise invalid("Mapped primary keys must be unique")
        keyed[key] = row
    return keyed


def rows_by_key(side, mapping, role):
    names = [pair[f"{role}_field"] for pair in mapping]
    return index_rows(side.rows.values(), names, side.columns)


def comparison(central, outside, factor, tolerance, policy):
    if central in (None, "") or outside in (None, ""):
        return {"state": "both_missing" if not central and not outside else
                "authority_missing" if not central else "external_missing",
                "converted_external": display(number(outside) * factor) if outside else None,
                "absolute_difference": None, "relative_difference": None}
    c, x = number(central), number(outside) * factor
    a, b, near_zero = tolerance
    error = abs(x - c)
    limit = 0 if policy == "integer_exact" else a + b * abs(c)
    return {"state": "exact" if not error else "within_tolerance" if error <= limit else "outside_tolerance",
            "converted_external": display(x), "absolute_difference": display(error),
            "relative_difference": display(error / abs(c)) if c and abs(c) > near_zero else None}


def calculate(record, left, right):
    keys, measures = record["keys"], record["measures"]
    for side, role in ((left, "authority"), (right, "external")):
        required = {pair[f"{role}_field"] for pair in [*keys, *measures]}
        if not required <= side.columns.keys():
            raise denied()
    central, external = rows_by_key(left, keys, "authority"), rows_by_key(right, keys, "external")
    key_names = [pair["authority_field"] for pair in keys]
    summary, output = {}, []
    for measure in measures:
        local, outside = measure["authority_field"], measure["external_field"]
        factor, policy = number(measure["factor"]), measure["policy"]
        bounds = tolerances(Tolerance.model_validate(measure["tolerance"]))
        counts = dict.fromkeys(("exact", "within_tolerance", "outside_tolerance", "authority_missing",
                                "external_missing", "both_missing", "authority_only", "external_only"), 0)
        relative = []
        for key in sorted(central.keys() | external.keys()):
            c = central.get(key, {}).get(local)
            x = external.get(key, {}).get(outside)
            value = comparison(c, x, factor, bounds, policy)
            if key not in central:
                value["state"] = "external_only"
            elif key not in external:
                value["state"] = "authority_only"
            counts[value["state"]] += 1
            if c and x and value["relative_difference"] is not None:
                authority_value = number(c)
                relative.append(abs(number(x) * factor - authority_value) / abs(authority_value))
            output.append({"key": dict(zip(key_names, key, strict=True)), "measure": local,
                           "authority": c or None, "external": x or None, **value})
        paired = sum(counts[state] for state in ("exact", "within_tolerance", "outside_tolerance"))
        denominator = sum(bool(row[local]) for row in central.values())
        summary[local] = {**counts, "authority_valid": denominator,
                          "external_valid": sum(bool(row[outside]) for row in external.values()),
                          "joint_valid": paired, "common_keys": len(central.keys() & external.keys()),
                          "authority_rows": len(central), "external_rows": len(external),
                          "authority_valid_coverage": display(Fraction(paired, denominator)) if denominator else None,
                          "relative_defined_count": len(relative),
                          "max_relative_difference": display(max(relative)) if relative else None}
    report = {"alignment_id": record["alignment_id"], "mapping_hash": digest(record), "keys": keys,
              "measures": measures, "authority": left.evidence(), "external": right.evidence(),
              "summary": summary, "rows": output}
    return {**report, "report_hash": digest(report)}


def authorized_report(ledger, sql, actor, identifier, access):
    record = alignment(sql, actor, identifier)
    pair = record["authority"]["snapshot_id"], record["external"]["snapshot_id"]
    left, right = sides(ledger, sql, actor, access, pair)
    return record, left, right, calculate(record, left, right)


def report(ledger, header, identifier, access):
    with ledger.connection(write=True) as sql:
        actor = identity(sql, header)
        result = authorized_report(ledger, sql, actor, identifier, access)[3]
        audit(sql, actor, "cda_report_read", identifier, uid(), {
            "report_hash": result["report_hash"], **access.model_dump(),
        })
        return result
