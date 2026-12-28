"""Versioned controlled capability (asset_twfe.v1) for authorized A0 panel TWFE estimation.

Keeps built-in `twfe.v1` pilot and `program.explore.v1` exploration paths intact.
Reuses Stata 18, Python scientific stack, pinned Stata for Economists Skill, and existing governance grants.
"""
import collections
import csv
import io
import math
from pathlib import Path
import re

from argoism import research_panel as panel
from argoism.core import Problem, digest, sha
from argoism.study_service import require

CAPABILITY = "asset_twfe.v1"
MODE = "asset_twfe"
SPEC_VERSION = "r2.asset_twfe.v1"
TEMPLATE_ID = "asset_twfe_v1"
VALIDATOR_VERSION = "asset_twfe_checks.v1"

ENTITY_COL = "_argo_id"
YEAR_COL = "_argo_year"
Y_COL = "_argo_y"
X_COLS = [
    "_argo_x",
    "_argo_c1", "_argo_c2", "_argo_c3", "_argo_c4", "_argo_c5",
    "_argo_c6", "_argo_c7", "_argo_c8", "_argo_c9",
]
CANON_HEADERS = [ENTITY_COL, YEAR_COL, Y_COL, *X_COLS]
MODEL_ROLES = [panel.X, *panel.C]
REQUIRED_ROLES = ["entity", "time", "outcome", *MODEL_ROLES]
CANON_TO_ROLE = dict(zip(X_COLS, MODEL_ROLES))
ROLE_TO_CANON = {
    "entity": ENTITY_COL,
    "time": YEAR_COL,
    "outcome": Y_COL,
    **dict(zip(MODEL_ROLES, X_COLS)),
}
NUMERIC_TYPES = {"integer", "decimal", "float", "number"}
KEY_TYPES_SUPPORTED = {"integer", "string"}
_INT_RE = re.compile(r"-?(?:0|[1-9][0-9]*)")
_POS_INT_RE = re.compile(r"[1-9][0-9]*")
_NONNEG_INT_RE = re.compile(r"0|[1-9][0-9]*")
_STATA_INT_MAX = 2_147_483_000
_STATA_DIAGS = {"ok", "empty", "stata_error"}
_PY_DIAGS = {"ok", "empty", "insufficient_clusters", "absorbed", "rank_review", "variance_review"}
_RESERVED_ENTITY_NAMES = {"code", "firm_id", "firm_no", "entity_id", "stkcd"}
_RESERVED_TIME_NAMES = {"year", "period", "yr", "fiscal_year"}
_KNOWN_KEY_ROLES = {
    **{n: "entity" for n in _RESERVED_ENTITY_NAMES},
    **{n: "time" for n in _RESERVED_TIME_NAMES},
}
_KNOWN_NON_KEY_ROLES = {
    "tfp_lp": "outcome",
    **{r.lower(): r for r in MODEL_ROLES},
}
_FORBIDDEN_ROLE_RE = re.compile(r"(^|_)(soe|hq)($|_)", re.IGNORECASE)

ATOL = 1e-8
RTOL = 1e-6


def _is_int_exact(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_finite_real(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _strict_json_int(v, label):
    if not _is_int_exact(v):
        raise ValueError(f"{label}必须为严格整数，当前为 {type(v).__name__}")
    return v


def _strict_csv_int(tok, label, *, nonneg=False, positive=False):
    if not isinstance(tok, str):
        raise ValueError(f"{label}必须为整数文本")
    s = tok.strip()
    pat = _POS_INT_RE if positive else (_NONNEG_INT_RE if nonneg else _INT_RE)
    if not pat.fullmatch(s):
        raise ValueError(f"{label}格式非法：{s}")
    return int(s)


def program(ext):
    return Path(__file__).with_name(f"twfe_asset.{ext}").read_text(encoding="utf-8")


def _parse_entity_key(raw, ktype):
    s = "" if raw is None else str(raw).strip()
    if s == "":
        raise ValueError("主键企业编码存在空值")
    if ktype == "integer":
        if not _INT_RE.fullmatch(s):
            raise ValueError(f"整数主键字段存在非法值：{s}")
        return int(s)
    return s


def _parse_year_key(raw, ktype):
    s = "" if raw is None else str(raw).strip()
    if s == "":
        raise ValueError("面板年份键存在空值")
    if not _INT_RE.fullmatch(s):
        raise ValueError(f"年份键必须为无损整数，发现非法值：{s}")
    val = int(s)
    if abs(val) > _STATA_INT_MAX:
        raise ValueError(f"年份键超出 Stata 面板整数安全范围：{val}")
    return val


def _parse_model_num(raw, col_name):
    if raw is None:
        return ""
    s = str(raw).strip()
    if s == "":
        return ""
    try:
        v = float(s)
    except ValueError as err:
        raise ValueError(f"模型列「{col_name}」包含非数值：{s}") from err
    if not math.isfinite(v):
        raise ValueError(f"模型列「{col_name}」包含非有限数值：{s}")
    return repr(0.0 if v == 0.0 else v)


def _role_default_candidates(role):
    if role == "entity":
        return ["code", "firm_id", "firm_no", "entity_id", "stkcd", "id"]
    if role == "time":
        return ["year", "period", "yr", "fiscal_year"]
    if role == "outcome":
        return ["TFP_LP", "tfp_lp"]
    return [role, role.lower()]


def _column_identities(col_meta):
    """Collect normalized physical name and all declared manifest aliases for a column."""
    idents = []
    raw_name = col_meta.get("name")
    if isinstance(raw_name, str) and raw_name.strip():
        idents.append(raw_name.strip())
    for alias in (col_meta.get("aliases") or []):
        if alias is not None:
            tok = str(alias).strip()
            if tok:
                idents.append(tok)
    seen = set()
    out = []
    for tok in idents:
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            out.append(tok)
    return out


def _identity_conflict_reason(col_meta, role, *, is_key_role):
    """Unified role-conflict and forbidden-token check across physical name and ALL aliases.

    Forbidden standalone tokens (hq/soe) always take precedence over valid role matches.
    """
    col_name = col_meta["name"]
    idents = _column_identities(col_meta)
    for tok in idents:
        m = _FORBIDDEN_ROLE_RE.search(tok)
        if m:
            if m.group(2).lower() == "hq":
                return f"字段「{col_name}」包含受限标识「{tok}」（hq 未授权替代或混入固定 TWFE 规格）"
            return f"字段「{col_name}」包含未获准标识「{tok}」（soe 禁止用于固定 TWFE 规格）"
    role_table = _KNOWN_KEY_ROLES if is_key_role else _KNOWN_NON_KEY_ROLES
    other_table = _KNOWN_NON_KEY_ROLES if is_key_role else _KNOWN_KEY_ROLES
    for tok in idents:
        low = tok.lower()
        owner_role = role_table.get(low)
        if owner_role is not None and owner_role != role:
            return f"经济变量角色冲突：字段「{col_name}」的标识「{tok}」属于 {owner_role}，不能映射为 {role}"
        cross_owner = other_table.get(low)
        if cross_owner is not None:
            return f"经济变量角色冲突：字段「{col_name}」的标识「{tok}」属于 {cross_owner}，不能映射为 {role}"
    return None


def auto_suggest_mapping(column_meta, key_fields):
    """Best-effort auto-mapping by exact physical name or manifest alias; excludes any conflicting column."""
    col_map = {c["name"]: c for c in column_meta}
    col_names = [c["name"] for c in column_meta]
    alias_map = {
        c["name"]: {str(a).strip().lower() for a in (c.get("aliases") or []) if a is not None and str(a).strip()}
        for c in column_meta
    }
    lower_lookup = {name.strip().lower(): name for name in col_names}
    key_set = set(key_fields or [])
    suggested = {}
    used = set()

    for role in REQUIRED_ROLES:
        candidates = _role_default_candidates(role)
        is_key_role = role in ("entity", "time")
        pool = [
            c for c in col_names
            if c not in used
            and (c in key_set if is_key_role else c not in key_set)
            and _identity_conflict_reason(col_map[c], role, is_key_role=is_key_role) is None
        ]
        hit = None
        for cand in candidates:
            exact = cand if cand in pool else lower_lookup.get(cand.lower())
            if exact and exact in pool:
                hit = exact
                break
        if hit is None:
            alias_hits = [c for c in pool if any(cand.lower() in alias_map[c] for cand in candidates)]
            if len(alias_hits) == 1:
                hit = alias_hits[0]
        if hit is None and is_key_role and len(key_fields) == 2:
            # Deterministic positional match only if standard name not present
            if role == "entity" and key_fields[0] in pool and not any(
                k in key_fields[0].lower() for k in ("year", "period", "yr")
            ):
                hit = key_fields[0]
            elif role == "time" and key_fields[1] in pool and any(
                k in key_fields[1].lower() for k in ("year", "period", "yr")
            ):
                hit = key_fields[1]
        if hit:
            suggested[role] = hit
            used.add(hit)
    return suggested


def resolve_mapping(column_meta, key_fields, key_types, requested_mapping=None):
    """Validate complete, unique, authorized 13-role mapping against asset manifest & key types."""
    col_map = {c["name"]: c for c in column_meta}
    allowed = set(col_map.keys())
    require(len(key_fields) == 2, "资产双向固定效应要求恰好 2 个主键列")
    require(all(kt in KEY_TYPES_SUPPORTED for kt in key_types),
            f"主键类型仅支持 integer/string，当前为：{key_types}")

    if requested_mapping is None:
        mapping = auto_suggest_mapping(column_meta, key_fields)
    else:
        require(isinstance(requested_mapping, dict), "字段映射必须为对象")
        mapping = {}
        for k, v in requested_mapping.items():
            require(isinstance(k, str), "字段映射角色名必须为文本")
            if v is None:
                continue
            require(isinstance(v, str), f"字段映射值「{k}」必须为列名文本")
            sk, sv = k.strip(), v.strip()
            if sv:
                mapping[sk] = sv

    extra_roles = sorted(set(mapping.keys()) - set(REQUIRED_ROLES))
    require(not extra_roles, f"字段映射包含未知角色：{'、'.join(extra_roles)}")
    missing_roles = [r for r in REQUIRED_ROLES if not mapping.get(r)]
    require(not missing_roles, f"字段映射缺少必需角色：{'、'.join(missing_roles)}")

    # Validate ONLY mapped columns: unauthorized, duplicate, unified physical+alias forbidden/role conflicts.
    seen_cols = {}
    lower_allowed = {name.strip().lower(): name for name in allowed}
    key_set = set(key_fields)
    for role in REQUIRED_ROLES:
        cname = mapping[role]
        require(cname in allowed, f"映射字段「{cname}」（{role}）不在当前获准授权列中")
        conflict = _identity_conflict_reason(col_map[cname], role, is_key_role=(role in ("entity", "time")))
        require(conflict is None, conflict)
        require(cname not in seen_cols,
                f"字段「{cname}」被重复映射至「{seen_cols.get(cname)}」与「{role}」")
        seen_cols[cname] = role

        if role not in ("entity", "time"):
            # If the exact canonical column exists in authorized columns, forbid silently substituting another column!
            canon_target = "tfp_lp" if role == "outcome" else role.lower()
            present_canon = lower_allowed.get(canon_target)
            if present_canon and present_canon not in key_set:
                require(cname == present_canon,
                        f"存在标准字段「{present_canon}」，禁止用「{cname}」替代固定角色 {role}")

    ent_col, yr_col = mapping["entity"], mapping["time"]
    require({ent_col, yr_col} == set(key_fields),
            f"实体/时间主键映射（{ent_col}、{yr_col}）必须严格匹配资产主键（{'、'.join(key_fields)}）")

    key_type_map = dict(zip(key_fields, key_types))
    yr_type = key_type_map[yr_col]
    require(yr_type == "integer",
            f"时间键「{yr_col}」须为 integer 类型以无损表达年份，当前为 {yr_type}")

    for role in ("outcome", *MODEL_ROLES):
        cname = mapping[role]
        ctype = col_map[cname]["physical_type"]
        require(ctype in NUMERIC_TYPES,
                f"模型变量「{role}」映射字段「{cname}」类型为 {ctype}，须为数值类型")

    detail = []
    for role in REQUIRED_ROLES:
        cname = mapping[role]
        meta = col_map[cname]
        raw_unit = str(meta.get("unit") or "").strip()
        canon_names = (
            _RESERVED_ENTITY_NAMES if role == "entity"
            else (_RESERVED_TIME_NAMES if role == "time"
                  else ({"tfp_lp"} if role == "outcome" else {role.lower()}))
        )
        is_alias = cname.lower() not in canon_names
        # Also detect declared unit mismatch hinting at another outcome on outcome/core roles
        unit_note = raw_unit or "未标注单位"
        detail.append(dict(
            role=role,
            canonical_col=ROLE_TO_CANON[role],
            source_col=cname,
            physical_type=meta["physical_type"],
            unit=unit_note,
            unit_missing=(not bool(raw_unit)),
            is_custom_alias=is_alias,
            role_kind="key" if role in ("entity", "time") else ("outcome" if role == "outcome" else ("exposure" if role == panel.X else "control")),
        ))
    return mapping, detail


def build_engine_projection(raw_bytes, field_mapping, key_fields, key_types, *, frozen_entity_map=None):
    """Normalize column names, order, and typed entity IDs into collision-free canonical CSV without dropping rows."""
    text = raw_bytes.decode("utf-8-sig") if isinstance(raw_bytes, (bytes, bytearray)) else str(raw_bytes or "")
    reader = csv.DictReader(io.StringIO(text))
    headers = list(reader.fieldnames or [])
    require(bool(headers), "授权投影 CSV 缺少表头")
    for role, cname in field_mapping.items():
        require(cname in headers, f"授权投影缺少映射列：{cname}（{role}）")

    key_type_map = dict(zip(key_fields, key_types))
    ent_col, yr_col = field_mapping["entity"], field_mapping["time"]
    ent_type, yr_type = key_type_map[ent_col], key_type_map[yr_col]

    parsed_rows = []
    seen_keys = set()
    raw_entities = {}
    for row in reader:
        try:
            ent_val = _parse_entity_key(row.get(ent_col), ent_type)
            yr_val = _parse_year_key(row.get(yr_col), yr_type)
        except ValueError as err:
            raise ValueError(str(err)) from err
        k_pair = (ent_val, yr_val)
        if k_pair in seen_keys:
            raise ValueError(f"授权投影存在重复面板主键：{list(k_pair)}")
        seen_keys.add(k_pair)
        sort_ek = (0, ent_val) if ent_type == "integer" else (1, ent_val)
        raw_entities[sort_ek] = ent_val
        num_vals = [
            _parse_model_num(row.get(field_mapping[r]), field_mapping[r])
            for r in ("outcome", *MODEL_ROLES)
        ]
        parsed_rows.append((sort_ek, ent_val, yr_val, num_vals))

    if frozen_entity_map is None:
        sorted_eks = sorted(raw_entities.keys())
        entity_map = [
            dict(id=idx, raw=raw_entities[ek], type=ent_type)
            for idx, ek in enumerate(sorted_eks, 1)
        ]
    else:
        entity_map = list(frozen_entity_map)
        expected_eks = sorted(raw_entities.keys())
        actual_eks = sorted((0, e["raw"]) if e["type"] == "integer" else (1, e["raw"]) for e in entity_map)
        require(actual_eks == expected_eks, "实体主键编码映射与冻结版本不一致")

    lookup_id = {
        (e["raw"], e["type"]): e["id"]
        for e in entity_map
    }
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CANON_HEADERS)
    for _, ent_val, yr_val, num_vals in parsed_rows:
        writer.writerow([lookup_id[(ent_val, ent_type)], yr_val, *num_vals])
    canon_bytes = buf.getvalue().encode("utf-8")
    return canon_bytes, entity_map, len(parsed_rows)


def _decode_keys(raw_pairs, entity_map, *, from_csv=False):
    if not isinstance(raw_pairs, list):
        raise ValueError("样本键集合必须为列表")
    by_id = {int(e["id"]): e["raw"] for e in entity_map}
    by_type = {int(e["id"]): e["type"] for e in entity_map}
    decoded = []
    seen = set()
    for pair in raw_pairs:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("样本键记录必须为二元 [实体, 年份] 对")
        if from_csv:
            eid = _strict_csv_int(pair[0], "Stata 样本键实体编号", positive=True)
            yr = _strict_csv_int(pair[1], "Stata 样本键年份")
        else:
            eid = _strict_json_int(pair[0], "Python 样本键实体编号")
            yr = _strict_json_int(pair[1], "Python 样本键年份")
        if abs(yr) > _STATA_INT_MAX:
            raise ValueError(f"样本键年份超出安全范围：{yr}")
        require(eid in by_id, f"引擎返回了未知的实体映射编号：{eid}")
        orig_ent = by_id[eid]
        et = by_type[eid]
        tk = (orig_ent, yr)
        require(tk not in seen, f"引擎返回了重复样本键：{list(tk)}")
        seen.add(tk)
        decoded.append(((0, orig_ent) if et == "integer" else (1, orig_ent), yr, [orig_ent, yr]))
    decoded.sort(key=lambda item: (item[0], item[1]))
    keys = [item[2] for item in decoded]
    return keys, digest(keys)


def estimate_sample(canon_bytes):
    """Lightweight pre-approval estimate of complete cases and singleton losses (never fed to engines)."""
    reader = csv.DictReader(io.StringIO(canon_bytes.decode("utf-8")))
    rows = []
    raw_rows = 0
    for rec in reader:
        raw_rows += 1
        vals = [str(rec[c]).strip() for c in (Y_COL, *X_COLS)]
        if any(v == "" for v in vals):
            continue
        rows.append((int(rec[ENTITY_COL]), int(rec[YEAR_COL])))
    complete = len(rows)
    rounds = []
    while rows:
        ec = collections.Counter(r[0] for r in rows)
        yc = collections.Counter(r[1] for r in rows)
        kept = [r for r in rows if ec[r[0]] > 1 and yc[r[1]] > 1]
        if len(kept) == len(rows):
            break
        rounds.append(len(rows) - len(kept))
        rows = kept
    final_n = len(rows)
    final_g = len({r[0] for r in rows})
    years = sorted({r[1] for r in rows})
    return dict(
        raw_rows=raw_rows,
        complete=complete,
        missing_dropped=raw_rows - complete,
        rounds=rounds,
        singleton_dropped=sum(rounds),
        final_n=final_n,
        final_g=final_g,
        years=years,
        base=years[0] if years else None,
        meets_min_clusters=(final_g >= 30),
    )


def _stata_num(tok):
    if tok == ".":
        return None
    if tok in ("", "nan", "NaN", "inf", "-inf", "+inf", "Inf", "-Inf"):
        raise ValueError(f"Stata 结果表包含非法或非有限数值：{tok}")
    try:
        v = float(tok)
    except ValueError as err:
        raise ValueError(f"Stata 结果表包含非数值：{tok}") from err
    if not math.isfinite(v):
        raise ValueError(f"Stata 结果表包含非有限数值：{tok}")
    return v


def _parse_stata_keys_csv(sample_csv, entity_map):
    if not isinstance(sample_csv, str) or not sample_csv.strip():
        raise ValueError("Stata 样本键文件 (keys.csv) 为空")
    rows = list(csv.reader(io.StringIO(sample_csv)))
    if not rows:
        raise ValueError("Stata 样本键文件缺少表头")
    header = [c.strip() for c in rows[0]]
    if header != [ENTITY_COL, YEAR_COL]:
        raise ValueError(f"Stata 样本键表头非法：{header}")
    data_rows = [r for r in rows[1:] if any(str(c).strip() for c in r)]
    return _decode_keys(data_rows, entity_map, from_csv=True)


def parse_stata_report(report_text, sample_csv, entity_map):
    """Strictly parse canonicalized Stata report.txt + keys.csv without defaults or dict overwrites."""
    if not isinstance(report_text, str) or not report_text.strip():
        raise ValueError("Stata 结果表为空")
    lines = [ln.split() for ln in report_text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("Stata 结果表为空")

    single_keys = {"complete", "diagnostic", "model", "years", *X_COLS}
    seen_single = {}
    rounds = []
    for parts in lines:
        key = parts[0]
        if key == "round":
            if len(parts) != 2:
                raise ValueError(f"Stata round 行格式非法：{parts}")
            rounds.append(_strict_csv_int(parts[1], "Stata round 剔除行数", positive=True))
        elif key in single_keys:
            if key in seen_single:
                raise ValueError(f"Stata 结果表存在重复行：{key}")
            seen_single[key] = parts[1:]
        else:
            raise ValueError(f"Stata 结果表存在未知行类型：{key}")

    if "complete" not in seen_single or len(seen_single["complete"]) != 1:
        raise ValueError("Stata 结果表缺少唯一的 complete 行")
    complete = _strict_csv_int(seen_single["complete"][0], "Stata complete 样本数", nonneg=True)

    if "diagnostic" not in seen_single or len(seen_single["diagnostic"]) < 1:
        raise ValueError("Stata 结果表缺少唯一的 diagnostic 行")
    diag_parts = seen_single["diagnostic"]
    diag = diag_parts[0]
    if diag not in _STATA_DIAGS:
        raise ValueError(f"未知 Stata 诊断标志：{diag}")

    if diag == "empty":
        if len(diag_parts) != 1:
            raise ValueError("Stata empty 诊断行参数个数非法")
        if any(k in seen_single for k in ("model", "years", *X_COLS)):
            raise ValueError("Stata empty 诊断不应包含模型或估计行")
        if sum(rounds) != complete:
            raise ValueError("Stata empty 样本complete与rounds剔除总数不一致")
        if isinstance(sample_csv, str) and sample_csv.strip():
            orig_keys, sample_sha = _parse_stata_keys_csv(sample_csv, entity_map)
            if orig_keys:
                raise ValueError("Stata empty 诊断的 keys.csv 必须为空")
        else:
            orig_keys, sample_sha = [], digest([])
        return dict(
            diagnostic="empty", N=0, G=0, df=0, rank=0, stata_df_m=0, years=[], base=None,
            fe=["code", "year"], cluster="code", stata_model=None, stata_clustvar=None,
            complete=complete, rounds=rounds, omitted=[], estimates={},
            keys=orig_keys, sample_sha256=sample_sha,
        )

    if diag == "stata_error":
        if len(diag_parts) != 2:
            raise ValueError("Stata stata_error 诊断行缺少错误码")
        _strict_csv_int(diag_parts[1], "Stata 错误码", nonneg=True)
        if any(k in seen_single for k in ("model", "years", *X_COLS)):
            raise ValueError("Stata stata_error 诊断不应包含模型或估计行")
        return dict(
            diagnostic="stata_error", N=0, G=0, df=0, rank=0, stata_df_m=0, years=[], base=None,
            fe=["code", "year"], cluster="code", stata_model=None, stata_clustvar=None,
            complete=complete, rounds=rounds, omitted=[], estimates={},
            keys=[], sample_sha256=digest([]),
        )

    # diag == "ok"
    if len(diag_parts) != 1:
        raise ValueError("Stata ok 诊断行参数个数非法")
    model = seen_single.get("model")
    if not model or len(model) != 7:
        raise ValueError("Stata model 行缺失或字段数量不等于 7")
    n = _strict_csv_int(model[0], "Stata N", positive=True)
    g = _strict_csv_int(model[1], "Stata G", positive=True)
    rank = _strict_csv_int(model[2], "Stata rank", nonneg=True)
    df = _strict_csv_int(model[3], "Stata df", nonneg=True)
    m = _strict_csv_int(model[4], "Stata df_m", nonneg=True)
    stata_model, stata_clustvar = model[5], model[6]

    year_tokens = seen_single.get("years")
    if not year_tokens:
        raise ValueError("Stata 保留年份列表缺失")
    years = [_strict_csv_int(tok, "Stata 年份") for tok in year_tokens]
    if years != sorted(set(years)):
        raise ValueError("Stata 保留年份列表必须严格递增且无重复")

    orig_keys, sample_sha = _parse_stata_keys_csv(sample_csv, entity_map)
    if (
        n != len(orig_keys)
        or g != len({k[0] for k in orig_keys})
        or df != g - 1
        or stata_model != "fe"
        or stata_clustvar != ENTITY_COL
    ):
        raise ValueError("Stata 估计返回值与 e(sample) 样本键或模型/聚类元数据不符")
    if years != sorted({k[1] for k in orig_keys}):
        raise ValueError("Stata 保留年份列表与 e(sample) 实际年份集合不符")
    if complete - sum(rounds) != n:
        raise ValueError("Stata complete 与各轮 round 剔除之和及最终 N 不符")

    missing_est = [c for c in X_COLS if c not in seen_single]
    if missing_est:
        raise ValueError(f"Stata 结果表缺少必需估计行：{'、'.join(missing_est)}")
    estimates = {}
    omitted = []
    for c_col in X_COLS:
        toks = seen_single[c_col]
        if len(toks) != 5:
            raise ValueError(f"Stata 估计行 {c_col} 字段数量不等于 5")
        vals = [_stata_num(tok) for tok in toks]
        role = CANON_TO_ROLE[c_col]
        estimates[role] = vals
        if vals[1] is None or vals[1] == 0.0:
            omitted.append(role)
    return dict(
        diagnostic="ok",
        keys=orig_keys,
        sample_sha256=sample_sha,
        N=n, G=g, df=df, rank=rank, stata_df_m=m,
        years=years, base=years[0],
        fe=["code", "year"], cluster="code",
        stata_model=stata_model, stata_clustvar=stata_clustvar,
        complete=complete, rounds=rounds, omitted=omitted,
        estimates=estimates,
    )


def parse_python_payload(payload, entity_map):
    """Strictly validate raw canonical Python worker JSON and decode typed entity-year keys."""
    if not isinstance(payload, dict):
        raise ValueError("Python 回执必须为 JSON 对象")
    diag = payload.get("diagnostic")
    if not isinstance(diag, str) or diag not in _PY_DIAGS:
        raise ValueError(f"Python 回执 diagnostic 缺失或非法：{diag!r}")

    if "keys" not in payload or not isinstance(payload["keys"], list):
        raise ValueError("Python 回执缺少合法的 keys 列表")
    raw_keys = payload["keys"]
    orig_keys, sample_sha = _decode_keys(raw_keys, entity_map, from_csv=False) if raw_keys else ([], digest([]))

    for req_int in ("N", "G", "df", "rank", "complete"):
        if req_int not in payload:
            raise ValueError(f"Python 回执缺少必需整数字段：{req_int}")
    n = _strict_json_int(payload["N"], "Python N")
    g = _strict_json_int(payload["G"], "Python G")
    df = _strict_json_int(payload["df"], "Python df")
    rank = _strict_json_int(payload["rank"], "Python rank")
    complete = _strict_json_int(payload["complete"], "Python complete")
    if n < 0 or g < 0 or rank < 0 or complete < 0:
        raise ValueError("Python 回执计数字段不可为负数")

    if "rounds" not in payload or not isinstance(payload["rounds"], list):
        raise ValueError("Python 回执缺少合法的 rounds 列表")
    rounds = [_strict_json_int(r, "Python round") for r in payload["rounds"]]
    if any(r <= 0 for r in rounds):
        raise ValueError("Python 回执 rounds 须均为正整数")

    if "years" not in payload or not isinstance(payload["years"], list):
        raise ValueError("Python 回执缺少合法的 years 列表")
    years = [_strict_json_int(y, "Python year") for y in payload["years"]]
    if years != sorted(set(years)):
        raise ValueError("Python 回执 years 必须严格递增且无重复")

    base = payload.get("base")
    if years:
        base_int = _strict_json_int(base, "Python base")
        if base_int != years[0]:
            raise ValueError("Python 回执 base 与首个保留年份不符")
    elif base is not None:
        raise ValueError("Python 回执空年份时 base 必须为 null")
    else:
        base_int = None

    fe = payload.get("fe")
    if fe != ["code", "year"]:
        raise ValueError(f"Python 回执 fe 非法：{fe!r}")
    cluster = payload.get("cluster")
    if cluster != "code":
        raise ValueError(f"Python 回执 cluster 非法：{cluster!r}")
    omitted_raw = payload.get("omitted")
    if not isinstance(omitted_raw, list) or not all(isinstance(k, str) for k in omitted_raw):
        raise ValueError("Python 回执 omitted 必须为字符串列表")
    omitted = [CANON_TO_ROLE.get(k, k) for k in omitted_raw]

    if n != len(orig_keys) or g != len({k[0] for k in orig_keys}):
        raise ValueError("Python 回执 N/G 与实际样本键集合不符")
    if complete - sum(rounds) != n:
        raise ValueError("Python 回执 complete 与各轮 round 剔除之和及最终 N 不符")
    if years != sorted({k[1] for k in orig_keys}):
        raise ValueError("Python 回执 years 与实际样本键年份集合不符")

    out = dict(payload)
    out.update(
        diagnostic=diag, keys=orig_keys, sample_sha256=sample_sha,
        N=n, G=g, df=df, rank=rank, complete=complete,
        rounds=rounds, years=years, base=base_int,
        fe=["code", "year"], cluster="code", omitted=omitted,
    )

    if diag == "ok":
        if n <= 0 or g <= 0 or df != g - 1 or not years:
            raise ValueError("Python ok 回执的 N/G/df/years 不满足有效估计契约")
        est_raw = payload.get("estimates")
        if not isinstance(est_raw, dict):
            raise ValueError("Python ok 回执缺少 estimates 对象")
        if set(est_raw.keys()) != set(X_COLS):
            raise ValueError("Python ok 回执 estimates 变量集合与冻结 10 项不符")
        mapped = {}
        for c_col in X_COLS:
            arr = est_raw[c_col]
            if not isinstance(arr, list) or len(arr) != 5:
                raise ValueError(f"Python 估计向量 {c_col} 长度不等于 5")
            if not all(_is_finite_real(v) for v in arr):
                raise ValueError(f"Python 估计向量 {c_col} 存在缺失或非有限值")
            mapped[CANON_TO_ROLE[c_col]] = [float(v) for v in arr]
        out["estimates"] = mapped
    elif "estimates" in payload and isinstance(payload["estimates"], dict):
        mapped = {}
        for k, v in payload["estimates"].items():
            role = CANON_TO_ROLE.get(k, k)
            require(role not in mapped, f"Python 回执存在重复映射估计项：{role}")
            mapped[role] = v
        out["estimates"] = mapped
    return out


def _stata_payload_matches(reparsed, payload):
    for k in (
        "diagnostic", "N", "G", "df", "rank", "stata_df_m", "years", "base",
        "fe", "cluster", "stata_model", "stata_clustvar", "complete", "rounds",
        "omitted", "keys", "sample_sha256",
    ):
        if reparsed.get(k) != payload.get(k):
            return f"Stata 原始结果表与回执字段 {k} 不一致"
    r_est = reparsed.get("estimates") or {}
    p_est = payload.get("estimates") or {}
    if not isinstance(p_est, dict) or set(r_est.keys()) != set(p_est.keys()):
        return "Stata 原始结果表与回执估计变量集合不一致"
    for role, r_arr in r_est.items():
        p_arr = p_est.get(role)
        if not isinstance(p_arr, list) or len(p_arr) != len(r_arr):
            return f"Stata 原始结果表与回执变量 {role} 长度不一致"
        for rv, pv in zip(r_arr, p_arr):
            if rv is None or pv is None:
                if rv is not pv:
                    return f"Stata 原始结果表与回执变量 {role} 缺失状态不一致"
            elif not _is_finite_real(pv) or float(rv) != float(pv):
                return f"Stata 原始结果表与回执变量 {role} 数值不一致"
    return None


def _check_artifacts(plan, results, sv):
    issues = []
    tw_spec = plan.get("asset_twfe") or {}
    expected_input = tw_spec.get("canonical_input_sha256")
    entity_map = tw_spec.get("entity_map")
    for eng in ("Stata", "Python"):
        res = results.get(eng)
        if not isinstance(res, dict):
            issues.append(f"缺少 {eng} 执行记录")
            continue
        if res.get("success") is not True or res.get("exit") != 0:
            issues.append(f"{eng} 执行未成功（{res.get('diagnosis') or 'exit!=' + str(res.get('exit'))}）")
            continue
        pl = res.get("payload")
        if not isinstance(pl, dict):
            issues.append(f"{eng} 缺少结构化产物")
            continue
        try:
            rec_ok = bool(res.get("receipt") and res.get("receipt") == digest(pl))
        except (TypeError, ValueError):
            rec_ok = False
        if not rec_ok:
            issues.append(f"{eng} 回执摘要缺失或不匹配")
        if expected_input and res.get("input") != expected_input:
            issues.append(f"{eng} 输入投影摘要与冻结规范不符")
        exp_prog = (plan.get("program_digests") or {}).get(eng)
        if exp_prog and res.get("program") != exp_prog:
            issues.append(f"{eng} 执行程序摘要与冻结版本不符")
        exp_env = ((plan.get("spec") or {}).get("environment") or {}).get(eng)
        if exp_env and res.get("environment") != exp_env:
            issues.append(f"{eng} 运行环境指纹与冻结版本不符")
        if eng == "Stata":
            ver = str(res.get("version") or "")
            if not ver.startswith("18"):
                issues.append(f"Stata 版本不符预期（{ver or '未知'}）")
            if not (res.get("log") or "").strip():
                issues.append("缺少 Stata 日志 (job.log)")
            if not (res.get("table") or "").strip():
                issues.append("缺少 Stata 结果表 (report.txt)")
            if not (res.get("sample") or "").strip():
                issues.append("缺少 Stata 样本键文件 (keys.csv)")
            if (res.get("table") or "").strip() and (res.get("sample") or "").strip() and isinstance(entity_map, list):
                try:
                    reparsed = parse_stata_report(res["table"], res["sample"], entity_map)
                    mismatch = _stata_payload_matches(reparsed, pl)
                    if mismatch:
                        issues.append(mismatch)
                except (ValueError, Problem, TypeError, KeyError) as err:
                    issues.append(f"Stata 原始结果表校验失败：{str(err)[:120]}")
    if (sv or {}).get("status") != "verified":
        issues.append((sv or {}).get("reason") or "Stata for Economists 规则核验未通过")
    return issues


def _keys_types_valid(keys, entity_map):
    if not isinstance(keys, list):
        return False
    allowed_types = {e["type"] for e in entity_map} if isinstance(entity_map, list) else None
    seen = set()
    for pair in keys:
        if not isinstance(pair, list) or len(pair) != 2:
            return False
        ent, yr = pair[0], pair[1]
        if isinstance(ent, bool) or not isinstance(ent, (int, str)):
            return False
        if allowed_types is not None:
            et = "integer" if isinstance(ent, int) else "string"
            if et not in allowed_types:
                return False
        if not _is_int_exact(yr):
            return False
        tk = (type(ent).__name__, ent, yr)
        if tk in seen:
            return False
        seen.add(tk)
    return True


def _validate_payload_shape(pl, is_stata, entity_map):
    """Return dict of structural/type diffs without raising TypeError on malformed fields."""
    diffs = {}
    for int_k in ("N", "G", "df", "rank", "complete"):
        val = pl.get(int_k)
        if not _is_int_exact(val):
            diffs[f"{int_k}_type"] = f"expected_int_got_{type(val).__name__}"
        elif val < 0:
            diffs[f"{int_k}_range"] = "negative"
    if is_stata:
        dm = pl.get("stata_df_m")
        if not _is_int_exact(dm) or dm < 0:
            diffs["stata_df_m_type"] = f"expected_nonneg_int_got_{type(dm).__name__}"
    years = pl.get("years")
    if not isinstance(years, list) or not years or not all(_is_int_exact(y) for y in years) or years != sorted(set(years)):
        diffs["years_invalid"] = True
    base = pl.get("base")
    if not _is_int_exact(base) or (isinstance(years, list) and years and base != years[0]):
        diffs["base_invalid"] = True
    rounds = pl.get("rounds")
    if not isinstance(rounds, list) or not all(_is_int_exact(r) and r > 0 for r in rounds):
        diffs["rounds_invalid"] = True
    if pl.get("fe") != ["code", "year"]:
        diffs["fe_invalid"] = True
    if pl.get("cluster") != "code":
        diffs["cluster_invalid"] = True
    if not isinstance(pl.get("omitted"), list) or not all(isinstance(x, str) for x in pl.get("omitted")):
        diffs["omitted_invalid"] = True
    keys = pl.get("keys")
    if not _keys_types_valid(keys, entity_map):
        diffs["keys_invalid"] = True
    elif not diffs.get("N_type") and not diffs.get("G_type") and not diffs.get("df_type"):
        if pl["N"] != len(keys) or pl["G"] != len({(type(k[0]).__name__, k[0]) for k in keys}):
            diffs["ng_keys_mismatch"] = True
        if pl["df"] != pl["G"] - 1:
            diffs["df_invalid"] = True
        if not diffs.get("years_invalid") and pl["years"] != sorted({k[1] for k in keys}):
            diffs["years_keys_mismatch"] = True
        if not diffs.get("complete_type") and not diffs.get("rounds_invalid") and pl["complete"] - sum(pl["rounds"]) != pl["N"]:
            diffs["complete_rounds_mismatch"] = True
    return diffs


def safe_error_summary(plan, exc):
    """Build a safe quarantined terminal summary when conclusion/comparison raises unexpectedly."""
    tw_spec = (plan or {}).get("asset_twfe") or {}
    mapping = tw_spec.get("field_mapping") or {}
    reason = f"结果核验或汇总异常（{type(exc).__name__}），结果已隔离"
    tw = dict(
        capability=CAPABILITY,
        validator_version=VALIDATOR_VERSION,
        primary_engine="Stata",
        replication_engine="Python",
        match=False,
        quarantined=True,
        reportable=False,
        accepted=False,
        stage_failed="conclusion_error",
        headline_reason=reason,
        diagnostic="conclusion_error",
        tolerance=dict(atol=ATOL, rtol=RTOL),
        min_clusters=int(plan.get("min_clusters") or 30) if isinstance(plan, dict) else 30,
        statuses=dict(
            execution_status="异常",
            skill_status="unverified",
            sample_match=False,
            numeric_match=False,
            proof_status="未运行",
            acceptance_status="待人工审阅",
        ),
        differences={"error_type": type(exc).__name__},
        items=[],
        metadata=dict(stata=None, python=None),
        merged_estimates=None,
        direction=None,
        significance=None,
        contract=reason,
        replication="隔离",
        proof="未运行（本期不含 Lean 证明任务）",
        interpretation=panel.DESIGN["interpretation"],
        skill_verification=dict(applicable=True, status="unverified", reason=reason),
        field_mapping=mapping,
        outcome_source=mapping.get("outcome"),
        exposure_source=mapping.get(panel.X),
    )
    return dict(
        execution="异常",
        contract=reason,
        replication="隔离",
        proof=tw["proof"],
        interpretation=tw["interpretation"],
        direction=None,
        significance=None,
        slope_blocked=True,
        accepted=False,
        skill_verification=tw["skill_verification"],
        declarative_checks={},
        asset_twfe=tw,
    )


def evaluate_comparison(plan, results, sv):
    """Strict 4-stage comparison protocol for asset_twfe.v1. Stata is primary; Python is independent check."""
    raw_mc = plan.get("min_clusters", 30)
    min_clusters = raw_mc if _is_int_exact(raw_mc) and raw_mc > 0 else 30
    tw_spec = plan.get("asset_twfe") or {}
    mapping = tw_spec.get("field_mapping") or {}
    entity_map = tw_spec.get("entity_map")

    results = results if isinstance(results, dict) else {}
    artifact_issues = _check_artifacts(plan, results, sv)
    st_pl = (results.get("Stata") or {}).get("payload") if isinstance(results.get("Stata"), dict) else None
    py_pl = (results.get("Python") or {}).get("payload") if isinstance(results.get("Python"), dict) else None

    statuses = dict(
        execution_status="完成" if (isinstance(st_pl, dict) and isinstance(py_pl, dict)
                                  and (results.get("Stata") or {}).get("success") is True
                                  and (results.get("Python") or {}).get("success") is True) else "异常",
        skill_status="verified" if (sv or {}).get("status") == "verified" else "unverified",
        sample_match=None,
        numeric_match=None,
        proof_status="未运行",
        acceptance_status="待人工审阅",
    )

    def _meta(pl, is_stata):
        if not isinstance(pl, dict):
            return None
        base = {
            k: pl.get(k)
            for k in ("diagnostic", "N", "G", "df", "rank", "years", "base", "fe", "cluster", "complete", "rounds", "omitted", "sample_sha256")
        }
        if is_stata:
            base["stata_df_m"] = pl.get("stata_df_m")
            base["stata_model"] = pl.get("stata_model")
            base["stata_clustvar"] = pl.get("stata_clustvar")
            base["stata_version"] = (results.get("Stata") or {}).get("version")
        return base

    st_meta = _meta(st_pl, True)
    py_meta = _meta(py_pl, False)

    def _quarantine(stage, headline, diffs, diag=None, sample_m=None, num_m=None, items=None):
        statuses["sample_match"] = sample_m
        statuses["numeric_match"] = num_m
        return dict(
            capability=CAPABILITY,
            validator_version=VALIDATOR_VERSION,
            primary_engine="Stata",
            replication_engine="Python",
            match=False,
            quarantined=True,
            reportable=False,
            accepted=False,
            stage_failed=stage,
            headline_reason=headline,
            diagnostic=diag,
            tolerance=dict(atol=ATOL, rtol=RTOL),
            min_clusters=min_clusters,
            statuses=statuses,
            differences=diffs,
            items=items if items is not None else [],
            metadata=dict(stata=st_meta, python=py_meta),
            merged_estimates=None,
            direction=None,
            significance=None,
            contract=headline,
            replication="隔离",
            proof="未运行（本期不含 Lean 证明任务）",
            interpretation=panel.DESIGN["interpretation"],
            skill_verification=sv,
            field_mapping=mapping,
            outcome_source=mapping.get("outcome"),
            exposure_source=mapping.get(panel.X),
        )

    if artifact_issues:
        return _quarantine(
            "identity",
            "缺少合格日志、产物或原始结果表校验失败，结果已隔离" if any(
                x_kw in x for x in artifact_issues for x_kw in ("日志", "结果表", "样本")
            ) else artifact_issues[0],
            {"artifacts": artifact_issues},
            diag="artifact_or_skill_failed",
        )

    # Check engine diagnostics before numeric comparison
    st_diag, py_diag = st_pl.get("diagnostic"), py_pl.get("diagnostic")
    if st_diag != "ok" or py_diag != "ok":
        combined_diag = py_diag if py_diag != "ok" else st_diag
        msg_map = {
            "empty": "有效样本为空（剔除缺失与单例后为 0 行）",
            "absorbed": "核心解释变量被企业或年份固定效应完全吸收",
            "rank_review": "设计矩阵秩不足或自由度不足，无法稳健识别",
            "insufficient_clusters": "有效企业簇数不足（≤ 1），无法计算聚类标准误",
            "variance_review": "聚类标准误无效或非有限",
            "stata_error": "Stata 估计执行错误，结果已隔离",
        }
        return _quarantine(
            "diagnostic",
            msg_map.get(combined_diag, f"双引擎诊断异常：{combined_diag}"),
            {"diagnostic": [st_diag, py_diag]},
            diag=combined_diag,
            sample_m=(isinstance(st_pl.get("sample_sha256"), str) and st_pl.get("sample_sha256") == py_pl.get("sample_sha256")),
            num_m=False,
        )

    # Stage 2: Exact types, shapes, sample keys & discrete metadata (no unchecked comparisons!)
    diffs = {}
    st_shape = _validate_payload_shape(st_pl, True, entity_map)
    py_shape = _validate_payload_shape(py_pl, False, entity_map)
    if st_shape:
        diffs["stata_shape"] = st_shape
    if py_shape:
        diffs["python_shape"] = py_shape

    st_keys = st_pl.get("keys")
    py_keys = py_pl.get("keys")
    if not isinstance(st_keys, list) or not isinstance(py_keys, list):
        diffs["keys"] = "缺少最终样本键集合"
    elif "keys_invalid" not in st_shape and "keys_invalid" not in py_shape:
        try:
            st_rehash = digest(st_keys)
            py_rehash = digest(py_keys)
            if st_rehash != st_pl.get("sample_sha256") or py_rehash != py_pl.get("sample_sha256"):
                diffs["sample_sha256_integrity"] = [st_pl.get("sample_sha256"), py_pl.get("sample_sha256")]
            if st_keys != py_keys:
                diffs["keys_mismatch"] = dict(stata_n=len(st_keys), python_n=len(py_keys))
            if st_rehash != py_rehash:
                diffs["sample_sha256"] = [st_rehash, py_rehash]
        except (TypeError, ValueError):
            diffs["keys_unhashable"] = True

    for key in ("N", "G", "df", "rank", "years", "base", "fe", "cluster", "complete", "rounds", "omitted"):
        if st_pl.get(key) != py_pl.get(key):
            diffs[key] = [st_pl.get(key), py_pl.get(key)]

    years_list = st_pl.get("years") if isinstance(st_pl.get("years"), list) else []
    expected_rank = len(panel.C) + len(years_list)
    if st_pl.get("omitted") or py_pl.get("omitted"):
        diffs["omitted_vars"] = [st_pl.get("omitted"), py_pl.get("omitted")]
    if not st_shape.get("rank_type") and not py_shape.get("rank_type"):
        if st_pl.get("rank") != expected_rank or py_pl.get("rank") != expected_rank:
            diffs["rank_expected"] = dict(expected=expected_rank, stata=st_pl.get("rank"), python=py_pl.get("rank"))
    if st_pl.get("stata_model") != "fe":
        diffs["stata_model"] = [st_pl.get("stata_model"), "fe"]
    if st_pl.get("stata_clustvar") != ENTITY_COL:
        diffs["stata_clustvar"] = [st_pl.get("stata_clustvar"), ENTITY_COL]

    if _is_int_exact(st_pl.get("G")) and _is_int_exact(py_pl.get("G")):
        if st_pl["G"] < min_clusters or py_pl["G"] < min_clusters:
            return _quarantine(
                "clusters",
                f"有效企业簇数不足（当前 {min(st_pl['G'], py_pl['G'])} < {min_clusters}），结果已隔离",
                {"G": [st_pl["G"], py_pl["G"]], "min_clusters": min_clusters},
                diag="insufficient_clusters",
                sample_m=not any(k in diffs for k in ("keys_mismatch", "sample_sha256", "sample_sha256_integrity", "keys_invalid", "stata_shape", "python_shape")),
                num_m=None,
            )
    if diffs:
        sample_ok = not any(k in diffs for k in ("keys_mismatch", "sample_sha256", "sample_sha256_integrity", "keys", "keys_invalid", "keys_unhashable", "stata_shape", "python_shape"))
        headline = "样本或回执字段不合法，查看差异" if not sample_ok else "模型口径或秩不一致，查看差异"
        return _quarantine("sample", headline, diffs, diag="sample_or_meta_mismatch", sample_m=sample_ok, num_m=None)

    statuses["sample_match"] = True

    # Stage 3: All 50 numeric items (10 variables x 5 metrics); validate shapes & finiteness BEFORE arithmetic
    st_est = st_pl.get("estimates")
    py_est = py_pl.get("estimates")
    if not isinstance(st_est, dict) or not isinstance(py_est, dict):
        return _quarantine("numeric", "缺少估计结果对象，结果已隔离", {"estimates": "missing"}, diag="numeric_invalid", sample_m=True, num_m=False)
    extra_est = sorted((set(st_est.keys()) | set(py_est.keys())) - set(MODEL_ROLES))
    if extra_est:
        return _quarantine("numeric", "估计结果包含未知变量，结果已隔离", {"extra_vars": extra_est}, diag="numeric_invalid", sample_m=True, num_m=False)

    items = []
    num_diffs = {}
    metrics = ("b", "se", "p", "lower", "upper")
    max_abs_diff = 0.0
    for role in MODEL_ROLES:
        sv_arr = st_est.get(role)
        pv_arr = py_est.get(role)
        if not isinstance(sv_arr, list) or len(sv_arr) != 5 or not isinstance(pv_arr, list) or len(pv_arr) != 5:
            num_diffs[role] = "缺少完整 5 项估计值"
            continue
        role_all_finite = True
        for idx, met in enumerate(metrics):
            a, b = sv_arr[idx], pv_arr[idx]
            finite = _is_finite_real(a) and _is_finite_real(b)
            if not finite:
                role_all_finite = False
                num_diffs[f"{role}.{met}"] = dict(reason="non_finite_or_missing", stata=a, python=b)
                items.append(dict(variable=role, source_col=mapping.get(role, role), metric=met,
                                  stata=a, python=b, abs_diff=None, limit=None, matched=False))
                continue
            af, bf = float(a), float(b)
            limit = ATOL + RTOL * max(abs(af), abs(bf))
            adiff = abs(af - bf)
            max_abs_diff = max(max_abs_diff, adiff)
            ok = adiff <= limit
            if met == "se" and (af <= 0 or bf <= 0):
                ok = False
            if met == "p" and not (0.0 <= af <= 1.0 and 0.0 <= bf <= 1.0):
                ok = False
            if not ok:
                num_diffs[f"{role}.{met}"] = dict(stata=af, python=bf, abs_diff=adiff, limit=limit)
            items.append(dict(
                variable=role,
                source_col=mapping.get(role, role),
                metric=met,
                stata=af,
                python=bf,
                abs_diff=adiff,
                limit=limit,
                matched=ok,
            ))
        if role_all_finite:
            if not (float(sv_arr[3]) < float(sv_arr[4]) and float(pv_arr[3]) < float(pv_arr[4])):
                num_diffs[f"{role}.ci"] = "置信区间上下限倒置"
        else:
            num_diffs.setdefault(f"{role}.ci", "区间端点缺失或非有限")

    if num_diffs or len(items) != 50:
        has_nonfinite = any(isinstance(v, dict) and v.get("reason") == "non_finite_or_missing" for v in num_diffs.values())
        headline = "估计值缺失或非有限，结果已隔离" if has_nonfinite else "数值差异超出容差，查看差异"
        return _quarantine("numeric", headline, num_diffs, diag="numeric_mismatch", sample_m=True, num_m=False, items=items)

    statuses["numeric_match"] = True
    # R1-C: Stata is the SINGLE primary estimate source; Python is the independent replication check.
    st_core_b, st_core_se, st_core_p, st_core_lo, st_core_hi = [float(v) for v in st_est[panel.X]]
    py_core_b, _, py_core_p, _, _ = [float(v) for v in py_est[panel.X]]
    st_dir = "正向" if st_core_b > 0 else "负向" if st_core_b < 0 else "零"
    py_dir = "正向" if py_core_b > 0 else "负向" if py_core_b < 0 else "零"
    st_sig = "双侧显著" if st_core_p < 0.05 else "未达 5%"
    py_sig = "双侧显著" if py_core_p < 0.05 else "未达 5%"
    sig_disagree = (st_core_p < 0.05) != (py_core_p < 0.05)
    dir_disagree = (st_dir != py_dir)
    sig_note = (
        f"双侧检验在 p=0.05 阈值附近存在分类分歧（主估计 Stata：{st_sig}；复算 Python：{py_sig}），已保留两侧精确值"
        if sig_disagree else None
    )
    return dict(
        capability=CAPABILITY,
        validator_version=VALIDATOR_VERSION,
        primary_engine="Stata",
        replication_engine="Python",
        match=True,
        quarantined=False,
        reportable=True,
        accepted=False,
        stage_failed=None,
        headline_reason="双引擎样本与 50 项数值核对一致",
        diagnostic="ok",
        tolerance=dict(atol=ATOL, rtol=RTOL),
        min_clusters=min_clusters,
        max_abs_diff=max_abs_diff,
        has_numeric_diff=(max_abs_diff > 0.0),
        statuses=statuses,
        differences={},
        items=items,
        metadata=dict(stata=st_meta, python=py_meta),
        merged_estimates={r: [float(v) for v in st_est[r]] for r in MODEL_ROLES},
        core=dict(variable=panel.X, source_col=mapping.get(panel.X, panel.X),
                  b=st_core_b, se=st_core_se, p=st_core_p,
                  lower=st_core_lo, upper=st_core_hi, engine="Stata"),
        direction=st_dir,
        significance=st_sig,
        direction_by_engine=dict(stata=st_dir, python=py_dir),
        significance_by_engine=dict(stata=st_sig, python=py_sig),
        direction_disagreement=dir_disagree,
        significance_disagreement=sig_disagree,
        significance_note=sig_note,
        contract="已核对授权投影、冻结程序、Stata 主估计日志与 Python 独立复算",
        replication="一致",
        proof="未运行（本期不含 Lean 证明任务）",
        interpretation=panel.DESIGN["interpretation"],
        skill_verification=sv,
        field_mapping=mapping,
        outcome_source=mapping.get("outcome"),
        exposure_source=mapping.get(panel.X),
    )


def project_twfe_summary(summary):
    """Sanitized projection for Delegate / Agent views (no keys, entity_map, logs, tables, paths, or raw diff floats)."""
    if not isinstance(summary, dict):
        return None
    tw = summary.get("asset_twfe")
    if not isinstance(tw, dict):
        return None
    meta_st = (tw.get("metadata") or {}).get("stata") or {}
    raw_diffs = tw.get("differences") if isinstance(tw.get("differences"), dict) else {}
    return dict(
        capability=CAPABILITY,
        primary_engine=tw.get("primary_engine") or "历史未标注",
        replication_engine=tw.get("replication_engine") or "历史未标注",
        match=bool(tw.get("match")),
        quarantined=bool(tw.get("quarantined")),
        reportable=bool(tw.get("reportable")),
        stage_failed=tw.get("stage_failed"),
        headline_reason=tw.get("headline_reason"),
        diagnostic=tw.get("diagnostic"),
        tolerance=tw.get("tolerance"),
        max_abs_diff=tw.get("max_abs_diff") if tw.get("reportable") else None,
        statuses=tw.get("statuses"),
        difference_keys=sorted(raw_diffs.keys()),
        direction=tw.get("direction") if tw.get("reportable") else None,
        significance=tw.get("significance") if tw.get("reportable") else None,
        significance_disagreement=bool(tw.get("significance_disagreement")) if tw.get("reportable") else False,
        significance_note=tw.get("significance_note") if tw.get("reportable") else None,
        outcome_source=tw.get("outcome_source") or (tw.get("field_mapping") or {}).get("outcome"),
        exposure_source=tw.get("exposure_source") or (tw.get("field_mapping") or {}).get(panel.X),
        N=meta_st.get("N") if meta_st else None,
        G=meta_st.get("G") if meta_st else None,
        rounds=meta_st.get("rounds") if meta_st else None,
        complete=meta_st.get("complete") if meta_st else None,
        years=meta_st.get("years") if meta_st else None,
        base=meta_st.get("base") if meta_st else None,
    )
