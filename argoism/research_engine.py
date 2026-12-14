"""Execute the frozen, finite construction language over declared inputs."""
from collections import Counter
from dataclasses import dataclass, replace
from decimal import Decimal, DecimalException, ROUND_HALF_EVEN, localcontext
from time import monotonic

import pyarrow as pa

from argoism.core import digest
from argoism.format_io import check_limits, check_names
from argoism.format_service import json_cell
from argoism.research_contracts import Filter, Join, Lag, Numeric, Recipe, Select, Weighted
from argoism.research_structure import Structure, check_structure, invalid


@dataclass(frozen=True)
class Field:
    dtype: pa.DataType
    unit: str | None
    definition: str | None
    identity: str
    dependencies: frozenset


@dataclass
class Table:
    rows: list[dict]
    fields: dict[str, Field]
    structure: Structure


def fields_for(table, role, manifest):
    return {col.physical_name: Field(table.schema.field(col.physical_name).type, col.unit, col.definition,
             digest([manifest.dataset_id, col.variable_id]),
             frozenset({(role, col.physical_name, 0, "value")})) for col in manifest.columns}


def required(table, names, step):
    absent = set(names) - set(table.fields)
    if absent:
        raise invalid("Unknown input field", field=sorted(absent)[0], sheet=str(step))


def added(table, names, step):
    check_names(names, sheet=str(step))
    if set(names) & set(table.fields):
        raise invalid("Resolve duplicate output names before constructing", sheet=str(step))


def edges(table, names, step, role):
    return frozenset((source, field, step, role) if prior_role == "value" else (source,field,prior_step,prior_role)
                     for name in names for source,field,prior_step,prior_role in table.fields[name].dependencies)


def indexed(table, names, step, *, unique):
    counts = {}
    for n, row in enumerate(table.rows, 1):
        key = tuple(row[name] for name in names)
        if any(value is None or isinstance(value,str) and not value.strip() for value in key):
            raise invalid("Empty join or time key", row=n, field=", ".join(names), sheet=str(step))
        if unique and key in counts:
            raise invalid("Duplicate key violates declared cardinality", row=n, field=", ".join(names), sheet=str(step))
        counts[key] = row
    return counts


def join(table, right, step, index, summary, uses, occurrences):
    required(table, step.left, index)
    required(right, [*step.right,*step.columns], index)
    added(table, list(step.columns.values()), index)
    if (len(step.left) != len(step.right) or len(set(step.left)) != len(step.left)
        or len(set(step.right)) != len(step.right)):
        raise invalid("Join keys must pair distinct fields", sheet=str(index))
    for left_key, right_key in zip(step.left,step.right,strict=True):
        a,b = table.fields[left_key].dtype,right.fields[right_key].dtype
        if a != b and not (pa.types.is_signed_integer(a) and pa.types.is_signed_integer(b)):
            raise invalid("Join key types differ", field=left_key, sheet=str(index))
    left_index = indexed(table,step.left,index,unique=step.cardinality=="1:1")
    right_index = indexed(right,step.right,index,unique=True)
    unmatched_left, matched, output = [], 0, []
    for row in table.rows:
        key = tuple(row[k] for k in step.left)
        found = right_index.get(key)
        if found is None:
            unmatched_left.append(key)
            if step.how == "inner":
                continue
        else:
            matched += 1
        output.append({**row, **{new:found[old] if found is not None else None for old,new in step.columns.items()}})
    missing_right = right_index.keys() - left_index.keys()
    summary.append({"step":index,"left_rows":len(table.rows),"right_rows":len(right.rows),
                    "left_matched":matched,"left_only":len(unmatched_left),"right_only":len(missing_right),
                    "right_matched":len(right.rows)-len(missing_right),"output_rows":len(output),
                    "dropped":len(table.rows)-len(output),"expanded":0,
                    "left_only_keys":[list(map(json_cell,key)) for key in sorted(set(unmatched_left))[:20]],
                    "right_only_keys":[list(map(json_cell,key)) for key in sorted(missing_right)[:20]]})
    dependencies = edges(table,step.left,index,"join") | edges(right,step.right,index,"join")
    # Inner joins select the sample. A left lookup only binds its own output and keys.
    fields = {name:replace(info, dependencies=info.dependencies | dependencies)
              if step.how == "inner" or name in step.left else info
              for name,info in table.fields.items()}
    pairs = [(table.fields[a].identity, right.fields[b].identity)
             for a,b in zip(step.left, step.right, strict=True)]
    for old,new in step.columns.items():
        info = right.fields[old]
        origin = info.identity
        slot = occurrences[origin]
        occurrences[origin] += 1
        # Number uses of this source variable only. Output aliases and unrelated
        # recipe steps do not enter the identity. The original binding keeps its ID.
        if uses[origin] > 1:
            info = replace(info, identity=digest(["join",origin,slot]) if slot else origin,
                           definition=digest(["join",info.definition,sorted(pairs),step.how]))
        fields[new] = replace(info, dependencies=info.dependencies | dependencies)
    table.rows = output
    table.fields = fields


def number(table, step, n):
    names = [step.field, *([step.denominator] if step.denominator else [])]
    required(table,names,n)
    added(table,[step.output],n)
    units = [step.from_unit, *([step.denominator_unit] if step.denominator else [])]
    if any(table.fields[name].unit != unit for name,unit in zip(names,units,strict=True)):
        raise invalid("Source units do not match the declared conversion", field=step.field, sheet=str(n))
    require_numeric(table,names,n)
    absent, zeros = 0, 0
    for row in table.rows:
        value = row[step.field]
        denominator = row[step.denominator] if step.denominator else 1
        absent += value is None or denominator is None
        zeros += denominator == 0
        row[step.output] = (decimal_value(Decimal(value)*Decimal(step.factor)/Decimal(denominator),step.scale)
                            if value is not None and denominator not in (None,0) else None)
    semantics = digest([step.model_dump(mode="json",exclude={"output"}),
                        [(table.fields[name].identity,table.fields[name].definition) for name in names]])
    concept = digest([step.op,step.output,[table.fields[name].identity for name in names]])
    table.fields[step.output] = Field(pa.decimal128(38,step.scale),step.unit,semantics,
                                      concept, edges(table,names,n,"value"))
    return {"step":n,"missing":absent,"zero_denominator":zeros}


def decimal_value(value, scale):
    return value.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_EVEN)


def require_numeric(table, names, index):
    for name in names:
        dtype = table.fields[name].dtype
        if not (pa.types.is_signed_integer(dtype) or pa.types.is_decimal(dtype)):
            raise invalid("Only exact numeric fields can be used in this operation", field=name, sheet=str(index))


def lag(table, step, n):
    keys = [*step.entity,step.year]
    if table.structure.kind != "panel" or table.structure.entity != step.entity or table.structure.wave != step.year:
        raise invalid("Lag requires a declared panel and its original annual key", sheet=str(n))
    required(table,[*keys,step.field],n)
    added(table,[step.output],n)
    index = indexed(table,keys,n,unique=True)
    for key,row in index.items():
        prior = index.get((*key[:-1],key[-1]-1))
        row[step.output] = prior[step.field] if prior is not None else None
    info = table.fields[step.field]
    table.fields[step.output] = replace(info, identity=digest([step.op,step.output,info.identity]),
        definition=digest([step.model_dump(mode="json",exclude={"output"}),info.definition,info.unit]),
        dependencies=edges(table,[step.field],n,"value") | edges(table,keys,n,"time"))


def cohorts(table, step, index, summary):
    keys = [step.cohort,step.wave]
    sources = [*keys,step.value,step.cell_weight_col]
    outputs = ["n","valid_n","excluded_n","sum_weight","missing_reason",step.output]
    if (table.structure.kind != "repeated_cross_section" or table.structure.wave != step.wave
        or len(set(sources)) != len(sources) or len(set(keys+outputs)) != len(keys+outputs)):
        raise invalid("Declare a repeated cross-section with distinct group, wave, value and weight", sheet=str(index))
    required(table,sources,index)
    require_numeric(table,[step.value,step.cell_weight_col],index)
    indexed(table,keys,index,unique=False)
    groups = {}
    weight_dtype = table.fields[step.cell_weight_col].dtype
    weight_scale = weight_dtype.scale if pa.types.is_decimal(weight_dtype) else 0
    for i,row in enumerate(table.rows,1):
        key = tuple(row[k] for k in keys)
        value,weight = row[step.value],row[step.cell_weight_col]
        if weight is None or weight <= 0:
            raise invalid("Weight must be present and strictly positive", row=i, field=step.cell_weight_col, sheet=str(index))
        cell = groups.setdefault(key,[0,0,Decimal(0),Decimal(0)])
        cell[0] += 1
        if value is not None:
            cell[1] += 1
            cell[2] += Decimal(weight)
            cell[3] += Decimal(value)*Decimal(weight)
    group_edges = edges(table,keys,index,"group")
    dependencies = group_edges | edges(table,[step.value],index,"value") | edges(table,[step.cell_weight_col],index,"weight")
    unit = table.fields[step.value].unit
    semantics = digest([step.model_dump(mode="json",exclude={"output"}),
                        [(table.fields[name].identity,table.fields[name].unit,table.fields[name].definition)
                         for name in sources]])
    fields = {key:table.fields[key] for key in keys}
    types = [pa.int64(),pa.int64(),pa.int64(),pa.decimal128(38,weight_scale),pa.string(),pa.decimal128(38,step.scale)]
    for name,dtype in zip(outputs,types,strict=True):
        concept = digest([step.op,name,[table.fields[source].identity for source in sources]])
        fields[name] = Field(dtype,unit if name == step.output else None,semantics,concept,
                             group_edges if name=="n" else dependencies)
    table.rows = [{**dict(zip(keys,key,strict=True)), "n":total, "valid_n":valid, "excluded_n":total-valid,
                   "sum_weight":weight, "missing_reason":None if valid else "no_valid_observations",
                   step.output:decimal_value(numerator/weight,step.scale) if valid else None}
                  for key,(total,valid,weight,numerator) in groups.items()]
    table.fields = fields
    table.structure = Structure(kind="pseudo_panel",entity=[step.cohort],wave=step.wave)
    summary.append({"step":index,"cells":len(groups),"excluded":sum(row["excluded_n"] for row in table.rows)})


def execute(script, sources):
    recipe = Recipe.model_validate_json(script)
    primary = sources[recipe.primary]
    table = Table([dict(row) for row in primary.rows],dict(primary.fields),primary.structure)
    occurrences = Counter(info.identity for info in primary.fields.values())
    uses = occurrences.copy()
    for step in recipe.steps:
        if isinstance(step, Join):
            right = sources[step.source]
            uses.update(right.fields[name].identity for name in step.columns if name in right.fields)
    counts, diagnoses, execution = [], [], []
    started = monotonic()
    try:
        with localcontext() as context:
            context.prec = 100
            for index,step in enumerate(recipe.steps,1):
                check_limits(len(table.rows),len(table.fields),started)
                input_rows = len(table.rows)
                if isinstance(step,Join):
                    join(table,sources[step.source],step,index,counts,uses,occurrences)
                elif isinstance(step,Select):
                    required(table,step.columns,index)
                    keys = set(table.structure.entity)
                    if table.structure.wave is not None:
                        keys.add(table.structure.wave)
                    if not keys.issubset(step.columns):
                        raise invalid("Select the original statistical keys, optionally renamed", sheet=str(index))
                    names = list(step.columns.values())
                    check_names(names,sheet=str(index))
                    table.fields = {dest:table.fields[source] for source,dest in step.columns.items()}
                    table.rows = [{dest:row[source] for source,dest in step.columns.items()} for row in table.rows]
                    current = table.structure
                    table.structure = Structure(kind=current.kind, entity=[step.columns[k] for k in current.entity],
                                                wave=step.columns.get(current.wave))
                elif isinstance(step,Filter):
                    required(table,[step.field],index)
                    dependency = edges(table,[step.field],index,"filter")
                    table.fields = {key:replace(info,dependencies=info.dependencies | dependency)
                                    for key,info in table.fields.items()}
                    before = len(table.rows)
                    table.rows = [row for row in table.rows if (row[step.field] is not None if step.comparison=="not_null"
                                  else type(row[step.field]) is type(step.value) and row[step.field]==step.value)]
                    diagnoses.append({"step":index,"excluded":before-len(table.rows)})
                elif isinstance(step,Numeric):
                    diagnoses.append(number(table,step,index))
                elif isinstance(step,Lag):
                    lag(table,step,index)
                elif isinstance(step,Weighted):
                    cohorts(table,step,index,diagnoses)
                execution.append({"step":index,"operation":step.op,"input_rows":input_rows,"output_rows":len(table.rows)})
            return finish(table,recipe,counts,diagnoses,execution,started)
    except (DecimalException,pa.ArrowException,OverflowError) as error:
        raise invalid("Construction exceeds the exact numeric range") from error


def finish(table, recipe, counts, diagnoses, execution, started):
    if len({info.identity for info in table.fields.values()}) != len(table.fields):
        raise invalid("Output fields must have distinct variable bindings")
    if not table.rows or table.structure != recipe.output_structure:
        raise invalid("Expected nonempty output with the declared statistical structure")
    check_limits(len(table.rows),len(table.fields),started)
    output = pa.table({name:pa.array([row[name] for row in table.rows],type=info.dtype)
                       for name,info in table.fields.items()})
    summary = check_structure(output,recipe.output_structure)
    output = output.sort_by([(name,"ascending") for name in summary["key_fields"]])
    return output, table.fields, {"structure":summary,"joins":counts,"diagnoses":diagnoses,"steps":execution}
