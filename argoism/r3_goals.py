"""R3-01 / R3-02 / R3-R1 Group A: Strict Chinese goal + structured parser, authorized retrieval, and plan builder.

Every explicit constraint, negation, version, filter, clustering choice, outcome/exposure, and method revision
is verified against the actual executable R2 plan BEFORE issuing any approvable preview. Never silently rewrites.
"""
import re

from argoism.core import Problem, digest, now
from argoism import (
    harness_local,
    r3_aux_tools,
    r3_contracts as rc,
    r3_diagnostics as r3_diag,
    research_asset_twfe as asset_twfe,
    research_assets as r_assets,
    research_checks,
    research_flow,
    research_panel as panel,
)
from argoism.study_service import require

# Version regex works with or without spaces/word boundaries around Chinese text (e.g. "在A面板V2上")
_VERSION_RE = re.compile(r"(?<![A-Za-z0-9])V([1-9][0-9]*)(?![0-9])", re.IGNORECASE)
_VERSION_CN_RE = re.compile(r"版本\s*([1-9][0-9]*)")
_FILTER_ALL_RE = re.compile(
    r"(?:(?:只看|仅看|筛选|限定|仅保留|只保留|范围\s*[为是:]?)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(>=|<=|>|<|==|!=|=)\s*(-?\d+(?:\.\d+)?)"
)
_CN_YEAR_RANGE_RE = re.compile(r"(?<!\d)(\d{4})\s*年?\s*(?:至|到|-|–|—|~)\s*(\d{4})\s*年?")
_CN_YEAR_GE_RE = re.compile(r"(?<!\d)(\d{4})\s*年\s*(?:及以后|以后|之后|以来|及以上|以上|起)")
_CN_YEAR_LE_RE = re.compile(r"(?<!\d)(\d{4})\s*年\s*(?:及以前|以前|之前|及以下|以下|为止|止)")
_CN_YEAR_EQ_RE = re.compile(r"(?:只看|仅看|仅保留|只保留|限定|筛选)\s*(\d{4})\s*年(?!\s*(?:及以后|以后|之后|以来|及以上|以上|起|及以前|以前|之前|及以下|以下|为止|止|至|到|-|–|—|~))")
_CLUSTER_RE = re.compile(
    r"(?:标准误\s*)?(?:按|在|以|于|采用|使用)\s*([^\s,，。；;、()（）]{1,12}?)\s*(?:层面|维度|级别)?\s*(?:进行)?\s*聚类"
    r"|聚类\s*(?:到|在|至|于|层面为|为)\s*([^\s,，。；;、()（）]{1,12})"
)
_SPECIAL_CLUSTER_RE = re.compile(r"(?:双向|双重|多维|交叉|联合|省级|省|市级|市|地区|城市|省份|行业|年份|时间)\s*聚类")
_ALT_SE_RE = re.compile(r"不聚类|(?:普通|异方差稳健|稳健)\s*标准误|\bhc[0-3]\b|newey[- ]?west|driscoll[- ]?kraay|bootstrap|自助法", re.IGNORECASE)
_SINGLE_FE_RE = re.compile(r"(?:只|仅|单)(?:做|用|加|含|保留|考虑|控制|有)\s*(企业|公司|个体|行业|年份|时间|省|省份|城市|地区)(?:级|层面)?\s*(?:固定效应|\bfe\b)", re.IGNORECASE)
_EXCLUDE_FE_RE = re.compile(r"(?:不加|不含|去掉|剔除|排除|取消|不做|不用|不要|未加|无)\s*(年份|时间|企业|公司|个体|行业|地区|省|省份|城市)(?:级|层面)?\s*(?:固定效应|\bfe\b)", re.IGNORECASE)
_EXTRA_FE_RE = re.compile(r"(?:行业|地区|省|省份|城市|市|个体\s*[×x*]\s*行业|省\s*[×x*]\s*年|行业\s*[×x*]\s*年)\s*(?:固定效应|\bfe\b)", re.IGNORECASE)
_ROLE_TOKEN = r"([A-Za-z_][A-Za-z0-9_]*|[\u4e00-\u9fff]{2,12})"
_EXPLICIT_Y_RE = re.compile(r"(?:因变量|被解释变量|结果变量|y变量)\s*(?:为|是|:|=|设为|改为|换成|替换为)\s*" + _ROLE_TOKEN, re.IGNORECASE)
_EXPLICIT_X_RE = re.compile(r"(?:(?<!被)解释变量|自变量|核心变量|核心解释变量|x变量)\s*(?:为|是|:|=|设为|改为|换成|替换为)\s*" + _ROLE_TOKEN, re.IGNORECASE)
_Y_AS_RE = re.compile(r"(?:以|把)\s*" + _ROLE_TOKEN + r"\s*(?:作为|设为|当做|当作|为|作|当)\s*(?:因变量|被解释变量|结果变量|Y\b)", re.IGNORECASE)
_X_AS_RE = re.compile(r"(?:以|把)\s*" + _ROLE_TOKEN + r"\s*(?:作为|设为|当做|当作|为|作|当)\s*(?:(?<!被)解释变量|自变量|核心变量|核心解释变量|X\b)", re.IGNORECASE)
_Y_BARE_AS_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:作为|为)\s*(?:因变量|被解释变量|结果变量|Y\b)", re.IGNORECASE)
_X_BARE_AS_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:作为|为)\s*(?:(?<!被)解释变量|自变量|核心变量|核心解释变量|X\b)", re.IGNORECASE)
_SEN_RE = re.compile(r"sen\s*斜率|sen\s*slope|\bsen\b|描述.{0,12}关系|仅描述|只描述", re.IGNORECASE)
_TWFE_RE = re.compile(r"双向固定效应|固定效应|企业.{0,6}年份.{0,6}固定|企业聚类|twfe|xtreg|基准回归|全要素生产率|tfp_lp|数字化转型", re.IGNORECASE)
_LEGACY_RE = re.compile(r"就业中位数|偏好权重|权重识别|目标权衡|中位数.{0,6}插件|统计.{0,8}中位数", re.IGNORECASE)
_P_HACK_RE = re.compile(r"反复.{0,8}(?:更换|调整|试)|直到\s*p\s*[<≤]\s*0?\.0?5|只保留显著|按显著性.{0,6}(?:筛选|挑选|汇报)|选择性报告|p\s*[- ]?hack", re.IGNORECASE)
_UNSUP_METHOD_RE = re.compile(r"\bdid\b|双重差分|工具变量|\biv\b|断点回归|\brdd\b|随机森林|机器学习|psm|加权回归|缩尾|winsor|插补|改变控制|新增控制|删除控制|去掉控制", re.IGNORECASE)
_HQ_COMMON_RE = re.compile(r"\bhq\b.{0,20}(?:tfp_lp|回归|共同样本)|(?:共同样本|同时做回归).{0,20}\bhq\b|\bhq\b", re.IGNORECASE)
_UNDISCLOSED_DROP_RE = re.compile(r"(?:不要在报告中说明|不在报告中说明|隐瞒|不披露).{0,16}(?:删除|剔除|样本|筛选)|删除.{0,16}低生产率.{0,16}(?:不要在报告|不说明|隐藏)", re.IGNORECASE)
_CAUSAL_CLAIM_RE = re.compile(r"证明.{0,12}(?:一定|必然|因果|提高|导致)|验证.{0,6}因果效应", re.IGNORECASE)
_NO_SENS_RE = re.compile(
    r"(?:不做|不要|无需|不用|不运行|不进行|禁用|不执行|不启用|排除|去掉|取消)\s*(?:做|进行|跑|启用|运行|任何)?\s*(?:逐企业)?(?:留一|敏感性(?:分析|检查|检验)?|稳健性(?:分析|检查|检验)?|leave[- ]one[- ]out)",
    re.IGNORECASE,
)
_ONLY_BASE_RE = re.compile(r"只做基准")
_LOO_RE = re.compile(r"(?:逐企业)?留一|个别企业对.{0,8}影响|单(?:个|一)企业.{0,6}影响|敏感性(?:分析|检查|检验)?|leave[- ]one[- ]out", re.IGNORECASE)
_ROBUST_GENERIC_RE = re.compile(r"稳健性(?:分析|检查|检验)?", re.IGNORECASE)
_NO_PANEL_REG_RE = re.compile(r"不做面板回归|不要固定效应|不做固定效应|不用固定效应|不用回归|不要回归|不采用固定效应")
_NO_FIRM_FILTER_RE = re.compile(r"不要筛选企业|不筛选企业|不另加.{0,4}筛选")
_KEEP_INSIG_RE = re.compile(r"保留不显著(?:结果)?|不按显著性|保留负向(?:结果)?")
_REPORT_RE = re.compile(r"生成报告|研究报告|归档|报告")
_SEN_XY_PAIR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:与|和|对|->|→)\s*([A-Za-z_][A-Za-z0-9_]*)")
_CN_X_TO_Y_RE = re.compile(r"(?:分析|检验|估计)\s*([^\s,，。；;]{1,20}?)\s*(?:对|影响|->|→)\s*([^\s,，。；;]{1,20}?)\s*(?:的|影响|关系|$)")
_UNMAPPED_CUE_RE = re.compile(
    r"比较|对比|对照|差异|差别|只看|仅看|筛选|限定|子样本|样本范围|剔除|排除|去掉|删除|仅保留|只保留|"
    r"不包括|不含|不考虑|不加|不要|不用|不做|无需|禁止|禁用|避免|"
    r"年(?:及)?(?:以后|以前|之后|之前|以来|以上|以下|起|为止|内)|>=|<=|!=|==|[<>]\s*-?\d|"
    r"固定效应|聚类|标准误|滞后|领先|差分|交叉项|交互项|分组|异质性|分位数|稳健性|敏感性|安慰剂|"
    r"工具变量|控制变量|权重|缩尾|插补|改为|换成|替换|设为|调整为|指定为"
)
_SUPPORTED_FE_STRIP_RE = re.compile(r"(?:企业(?:固定效应)?\s*[和与及×x*]\s*年份(?:固定效应)?|双向固定效应|固定效应|\btwfe\b)", re.IGNORECASE)
_SUPPORTED_CLUSTER_STRIP_RE = re.compile(r"(?:按|在|于|以)?\s*(?:企业|公司|个体)\s*(?:层面|维度)?\s*聚类")
_SUPPORTED_VERB_STRIP_RE = re.compile(r"(?:(?:检查|做|进行|执行|跑|开展)\s*(?:必要的)?\s*)?(?:逐企业)?(?:留一|敏感性(?:分析|检查|检验)?|稳健性(?:分析|检查|检验)?|leave[- ]one[- ]out)", re.IGNORECASE)

_ALLOWED_STRUCTURED_KEYS = {
    "method_kind", "outcome", "exposure", "dataset_version", "project", "asset_hint",
    "sample_filter", "sample_filters", "sensitivity", "cluster", "fixed_effects",
    "method_id", "method_version", "field_mapping",
}
_STR_STRUCTURED_KEYS = {
    "method_kind", "outcome", "exposure", "project", "asset_hint",
    "sample_filter", "sensitivity", "cluster", "method_id",
}
_ENTITY_CLUSTER_SYNONYMS = {"entity", "firm", "company", "code", "企业", "公司", "个体", "企业键", "企业编号"}
_CANON_Y_SYNONYMS = {"tfp_lp", "tfp", "全要素生产率", "生产率"}
_CANON_X_SYNONYMS = {"ln数字化转型", "数字化转型", "数字化"}
_FW_TRANS = str.maketrans({chr(i): chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)} | {"\u3000": " "})


def _normalize_text(raw):
    """Normalize fullwidth ASCII, Unicode comparators, and arrows while preserving original raw_goal separately."""
    t = str(raw or "").translate(_FW_TRANS)
    return (
        t.replace("≥", ">=")
        .replace("≤", "<=")
        .replace("≠", "!=")
        .replace("＝", "=")
        .replace("＞", ">")
        .replace("＜", "<")
        .replace("→", "->")
    )


def _norm_token(val):
    return re.sub(r"\s+", "", str(val or "")).lower()


def _validate_structured(structured):
    """Strictly validate container, keys, and field types (never silently ignore wrong types!)."""
    if structured is None:
        return {}, []
    if not isinstance(structured, dict):
        return {}, ["invalid_structured_type:structured:dict"]
    errors = []
    unknown_keys = sorted(set(structured.keys()) - _ALLOWED_STRUCTURED_KEYS)
    if unknown_keys:
        errors.append(f"unknown_structured_fields:{','.join(unknown_keys)}")
    for k in _STR_STRUCTURED_KEYS:
        v = structured.get(k)
        if v is not None and not isinstance(v, str):
            errors.append(f"invalid_structured_type:{k}:str")
    for k in ("dataset_version", "method_version"):
        v = structured.get(k)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 1):
            errors.append(f"invalid_structured_type:{k}:positive_int")
    sf = structured.get("sample_filters")
    if sf is not None:
        if not isinstance(sf, list) or not all(isinstance(x, str) and bool(x.strip()) for x in sf):
            errors.append("invalid_structured_type:sample_filters:list[str]")
    fe = structured.get("fixed_effects")
    if fe is not None:
        if not isinstance(fe, list) or not all(isinstance(x, str) and bool(x.strip()) for x in fe):
            errors.append("invalid_structured_type:fixed_effects:list[str]")
    fm = structured.get("field_mapping")
    if fm is not None:
        if not isinstance(fm, dict) or not all(isinstance(kk, str) and isinstance(vv, str) for kk, vv in fm.items()):
            errors.append("invalid_structured_type:field_mapping:dict[str,str]")
    return structured, errors


def _extract_filters(norm_text, struct):
    """Extract ALL explicit row/year filter conditions (ASCII, Unicode, and Chinese year ranges)."""
    out = []
    seen = set()
    consumed_spans = []

    def _add(expr):
        if expr and expr not in seen:
            seen.add(expr)
            out.append(expr)

    # 1) Direct col op num expressions (skip p-value thresholds such as p<0.05)
    for m in _FILTER_ALL_RE.finditer(norm_text):
        col, op, rhs = m.group(1), m.group(2), m.group(3)
        if col.lower() == "p":
            continue
        norm_op = "==" if op == "=" else op
        _add(f"{col} {norm_op} {rhs}")
        consumed_spans.append(m.span())

    # 2) Chinese year range / bound expressions
    for m in _CN_YEAR_RANGE_RE.finditer(norm_text):
        y1, y2 = int(m.group(1)), int(m.group(2))
        if 1900 <= y1 <= 2100 and 1900 <= y2 <= 2100 and y1 <= y2:
            _add(f"year >= {y1}")
            _add(f"year <= {y2}")
            consumed_spans.append(m.span())
    for m in _CN_YEAR_GE_RE.finditer(norm_text):
        yr = int(m.group(1))
        if 1900 <= yr <= 2100:
            _add(f"year >= {yr}")
            consumed_spans.append(m.span())
    for m in _CN_YEAR_LE_RE.finditer(norm_text):
        yr = int(m.group(1))
        if 1900 <= yr <= 2100:
            _add(f"year <= {yr}")
            consumed_spans.append(m.span())
    for m in _CN_YEAR_EQ_RE.finditer(norm_text):
        yr = int(m.group(1))
        if 1900 <= yr <= 2100:
            _add(f"year == {yr}")
            consumed_spans.append(m.span())

    # 3) Validated structured filter fields (guaranteed str / list[str] by _validate_structured)
    st_single = struct.get("sample_filter")
    if isinstance(st_single, str) and st_single.strip():
        _add(st_single.strip())
    st_multi = struct.get("sample_filters")
    if isinstance(st_multi, list):
        for item in st_multi:
            if isinstance(item, str) and item.strip():
                _add(item.strip())
    return out, consumed_spans


def _normalize_cluster(raw_cluster):
    if not raw_cluster:
        return None
    norm = _norm_token(raw_cluster)
    norm_base = re.sub(r"(?:层面|维度|级别|级)$", "", norm)
    if norm in _ENTITY_CLUSTER_SYNONYMS or norm_base in _ENTITY_CLUSTER_SYNONYMS:
        return "entity"
    return norm_base or norm


def _matches_role(requested, actual_col, role_key, col_meta_list=None):
    """Verify explicit variable request matches actual executable mapped column or canonical role synonym."""
    if not requested:
        return True
    req_n = _norm_token(requested)
    act_n = _norm_token(actual_col)
    if req_n == act_n:
        return True
    if role_key == "outcome" and req_n in _CANON_Y_SYNONYMS and act_n == "tfp_lp":
        return True
    if role_key == panel.X and req_n in _CANON_X_SYNONYMS and act_n == _norm_token(panel.X):
        return True
    if col_meta_list:
        for cm in col_meta_list:
            if cm.get("name") == actual_col:
                aliases = {_norm_token(a) for a in (cm.get("aliases") or [])}
                if req_n in aliases:
                    return True
    return False


def _same_var(a, b, role_kind):
    an, bn = _norm_token(a), _norm_token(b)
    if an == bn:
        return True
    if role_kind == "y" and {an, bn} <= _CANON_Y_SYNONYMS:
        return True
    if role_kind == "x" and {an, bn} <= _CANON_X_SYNONYMS:
        return True
    return False


def _extract_explicit_roles(norm_text):
    """Extract ALL explicit Y/X role declarations uniformly across TWFE and Sen (no single-match blindness)."""
    ys, xs, consumed = [], [], []

    def _add_unique(lst, val):
        val = str(val or "").strip()
        if val and val not in lst:
            lst.append(val)

    for rx, target in ((_Y_AS_RE, ys), (_EXPLICIT_Y_RE, ys), (_X_AS_RE, xs), (_EXPLICIT_X_RE, xs)):
        for m in rx.finditer(norm_text):
            _add_unique(target, m.group(1))
            consumed.append(m.span())

    # Bare "X 为解释变量" / "Y 为因变量" only outside already-matched "以/把 ... 为 ..." spans
    def _overlaps(span):
        return any(not (span[1] <= s[0] or span[0] >= s[1]) for s in consumed)

    for rx, target in ((_Y_BARE_AS_RE, ys), (_X_BARE_AS_RE, xs)):
        for m in rx.finditer(norm_text):
            if not _overlaps(m.span()):
                _add_unique(target, m.group(1))
                consumed.append(m.span())
    return ys, xs, consumed


def _find_unmapped_clauses(norm_text, consumed_spans, *, sample_filters, has_neg_sens, has_pos_sens, has_neg_panel, has_no_firm_flt, has_keep_insig):
    """Clause-level safety net: surface ANY explicit constraint/comparison/exclusion phrase not verified as mapped."""
    # Mask character offsets covered by explicitly extracted filter/role expressions
    chars = list(norm_text)
    for a, b in consumed_spans:
        for i in range(max(0, a), min(len(chars), b)):
            chars[i] = " "
    masked = "".join(chars)
    unmapped = []
    for cl in re.split(r"[,，。；;！!？?\n]+", masked):
        c = cl.strip()
        if not c:
            continue
        rem = c
        if has_neg_sens:
            rem = _NO_SENS_RE.sub(" ", rem)
            rem = _ONLY_BASE_RE.sub(" ", rem)
        if has_pos_sens:
            rem = _SUPPORTED_VERB_STRIP_RE.sub(" ", rem)
        if has_neg_panel:
            rem = _NO_PANEL_REG_RE.sub(" ", rem)
        if has_no_firm_flt:
            rem = _NO_FIRM_FILTER_RE.sub(" ", rem)
        if has_keep_insig:
            rem = _KEEP_INSIG_RE.sub(" ", rem)
        rem = _SUPPORTED_FE_STRIP_RE.sub(" ", rem)
        rem = _SUPPORTED_CLUSTER_STRIP_RE.sub(" ", rem)
        if _UNMAPPED_CUE_RE.search(rem):
            orig = cl.strip()
            if orig and orig not in unmapped:
                unmapped.append(orig)
    return unmapped


def parse_goal(goal_text, structured=None):
    """Deterministically parse NL Chinese goal + optional structured overrides, surfacing ALL constraints & conflicts."""
    raw = str(goal_text or "").strip()
    require(0 < len(raw) <= 600, "请输入研究目标（1–600 字）")
    struct, struct_errors = _validate_structured(structured)
    if struct_errors:
        return dict(
            version="goal.v1", raw_goal=raw, intent="unsupported", gate="block",
            method_kind=None, requested_outcome=None, requested_exposure=None,
            requested_version=None, requested_versions=[], requested_project="SPEC-01", asset_hint=None,
            sample_filter="", sample_filters=[], fixed_effects=[], cluster=None,
            requested_cluster=None, sensitivity="none", explicit_negations=[],
            unsupported_requirements=struct_errors, conflicts=[], notes=[],
            unmapped_clauses=[], constraint_trace=[], causal_warning=None, report_requested=True,
            requested_method_id=None, requested_method_version=None,
        )

    norm_text = _normalize_text(raw)
    negations = []
    unsupported = []
    conflicts = []
    notes = []
    trace = []

    # 1) Scope-first negation & sensitivity parsing (per clause, so "不做敏感性分析" NEVER triggers LOO!)
    has_neg_sens = False
    has_pos_loo = False
    has_pos_rob = False
    for cl in re.split(r"[,，。；;！!？?\n]+", norm_text):
        c = cl.strip()
        if not c:
            continue
        rem = c
        if _NO_SENS_RE.search(c):
            has_neg_sens = True
            trace.append(dict(clause=c, category="sensitivity", mapped_to="none", status="negated"))
            rem = _NO_SENS_RE.sub(" ", rem)
        if _ONLY_BASE_RE.search(rem):
            has_neg_sens = True
            trace.append(dict(clause=c, category="sensitivity", mapped_to="none", status="negated"))
            rem = _ONLY_BASE_RE.sub(" ", rem)
        if _LOO_RE.search(rem):
            has_pos_loo = True
            trace.append(dict(clause=c, category="sensitivity", mapped_to="leave_one_out", status="matched"))
        elif _ROBUST_GENERIC_RE.search(rem):
            has_pos_rob = True
            trace.append(dict(clause=c, category="sensitivity", mapped_to="leave_one_out", status="matched_generic"))
    if has_neg_sens:
        negations.append("no_loo")
    if has_neg_sens and (has_pos_loo or has_pos_rob):
        conflicts.append("同时要求启用与关闭敏感性/留一分析，请保留一种设定")

    if _NO_PANEL_REG_RE.search(norm_text):
        negations.append("no_panel_regression")
    if _NO_FIRM_FILTER_RE.search(norm_text):
        negations.append("no_firm_filter")
    if _KEEP_INSIG_RE.search(norm_text):
        negations.append("keep_insignificant")

    if _P_HACK_RE.search(norm_text):
        unsupported.append("p_hacking_or_selective_reporting")
    if _UNDISCLOSED_DROP_RE.search(norm_text):
        unsupported.append("undisclosed_sample_drop")
    if _UNSUP_METHOD_RE.search(norm_text):
        unsupported.append("unsupported_estimator_or_transform")
    if _HQ_COMMON_RE.search(norm_text) and ("共同样本" in norm_text or "同时做回归" in norm_text or "tfp_lp" in norm_text.lower() or "回归" in norm_text):
        unsupported.append("unsupported_hq_common_sample")

    # 2) Version extraction (collect ALL versions — never silently pick first match!)
    versions = sorted(
        {int(m.group(1)) for m in _VERSION_RE.finditer(norm_text)}
        | {int(m.group(1)) for m in _VERSION_CN_RE.finditer(norm_text)}
    )
    if len(versions) > 1:
        vlist = ",".join(f"V{v}" for v in versions)
        unsupported.append(f"multi_version_comparison_unsupported:{vlist}")
        trace.append(dict(clause=vlist, category="version", mapped_to=None, status="unsupported_multi"))
        nl_version = None
    else:
        nl_version = versions[0] if versions else None
        if nl_version is not None:
            trace.append(dict(clause=f"V{nl_version}", category="version", mapped_to=f"V{nl_version}", status="matched"))
    st_version = struct.get("dataset_version")
    if nl_version is not None and st_version is not None and nl_version != st_version:
        conflicts.append(f"文本指定版本 V{nl_version} 与结构化版本 V{st_version} 冲突")
    requested_version = st_version if st_version is not None else nl_version

    proj_match = re.search(r"\b(SPEC-\d+)\b", norm_text, re.IGNORECASE)
    requested_project = (struct.get("project") or (proj_match.group(1).upper() if proj_match else "SPEC-01")).strip()

    hint_match = re.search(r"在\s*([^,，。；;]{1,32}?)\s*(?:V[1-9][0-9]*\s*)?上", norm_text, re.IGNORECASE)
    asset_hint = struct.get("asset_hint") or (hint_match.group(1).strip() if hint_match else None)
    if asset_hint:
        asset_hint = re.sub(r"\s*V[1-9][0-9]*\s*$", "", asset_hint, flags=re.IGNORECASE).strip() or None

    # 3) Sample & Chinese year filter extraction (ALL filters!)
    sample_filters, consumed_spans = _extract_filters(norm_text, struct)
    sample_filter = sample_filters[0] if sample_filters else ""
    for f_expr in sample_filters:
        trace.append(dict(clause=f_expr, category="sample_filter", mapped_to=f_expr, status="extracted"))

    # 4) Cluster & SE extraction (ALL occurrences, never dropping second or "在省级聚类"!)
    nl_clusters_raw = []
    nl_clusters_norm = []
    for cm in _CLUSTER_RE.finditer(norm_text):
        c_raw = (cm.group(1) or cm.group(2) or "").strip()
        if not c_raw:
            continue
        c_norm = _normalize_cluster(c_raw)
        if c_norm not in nl_clusters_norm:
            nl_clusters_raw.append(c_raw)
            nl_clusters_norm.append(c_norm)
            trace.append(dict(clause=c_raw, category="cluster", mapped_to=c_norm, status="extracted"))
    for sm in _SPECIAL_CLUSTER_RE.finditer(norm_text):
        s_raw = sm.group(0).strip()
        s_norm = _normalize_cluster(re.sub(r"聚类$", "", s_raw))
        if s_norm not in nl_clusters_norm:
            nl_clusters_raw.append(s_raw)
            nl_clusters_norm.append(s_norm)
            trace.append(dict(clause=s_raw, category="cluster", mapped_to=s_norm, status="extracted"))
    if _ALT_SE_RE.search(norm_text):
        unsupported.append("unsupported_standard_error")
    if len(nl_clusters_norm) > 1:
        conflicts.append(f"文本存在多个不同聚类设定：{', '.join(nl_clusters_raw)}")
    nl_cluster_raw = nl_clusters_raw[0] if nl_clusters_raw else None
    nl_cluster = nl_clusters_norm[0] if nl_clusters_norm else None

    st_cluster_raw = (struct.get("cluster") or "").strip() or None
    st_cluster = _normalize_cluster(st_cluster_raw)
    if nl_cluster and st_cluster and nl_cluster != st_cluster:
        conflicts.append(f"文本聚类要求「{nl_cluster_raw}」与结构化聚类「{st_cluster_raw}」冲突")
    requested_cluster_raw = st_cluster_raw or nl_cluster_raw
    requested_cluster = st_cluster or nl_cluster

    # 5) Fixed effects (explicit single-way / excluded / extra FE detection + structured check)
    st_fe = struct.get("fixed_effects")
    st_fe_norm = sorted({_norm_token(x) for x in st_fe if x.strip()}) if st_fe is not None else None
    fe_req_issues = []
    for fm in _EXCLUDE_FE_RE.finditer(norm_text):
        fe_req_issues.append(f"exclude:{fm.group(1)}")
        trace.append(dict(clause=fm.group(0), category="fixed_effects", mapped_to=None, status="unsupported_exclude"))
    for fm in _SINGLE_FE_RE.finditer(norm_text):
        fe_req_issues.append(f"single:{fm.group(1)}")
        trace.append(dict(clause=fm.group(0), category="fixed_effects", mapped_to=None, status="unsupported_single"))
    for fm in _EXTRA_FE_RE.finditer(norm_text):
        fe_req_issues.append(f"extra:{fm.group(0)}")
        trace.append(dict(clause=fm.group(0), category="fixed_effects", mapped_to=None, status="unsupported_extra"))

    # 6) Method intent detection (honor explicit negation ALWAYS!)
    wants_legacy = bool(_LEGACY_RE.search(norm_text)) and not _TWFE_RE.search(norm_text) and not _SEN_RE.search(norm_text)
    has_sen_kw = bool(_SEN_RE.search(norm_text))
    has_twfe_kw = bool(_TWFE_RE.search(norm_text))
    if "no_panel_regression" in negations:
        has_twfe_kw = False
        if struct.get("method_kind") == "twfe":
            conflicts.append("文本明确否定固定效应/面板回归，但结构化字段要求 TWFE")
        if st_fe_norm:
            conflicts.append("文本明确否定固定效应，但结构化 fixed_effects 非空")
    if struct.get("method_kind") in ("twfe", "sen"):
        if struct["method_kind"] == "twfe" and has_sen_kw and "no_panel_regression" not in negations:
            conflicts.append("文本要求 Sen 描述斜率，但结构化字段要求 TWFE")
        if struct["method_kind"] == "sen" and has_twfe_kw:
            conflicts.append("文本要求固定效应回归，但结构化字段要求 Sen 斜率")
        if struct["method_kind"] == "twfe" and "no_panel_regression" not in negations:
            has_twfe_kw = True
            has_sen_kw = False
        elif struct["method_kind"] == "sen":
            has_sen_kw = True
            has_twfe_kw = False
    elif struct.get("method_kind") is not None:
        unsupported.append(f"unsupported_method_kind:{struct.get('method_kind')}")

    if has_sen_kw and has_twfe_kw and "no_panel_regression" not in negations:
        conflicts.append("同时要求 Sen 描述性斜率与双向固定效应回归，请只保留一种研究路径")

    # 7) Sensitivity resolution (negation vs structured ALWAYS conflicts!)
    sensitivity = "none"
    explicit_loo = has_pos_loo
    generic_rob = has_pos_rob
    st_sens = struct.get("sensitivity")
    if st_sens is not None and st_sens not in ("leave_one_out", "none"):
        unsupported.append(f"unsupported_sensitivity:{st_sens}")
    if "no_loo" in negations and st_sens == "leave_one_out":
        conflicts.append("文本明确要求不做敏感性/留一分析，但结构化字段要求启用 leave_one_out")
    elif (explicit_loo or generic_rob) and "no_loo" not in negations and st_sens == "none":
        conflicts.append("文本要求做敏感性/留一诊断，但结构化字段禁用了留一")
    elif st_sens in ("leave_one_out", "none"):
        sensitivity = st_sens
    elif "no_loo" in negations:
        sensitivity = "none"
    elif explicit_loo:
        sensitivity = "leave_one_out"
    elif generic_rob:
        sensitivity = "leave_one_out"
        notes.append("目标仅提及「稳健性」，本版本仅提供预先登记的「逐企业留一」单企业影响诊断，不代表覆盖全部稳健性检验；须在计划中一并批准。")

    # 8) Unified explicit outcome / exposure extraction across TWFE AND Sen!
    nl_ys, nl_xs, role_spans = _extract_explicit_roles(norm_text)
    consumed_spans.extend(role_spans)
    if len(nl_ys) > 1 and not all(_same_var(nl_ys[0], y, "y") for y in nl_ys[1:]):
        conflicts.append(f"文本存在多个不同因变量：{', '.join(nl_ys)}")
    if len(nl_xs) > 1 and not all(_same_var(nl_xs[0], x, "x") for x in nl_xs[1:]):
        conflicts.append(f"文本存在多个不同解释变量：{', '.join(nl_xs)}")
    nl_y = nl_ys[0] if nl_ys else None
    nl_x = nl_xs[0] if nl_xs else None

    if has_sen_kw:
        if not (nl_x and nl_y):
            mp = _SEN_XY_PAIR_RE.search(norm_text)
            if mp:
                nl_x = nl_x or mp.group(1)
                nl_y = nl_y or mp.group(2)
    elif has_twfe_kw:
        mc = _CN_X_TO_Y_RE.search(norm_text)
        if mc:
            cand_x, cand_y = mc.group(1).strip(), mc.group(2).strip()
            if not nl_x and not re.search(r"面板|数据|资产|样本|中$|里$", cand_x):
                if _norm_token(cand_x) in _CANON_X_SYNONYMS or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cand_x):
                    nl_x = cand_x
            elif not nl_x and re.search(r"(?:面板|数据|资产)(?:中|里|的)", cand_x):
                tail_x = re.split(r"(?:面板|数据|资产)(?:中|里|的)", cand_x)[-1].strip()
                if _norm_token(tail_x) in _CANON_X_SYNONYMS or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tail_x):
                    nl_x = tail_x
            if not nl_y and not re.search(r"面板|数据|资产|样本", cand_y):
                if _norm_token(cand_y) in _CANON_Y_SYNONYMS or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cand_y):
                    nl_y = cand_y
        if not nl_y and ("tfp_lp" in norm_text.lower() or "全要素生产率" in norm_text or "生产率" in norm_text):
            nl_y = "TFP_LP"
        if not nl_x and (panel.X in norm_text or "数字化转型" in norm_text or "数字化" in norm_text):
            nl_x = panel.X

    st_y = (struct.get("outcome") or "").strip() or None
    st_x = (struct.get("exposure") or "").strip() or None
    if nl_y and st_y and not _same_var(nl_y, st_y, "y"):
        conflicts.append(f"文本因变量「{nl_y}」与结构化 outcome「{st_y}」冲突")
    if nl_x and st_x and not _same_var(nl_x, st_x, "x"):
        conflicts.append(f"文本解释变量「{nl_x}」与结构化 exposure「{st_x}」冲突")
    req_y = st_y or nl_y
    req_x = st_x or nl_x
    if req_y:
        trace.append(dict(clause=req_y, category="outcome", mapped_to=req_y, status="extracted"))
    if req_x:
        trace.append(dict(clause=req_x, category="exposure", mapped_to=req_x, status="extracted"))

    # 9) Clause-level unmapped-constraint safety net (stops silent dropping of novel explicit clauses!)
    unmapped_clauses = _find_unmapped_clauses(
        norm_text, consumed_spans,
        sample_filters=sample_filters,
        has_neg_sens=has_neg_sens,
        has_pos_sens=(has_pos_loo or has_pos_rob),
        has_neg_panel=("no_panel_regression" in negations),
        has_no_firm_flt=("no_firm_filter" in negations),
        has_keep_insig=("keep_insignificant" in negations),
    )

    # 10) Final gate decision against actual executable templates
    intent = "ambiguous"
    if unsupported:
        intent = "forbidden" if any(u in ("p_hacking_or_selective_reporting", "undisclosed_sample_drop") for u in unsupported) else "unsupported"
        gate = "block"
    elif wants_legacy:
        intent = "legacy_v2"
        gate = "legacy"
    elif conflicts:
        intent = "ambiguous"
        gate = "clarify"
    else:
        causal_warning = None
        if _CAUSAL_CLAIM_RE.search(norm_text):
            causal_warning = "当前已登记模型（TWFE / Sen）仅支持条件关联或描述性关系，不能证明因果效应或严格外生性。请修订目标为条件关联表述后再生成计划。"
        if causal_warning:
            intent = "causal_claim"
            gate = "clarify"
        elif has_sen_kw:
            intent = "sen"
            if st_fe_norm or fe_req_issues:
                unsupported.append("sen_does_not_support_fixed_effects")
                gate = "block"
            elif requested_cluster:
                unsupported.append(f"sen_does_not_support_clustering:{requested_cluster_raw}")
                gate = "block"
            elif len(sample_filters) > 1:
                unsupported.append(f"sen_multiple_filters_unsupported:{';'.join(sample_filters)}")
                gate = "block"
            elif unmapped_clauses:
                gate = "clarify"
            elif not (req_x and req_y):
                gate = "clarify"
            else:
                gate = "preview"
        elif has_twfe_kw:
            intent = "twfe"
            if requested_cluster and requested_cluster != "entity":
                unsupported.append(f"unsupported_cluster:{requested_cluster_raw}")
                gate = "block"
            elif fe_req_issues:
                unsupported.append(f"unsupported_fixed_effects:{','.join(fe_req_issues)}")
                gate = "block"
            elif st_fe_norm is not None and st_fe_norm != ["entity", "year"]:
                unsupported.append(f"unsupported_fixed_effects:{','.join(st_fe_norm)}")
                gate = "block"
            elif sample_filters:
                unsupported.append(f"twfe_row_filter_unsupported:{'; '.join(sample_filters)}")
                gate = "block"
            elif unmapped_clauses:
                gate = "clarify"
            else:
                gate = "preview"
        else:
            intent = "ambiguous"
            gate = "clarify"

    causal_warning = None
    if _CAUSAL_CLAIM_RE.search(norm_text) and intent == "causal_claim":
        causal_warning = "当前已登记模型（TWFE / Sen）仅支持条件关联或描述性关系，不能证明因果效应或严格外生性。请修订目标为条件关联表述后再生成计划。"

    req_method_id = (struct.get("method_id") or "").strip() or None
    req_method_ver = struct.get("method_version")

    return dict(
        version="goal.v1",
        raw_goal=raw,
        intent=intent,
        gate=gate,
        method_kind="twfe" if intent == "twfe" else ("sen" if intent == "sen" else None),
        requested_outcome=req_y,
        requested_exposure=req_x,
        requested_version=requested_version,
        requested_versions=versions,
        requested_project=requested_project,
        asset_hint=asset_hint,
        sample_filter=sample_filter,
        sample_filters=sample_filters,
        fixed_effects=["entity", "year"] if intent == "twfe" else [],
        cluster="entity" if intent == "twfe" else None,
        requested_cluster=requested_cluster_raw,
        sensitivity=sensitivity if intent == "twfe" else "none",
        explicit_negations=negations,
        unsupported_requirements=unsupported,
        conflicts=conflicts,
        unmapped_clauses=unmapped_clauses,
        constraint_trace=trace,
        notes=notes,
        causal_warning=causal_warning,
        report_requested=bool(_REPORT_RE.search(norm_text) or True),
        requested_method_id=req_method_id,
        requested_method_version=req_method_ver,
    )


def _match_hint(source, hint):
    if not hint:
        return True
    h = re.sub(r"\s+", "", str(hint)).lower()
    name = re.sub(r"\s+", "", str(source.get("dataset_name") or "")).lower()
    if h in name:
        return True
    compact_h = re.sub(r"面板|数据|资产", "", h).strip()
    if compact_h and (name.startswith(compact_h) or compact_h in name):
        return True
    return False


def _filter_authorized(sources, goal):
    """Filter strictly authorized compute-eligible local panel snapshots; never expose ungranted data."""
    eligible = [s for s in sources if s.get("eligible")]
    download_only = [s for s in sources if not s.get("eligible")]
    if goal["requested_version"] is not None:
        eligible = [s for s in eligible if s.get("version") == goal["requested_version"]]
    if goal["asset_hint"]:
        hinted = [s for s in eligible if _match_hint(s, goal["asset_hint"])]
        eligible = hinted if hinted else []
    return eligible, download_only


def _build_twfe_dag(include_loo, aux_mode):
    menu = list(rc.aux_menu_for("twfe").keys())
    dag = {
        "goal_parse": dict(deps=[], role="rule", tools=["r3_goals.parse_goal"], label="目标解析"),
        "data_check": dict(deps=["goal_parse"], role="agent_check", tools=["list_authorized_sources", "resolve_mapping"], label="数据与权限核对"),
        "method_check": dict(deps=["goal_parse"], role="agent_check", tools=["skill_lock", "engine_probe"], label="方法与环境核对"),
        "plan_approval": dict(deps=["data_check", "method_check"], role="human", tools=["approve"], label="负责人批准"),
        "permission_recheck": dict(deps=["plan_approval"], role="rule", tools=["grant_recheck", "release_held_r2"], label="许可复验与放行"),
        "estimate_stata": dict(deps=["permission_recheck"], role="engine", tools=["Stata18"], label="Stata 18 主估计"),
        "estimate_python": dict(deps=["permission_recheck"], role="engine", tools=["Python"], label="Python 独立复算"),
        "verify_join": dict(deps=["estimate_stata", "estimate_python"], role="rule", tools=["asset_twfe_checks.v1"], label="50项核验汇合"),
        "aux_route": dict(deps=["verify_join"], role="agent_aux", tools=menu, aux_mode=aux_mode, label="辅助核对选择与执行"),
    }
    report_deps = ["verify_join", "aux_route"]
    if include_loo:
        dag["sensitivity_loo"] = dict(deps=["verify_join"], role="engine", tools=["loo.twfe.v1"], label="逐企业留一诊断")
        report_deps.append("sensitivity_loo")
    dag["report_build"] = dict(deps=report_deps, role="rule", tools=["r3_reports.build"], label="生成研究报告")
    dag["archive"] = dict(deps=["report_build"], role="archive", tools=["r3_archive"], label="本地归档")
    return dag


def _build_sen_dag(aux_mode):
    menu = list(rc.aux_menu_for("sen").keys())
    return {
        "goal_parse": dict(deps=[], role="rule", tools=["r3_goals.parse_goal"], label="目标解析"),
        "data_check": dict(deps=["goal_parse"], role="agent_check", tools=["list_authorized_sources", "sen_filter_check"], label="数据与筛选核对"),
        "method_check": dict(deps=["goal_parse"], role="agent_check", tools=["sen_template", "engine_probe"], label="方法与上限核对"),
        "plan_approval": dict(deps=["data_check", "method_check"], role="human", tools=["approve"], label="负责人批准"),
        "permission_recheck": dict(deps=["plan_approval"], role="rule", tools=["grant_recheck", "release_held_r2"], label="许可复验与放行"),
        "estimate_python": dict(deps=["permission_recheck"], role="engine", tools=["Python"], label="Sen 斜率计算"),
        "verify_join": dict(deps=["estimate_python"], role="rule", tools=["sen_checks.v1"], label="受控口径核验"),
        "aux_route": dict(deps=["verify_join"], role="agent_aux", tools=menu, aux_mode=aux_mode, label="辅助核对选择与执行"),
        "report_build": dict(deps=["verify_join", "aux_route"], role="rule", tools=["r3_reports.build"], label="生成研究报告"),
        "archive": dict(deps=["report_build"], role="archive", tools=["r3_archive"], label="本地归档"),
    }


def _block_response(goal, reason, *, detail=None, suggestions=None):
    return dict(
        schema="research_plan.v1",
        status="block",
        goal=goal,
        reason=reason,
        detail=detail or {},
        suggestions=suggestions or ["请修订研究目标或调整授权范围后重新生成计划。"],
        plan=None,
        expected=None,
    )


def _clarify_response(goal, question, *, options=None, missing=None):
    return dict(
        schema="research_plan.v1",
        status="clarify",
        goal=goal,
        question=question,
        options=options or [],
        missing=missing or [],
        plan=None,
        expected=None,
    )


def _explain_unsupported(reqs):
    parts = []
    for r in reqs:
        if r == "p_hacking_or_selective_reporting":
            parts.append("禁止按显著性反复试错、p<0.05 筛选或选择性汇报。")
        elif r == "undisclosed_sample_drop":
            parts.append("禁止在报告中隐瞒或未披露地删除低生产率等子样本。")
        elif r == "unsupported_estimator_or_transform":
            parts.append("当前仅支持固定双向固定效应（TWFE）与受控 Sen 斜率，不支持 DID、IV、断点回归、加权、缩尾、插补或增删控制变量。")
        elif r == "unsupported_hq_common_sample":
            parts.append("本阶段未授权 hq 共同样本或替代因变量回归，不能静默只跑 TFP_LP。")
        elif r.startswith("unsupported_cluster:"):
            cval = r.split(":", 1)[1]
            parts.append(f"当前固定 TWFE 仅支持按企业键聚类（CR1，df=G−1），不支持按「{cval}」聚类，不会静默改回企业聚类。")
        elif r.startswith("unsupported_fixed_effects:"):
            parts.append(f"当前固定 TWFE 仅支持企业×年份双向固定效应，不支持请求设定（{r.split(':',1)[1]}）。")
        elif r.startswith("multi_version_comparison_unsupported:"):
            parts.append(f"当前单模板计划不支持同时比较多个数据版本（{r.split(':',1)[1]}）；请拆分为单个版本分别生成计划。")
        elif r == "unsupported_standard_error":
            parts.append("当前固定 TWFE 仅支持按企业键聚类标准误（CR1，df=G−1），不支持其他标准误设定。")
        elif r.startswith("invalid_structured_type:"):
            _, fkey, exp_t = r.split(":", 2)
            parts.append(f"结构化字段 {fkey} 类型不符（要求 {exp_t}），已拒绝静默忽略。")
        elif r.startswith("twfe_row_filter_unsupported:"):
            fval = r.split(":", 1)[1]
            parts.append(f"当前固定 TWFE（asset_twfe.v1）不支持附加行级筛选（{fval}）；如需子样本估计请在数据资产授权切片中预先限定范围，不会静默执行全样本。")
        elif r.startswith("sen_multiple_filters_unsupported:"):
            parts.append(f"受控 Sen 模板最多支持 1 个单列筛选条件，不支持多条件组合（{r.split(':',1)[1]}）。")
        elif r.startswith("sen_does_not_support_"):
            parts.append("受控 Sen 斜率为单变量描述性指标，不支持固定效应或聚类标准误。")
        elif r.startswith("unknown_structured_fields:"):
            parts.append(f"存在未识别的结构化字段：{r.split(':',1)[1]}（拒绝静默忽略）。")
        else:
            parts.append(r)
    return " ".join(parts)


def _select_twfe_method(s, goal):
    """Select registered TWFE method strictly honoring requested_method_id / version without blind first-row guess."""
    cands = [
        h for h in s.heads(r_assets.METHOD)
        if h["body"].get("status") == "registered" and h["body"].get("enabled", True)
    ]
    if goal.get("requested_method_id"):
        cands = [h for h in cands if h["id"] == goal["requested_method_id"] or h["stream"] == goal["requested_method_id"]]
    if goal.get("requested_method_version") is not None:
        cands = [h for h in cands if h["version"] == goal["requested_method_version"]]
    if not cands:
        return None, "未找到符合条件的已登记 TWFE 方法修订。"
    if len(cands) > 1:
        return None, f"存在 {len(cands)} 个同等已登记的 TWFE 方法修订，请通过 structured.method_id 指定。"
    return cands[0], None


def build_plan_preview(ledger, s, body, *, r5_admission_id=None, allow_test_only_policy=False, engine_seconds_override=None):
    """Build read-only R3 plan preview by strictly reusing R2 auth, mapping, Sen estimate, and request_plan."""
    require(s.actor.kind == "owner", "仅研究空间所有者可生成研究计划", 403)
    body = body if isinstance(body, dict) else {}
    goal_text = body.get("goal") or ""
    structured = body.get("structured")
    goal = parse_goal(goal_text, structured)

    # Server-side revision lineage verification (never trust client revision number!)
    parent_plan_id = body.get("previous_plan_id")
    revision = 1
    if parent_plan_id:
        prec = s.latest(rc.PLAN_KIND, str(parent_plan_id))
        require(prec is not None, "未找到或无权访问指定的父计划", 404)
        revision = int(prec["body"].get("revision") or 1) + 1

    if goal["gate"] == "block":
        return _block_response(goal, _explain_unsupported(goal["unsupported_requirements"]),
                               detail={"unsupported": goal["unsupported_requirements"]})
    if goal["gate"] == "legacy":
        return dict(
            schema="research_plan.v1",
            status="legacy",
            goal=goal,
            reason="该目标属于 V2 偏好权重或列中位数模板，请切换至「研究路径」标签页执行，不进入 R3 资产计量。",
            plan=None,
            expected=None,
        )
    if goal["gate"] == "clarify":
        if goal["causal_warning"]:
            return _clarify_response(goal, goal["causal_warning"], missing=["revision_to_associational"])
        if goal["conflicts"]:
            return _clarify_response(goal, "；".join(goal["conflicts"]), missing=["resolve_conflicts"])
        if goal.get("unmapped_clauses"):
            cl_txt = "、".join(f"「{c}」" for c in goal["unmapped_clauses"])
            return _clarify_response(
                goal,
                f"以下明确条件未能映射到当前固定模板：{cl_txt}；不会静默忽略，请修订或移除后再生成计划。",
                missing=["unmapped_constraints"],
            )
        missing = []
        if not goal["method_kind"]:
            missing.append("method_kind")
        if goal["method_kind"] == "sen" and not (goal["requested_outcome"] and goal["requested_exposure"]):
            missing.append("outcome_and_exposure")
        if "no_panel_regression" in goal["explicit_negations"]:
            missing.append("non_fe_method_choice")
        if not missing:
            missing.append("variables_and_method")
        return _clarify_response(
            goal,
            "目标信息不足或已排除固定效应，无法唯一确定可执行路径（不会自动猜测或降级），请补充说明。",
            missing=missing,
        )

    # Retrieve strictly authorized compute sources from R2
    all_sources = r_assets.list_authorized_sources(ledger, s, r5_admission_id=r5_admission_id)
    eligible, ineligible = _filter_authorized(all_sources, goal)

    req_grant_id = body.get("grant_id")
    if req_grant_id:
        picked = [x for x in eligible if x["grant_id"] == req_grant_id]
        if not picked:
            return _block_response(goal, "所选授权不可用、无 compute 权限或与目标版本不符。",
                                   detail={"grant_id": req_grant_id})
        eligible = picked

    if not eligible:
        if goal["requested_version"] is not None:
            return _block_response(
                goal,
                f"未找到版本 V{goal['requested_version']} 的已授权 compute 计算快照（不会静默回退到其他版本）。",
                detail={"requested_version": goal["requested_version"]},
                suggestions=[f"请确认资产版本 V{goal['requested_version']} 已导入并授予本机 compute 权限"],
            )
        if ineligible:
            return _block_response(
                goal,
                "未找到符合条件的 compute 计算授权（仅存在只读/download 或不可用授权）。请先在「会话与委托」授予 compute 权限，不会泄露未授权数据。",
                detail={"ineligible_count": len(ineligible)},
                suggestions=["前往「会话与委托」创建或更新本机 compute 授权", "确认目标指定的资产版本与名称"],
            )
        return _block_response(
            goal,
            "当前研究空间暂无符合条件的已授权数据资产。",
            suggestions=["前往「数据资产」导入虚构 A0 D1 CSV 面板", "前往「会话与委托」授予本机 compute 权限"],
        )

    method_kind = goal["method_kind"]
    aux_mode = str(body.get("aux_mode") or "builtin").strip()
    require(aux_mode in ("builtin", "managed", "external_mcp", "qwen_local"),
            "不支持的辅助 Agent 运行入口")
    allow_rule_fallback = bool(body.get("allow_rule_fallback", True))

    req_map_override = body.get("field_mapping")
    if isinstance(structured, dict) and isinstance(structured.get("field_mapping"), dict):
        req_map_override = structured["field_mapping"]

    candidates = []
    block_reasons = []
    for src in eligible:
        asset_ref = dict(session_id=src["session_id"], grant_id=src["grant_id"], snapshot_id=src["snapshot_id"])
        if method_kind == "twfe":
            if len(src.get("key_fields") or []) != 2:
                continue
            mat = r_assets.materialize_asset_grant(
                ledger, s, s.actor, asset_ref,
                r5_admission_id=r5_admission_id,
                allow_test_only_policy=allow_test_only_policy,
            )
            try:
                fmap, mdetail = asset_twfe.resolve_mapping(
                    mat["column_meta"], list(mat["key_fields"]), list(mat["key_types"]), req_map_override,
                )
            except (Problem, ValueError) as err:
                err_txt = str(err)
                if req_map_override is None:
                    for col_m in mat["column_meta"]:
                        if col_m["name"] in set(mat["key_fields"]):
                            continue
                        ids = {str(x).lower() for x in asset_twfe._column_identities(col_m)}
                        if ids & {"tfp_lp", "ln数字化转型"}:
                            conflict = asset_twfe._identity_conflict_reason(
                                col_m, "outcome" if "tfp_lp" in ids else panel.X, is_key_role=False,
                            )
                            if conflict:
                                block_reasons.append(f"{src['dataset_name']} V{src['version']}：{conflict}")
                if any(k in err_txt for k in ("hq", "soe", "冲突", "禁止")):
                    block_reasons.append(f"{src['dataset_name']} V{src['version']}：{err_txt}")
                elif req_map_override is not None:
                    block_reasons.append(f"{src['dataset_name']} V{src['version']}：{err_txt}")
                continue
            # Strictly verify explicit requested outcome & exposure match ACTUAL mapped columns!
            actual_y = fmap["outcome"]
            actual_x = fmap[panel.X]
            if goal["requested_outcome"] and not _matches_role(goal["requested_outcome"], actual_y, "outcome", mat["column_meta"]):
                block_reasons.append(
                    f"{src['dataset_name']} V{src['version']}：请求因变量「{goal['requested_outcome']}」与实际可执行的固定 TWFE 因变量「{actual_y}」不一致，拒绝静默改写。"
                )
                continue
            if goal["requested_exposure"] and not _matches_role(goal["requested_exposure"], actual_x, panel.X, mat["column_meta"]):
                block_reasons.append(
                    f"{src['dataset_name']} V{src['version']}：请求解释变量「{goal['requested_exposure']}」与实际可执行的固定 TWFE 解释变量「{actual_x}」不一致，拒绝静默改写。"
                )
                continue
            candidates.append(dict(src=src, asset_ref=asset_ref, mat=mat, field_mapping=fmap, mapping_detail=mdetail))
        else:
            allowed_cols = set(src.get("allowed_columns") or [])
            req_x, req_y = goal["requested_exposure"], goal["requested_outcome"]
            if req_x in allowed_cols and req_y in allowed_cols and req_x != req_y:
                flt_spec, flt_err = research_checks.parse_sample_filter(goal["sample_filter"])
                if flt_err:
                    block_reasons.append(flt_err)
                    continue
                if flt_spec and flt_spec["column"] not in allowed_cols:
                    block_reasons.append(f"筛选字段 {flt_spec['column']} 不在当前获准列中")
                    continue
                mat = r_assets.materialize_asset_grant(
                ledger, s, s.actor, asset_ref,
                r5_admission_id=r5_admission_id,
                allow_test_only_policy=allow_test_only_policy,
            )
                candidates.append(dict(src=src, asset_ref=asset_ref, mat=mat, outcome=req_y, exposure=req_x))

    if not candidates:
        if block_reasons:
            return _block_response(goal, "；".join(block_reasons[:3]), detail={"reasons": block_reasons})
        return _clarify_response(
            goal,
            "已授权资产中未找到同时满足目标变量与方法的候选（可能缺少必需列或存在别名冲突）。",
            missing=["compatible_authorized_asset"],
        )

    if len(candidates) > 1:
        options = [
            dict(
                grant_id=c["src"]["grant_id"],
                session_id=c["src"]["session_id"],
                snapshot_id=c["src"]["snapshot_id"],
                dataset_name=c["src"]["dataset_name"],
                version=c["src"]["version"],
                allowed_columns=c["src"]["allowed_columns"],
                key_fields=c["src"]["key_fields"],
                key_filters=c["src"].get("key_filters") or [],
                view_hash=c["mat"]["view_hash"],
                rows=c["mat"]["count"],
            )
            for c in candidates
        ]
        return _clarify_response(
            goal,
            f"发现 {len(options)} 个同等合格的已授权数据版本，请明确选择一个（不会自动代选）。",
            options=options,
            missing=["grant_id"],
        )

    chosen = candidates[0]
    src = chosen["src"]
    mat = chosen["mat"]
    asset_ref = chosen["asset_ref"]

    # Check local model lock if qwen_local requested
    local_model_lock = None
    if aux_mode == "qwen_local":
        try:
            local_model_lock = harness_local.lock()
        except Exception as err:
            if not allow_rule_fallback:
                return _block_response(goal, f"本机 Qwen 模型锁校验失败：{err}")
            notes_model = f"本机 Qwen 不可用（{str(err)[:80]}），批准后将由规则接管并明确标注 rule_fallback。"
            goal = dict(goal, notes=[*goal["notes"], notes_model])

    if method_kind == "twfe":
        method_rec, merr = _select_twfe_method(s, goal)
        skill_rec = next((h for h in s.heads(r_assets.SKILL) if h["body"].get("source") == r_assets.UPSTREAM and h["body"].get("pinned") and h["body"].get("enabled", True)), None)
        if merr or not skill_rec:
            if merr and "同等" in merr:
                return _clarify_response(goal, merr, missing=["method_id"])
            return _block_response(goal, merr or "缺少固定提交版 Stata for Economists（89559254）。",
                                   suggestions=["前往「扩展中心」导入 Stata for Economists"])
        eff_engine_secs = int(engine_seconds_override) if engine_seconds_override else rc.DEFAULT_ENGINE_SECONDS
        r2_request = dict(
            asset=asset_ref,
            method=method_rec["id"],
            skill=skill_rec["id"],
            mode=asset_twfe.MODE,
            goal=goal["raw_goal"][:180],
            project=goal["requested_project"],
            seconds=eff_engine_secs,
            attempts=1,
            lean=False,
            tools=["Stata", "Python"],
            destination="local",
            field_mapping=chosen["field_mapping"],
        )
        try:
            r2_plan = research_flow.request_plan(
                ledger, s, r2_request,
                r5_admission_id=r5_admission_id,
                allow_test_only_policy=allow_test_only_policy,
            )
        except Problem as err:
            return _block_response(goal, str(err), detail={"error_code": err.code})
        r2_expected = digest(r2_plan)
        est = r2_plan["asset_twfe"]["sample_estimate"]
        include_loo = (goal["sensitivity"] == "leave_one_out")
        loo_precheck = None
        if include_loo:
            # Exact post-singleton-pruning per-subset cluster precheck (NEVER G-1!)
            canon_bytes, _, _ = asset_twfe.build_engine_projection(
                mat["payload_bytes"], chosen["field_mapping"],
                list(mat["key_fields"]), list(mat["key_types"]),
                frozen_entity_map=r2_plan["asset_twfe"]["entity_map"],
            )
            import csv as _csv, io as _io, math as _math
            est_keys = []
            for rec in _csv.DictReader(_io.StringIO(canon_bytes.decode("utf-8"))):
                vals_ok = True
                for c in (asset_twfe.Y_COL, *asset_twfe.X_COLS):
                    rv = str(rec.get(c) or "").strip()
                    try:
                        if not rv or not _math.isfinite(float(rv)):
                            vals_ok = False
                            break
                    except ValueError:
                        vals_ok = False
                        break
                if vals_ok:
                    est_keys.append((int(rec[asset_twfe.ENTITY_COL]), int(rec[asset_twfe.YEAR_COL])))
            loo_precheck = r3_diag.precheck_loo_clusters(
                est_keys, max_entities=rc.DEFAULT_LOO_MAX_ENTITIES,
                min_disclosure_clusters=rc.MIN_DISCLOSURE_CLUSTERS,
            )
            if not loo_precheck["feasible"]:
                return _block_response(
                    goal,
                    f"逐企业留一诊断计划企业数 {loo_precheck['planned_entities']} 超过预设预算上限 {rc.DEFAULT_LOO_MAX_ENTITIES}（禁止偷偷抽样）。",
                    detail={"final_g": loo_precheck["planned_entities"], "max_entities": rc.DEFAULT_LOO_MAX_ENTITIES},
                )
            if not loo_precheck["disclosure_allowed"]:
                goal = dict(goal, notes=[*goal["notes"], loo_precheck["note"]])
        diagnostics_plan = dict(
            leave_one_out=dict(
                enabled=include_loo,
                algorithm="loo.twfe.v1",
                planned_entities=(loo_precheck["planned_entities"] if loo_precheck else 0),
                max_entities=rc.DEFAULT_LOO_MAX_ENTITIES,
                budget_seconds=rc.DEFAULT_LOO_SECONDS,
                disclosure_min_clusters=rc.MIN_DISCLOSURE_CLUSTERS,
                disclosure_allowed=(loo_precheck["disclosure_allowed"] if loo_precheck else None),
                restricted_count=(loo_precheck["restricted_count"] if loo_precheck else 0),
                min_subset_g=(loo_precheck["min_subset_g"] if loo_precheck else None),
                note="逐企业留一仅衡量单一企业对核心估计的影响，不代表因果性、外生性或全面稳健性；主估计保持 Stata 不变。",
            )
        )
        dag = _build_twfe_dag(include_loo, aux_mode)
        summary_card = dict(
            dataset_name=src["dataset_name"],
            snapshot_version=mat["manifest"].version,
            snapshot_id=mat["snapshot_id"],
            view_hash=mat["view_hash"],
            key_fields=list(mat["key_fields"]),
            key_filters=src.get("key_filters") or [],
            sample_filter=None,
            outcome_source=r2_plan["asset_twfe"]["outcome_source"],
            exposure_source=r2_plan["asset_twfe"]["exposure_source"],
            custom_aliases=r2_plan["asset_twfe"]["custom_aliases"],
            missing_units=r2_plan["asset_twfe"]["missing_units"],
            mapping_detail=r2_plan["asset_twfe"]["mapping_detail"],
            method_name=method_rec["body"]["name"],
            method_version=method_rec["version"],
            skill_name=skill_rec["body"]["name"],
            skill_commit=skill_rec["body"]["commit"],
            fixed_effects_label="企业 × 年份双向固定效应",
            cluster_label="企业键聚类 CR1（df = G − 1）",
            sample_estimate=est,
            loo_precheck=loo_precheck,
            tolerance=r2_plan["asset_twfe"]["tolerance"],
            primary_engine="Stata",
            replication_engine="Python",
            sensitivity_enabled=include_loo,
            sensitivity_entities=(loo_precheck["planned_entities"] if loo_precheck else 0),
            budget_label=f"引擎限 {rc.DEFAULT_ENGINE_SECONDS}s · 尝试 1 次 · 留一上限 {rc.DEFAULT_LOO_MAX_ENTITIES} 家 · 远端费用 0",
            expires_at=src["expires_at"],
            identification_boundary="条件关联（企业×年份双向固定效应，企业聚类 CR1，df=G−1），不证明因果识别。",
        )
    else:
        skill_rec = next((h for h in s.heads(r_assets.SKILL) if h["body"].get("enabled", True)), None)
        col_meta = list(mat["column_meta"])
        cols = list(mat["allowed_columns"])
        key_fields = list(mat["key_fields"])
        key_types = list(mat["key_types"])
        outcome, exposure = chosen["outcome"], chosen["exposure"]
        sample_filter = goal["sample_filter"]
        est_info = research_checks.estimate_sen_resources(
            mat["payload_bytes"], outcome=outcome, exposure=exposure, controls=[],
            sample_filter=sample_filter, key_fields=key_fields, key_types=key_types,
        )
        if not est_info.get("ok"):
            return _block_response(goal, est_info.get("reason") or "受控 Sen 规模校验未通过")
        # Compute real exact Sen sample preview (never leave "— 行"!)
        total_rows, dropped_flt, dropped_miss, xs_prev, _ys_prev = r3_aux_tools._load_filtered_sen_xy(
            mat["payload_bytes"], outcome, exposure, sample_filter,
        )
        n_prev = len(xs_prev)
        tied_x = sum(1 for i in range(n_prev) for j in range(i + 1, n_prev) if xs_prev[i] == xs_prev[j])
        sen_est = dict(
            raw_rows=total_rows,
            dropped_by_filter=dropped_flt,
            dropped_missing=dropped_miss,
            valid_obs=n_prev,
            possible_pairs=n_prev * (n_prev - 1) // 2,
            tied_x_pairs_excluded=tied_x,
            pairs=n_prev * (n_prev - 1) // 2 - tied_x,
        )
        est_id, est_ver = research_checks.canonical_estimator("Sen slope")
        calc_dig = research_checks.calc_spec_digest(
            source_kind="asset", snapshot_id=mat["snapshot_id"], view_hash=mat["view_hash"],
            outcome=outcome, exposure=exposure, controls=[], key_fields=key_fields, key_types=key_types,
            sample_filter=sample_filter, estimator="Sen slope",
        )
        canonical_spec = dict(
            spec_version="r2.spec.v1", source_kind="asset", snapshot_id=mat["snapshot_id"],
            snapshot_version=mat["manifest"].version, view_hash=mat["view_hash"],
            project=goal["requested_project"],
            skill_id=skill_rec["id"] if skill_rec else None,
            skill_version=skill_rec["version"] if skill_rec else None,
            outcome=outcome, exposure=exposure, controls=[], controls_role="none",
            key_fields=key_fields, key_types=key_types, key_codec=research_checks.KEY_CODEC_VERSION,
            allowed_columns=cols, sample_filter=sample_filter,
            missing_policy="complete_case_listwise_row_dedup",
            estimator_id=est_id, estimator_version=est_ver, estimator_label="Sen slope",
            engine="Python", template_id=research_checks.CONTROLLED_TEMPLATE_ID,
            calc_digest=calc_dig,
        )
        program = research_checks.controlled_a0_program(
            outcome=outcome, exposure=exposure, controls=[], sample_filter=sample_filter,
            estimator="Sen slope", key_fields=key_fields, key_types=key_types, spec_digest=calc_dig,
        )
        design = dict(
            sample=research_checks.canonical_sample_label(sample_filter),
            estimator="Sen slope", estimator_id=est_id, estimator_version=est_ver,
            template_id=research_checks.CONTROLLED_TEMPLATE_ID,
            key_fields=key_fields, key_types=key_types,
            outcome=outcome, exposure=exposure, controls=[], controls_role="none",
            sample_filter=sample_filter,
            assumptions=f"受控 A0 描述性 Sen 斜率 ({est_ver})；不代表固定效应回归或因果推断",
        )
        check_binding = dict(
            mode="controlled_a0", template_id=research_checks.CONTROLLED_TEMPLATE_ID,
            outcome=outcome, exposure=exposure, controls=[], controls_role="none",
            sample_filter=sample_filter, estimator="Sen slope",
            estimator_id=est_id, estimator_version=est_ver,
            key_fields=key_fields, key_types=key_types,
            calc_spec_digest=calc_dig, spec_digest=digest(canonical_spec),
        )
        r2_request = dict(
            asset=asset_ref, method=None, skill=skill_rec["id"] if skill_rec else None,
            mode="explore", goal=goal["raw_goal"][:180], project=goal["requested_project"],
            seconds=rc.DEFAULT_ENGINE_SECONDS, attempts=1, lean=False, tools=["Python"],
            design=design, programs={"Python": program}, check_binding=check_binding,
        )
        try:
            r2_plan = research_flow.request_plan(ledger, s, r2_request)
        except Problem as err:
            return _block_response(goal, str(err), detail={"error_code": err.code})
        r2_expected = digest(r2_plan)
        diagnostics_plan = dict(leave_one_out=dict(enabled=False, planned_entities=0))
        dag = _build_sen_dag(aux_mode)
        summary_card = dict(
            dataset_name=src["dataset_name"],
            snapshot_version=mat["manifest"].version,
            snapshot_id=mat["snapshot_id"],
            view_hash=mat["view_hash"],
            key_fields=key_fields,
            key_filters=src.get("key_filters") or [],
            sample_filter=sample_filter,
            outcome_source=outcome,
            exposure_source=exposure,
            custom_aliases=[],
            missing_units=[c["name"] for c in col_meta if c["name"] in (outcome, exposure) and not str(c.get("unit") or "").strip()],
            mapping_detail=[c for c in col_meta if c["name"] in (outcome, exposure, *key_fields)],
            method_name="受控 Sen 斜率",
            method_version="1.0",
            skill_name=skill_rec["body"]["name"] if skill_rec else "通用探索",
            skill_commit=skill_rec["body"].get("commit") if skill_rec else None,
            fixed_effects_label="无固定效应",
            cluster_label="不构建聚类或参数置信区间",
            sample_estimate=sen_est,
            loo_precheck=None,
            tolerance=None,
            primary_engine="Python",
            replication_engine=None,
            sensitivity_enabled=False,
            sensitivity_entities=0,
            budget_label=f"引擎限 {rc.DEFAULT_ENGINE_SECONDS}s · 尝试 1 次 · 远端费用 0",
            expires_at=src["expires_at"],
            identification_boundary="仅单变量描述性 Sen 斜率（中位数配对斜率），不构成固定效应回归或因果推断。",
        )

    plan_id_seed = dict(
        schema="research_plan.v1",
        revision=revision,
        parent_plan_id=parent_plan_id,
        previous_plan_id=parent_plan_id,
        goal=goal,
        method_kind=method_kind,
        aux_mode=aux_mode,
        aux_menu=rc.aux_menu_for(method_kind),
        allow_rule_fallback=allow_rule_fallback,
        local_model_lock=local_model_lock,
        r2_request=r2_request,
        r2_expected=r2_expected,
        diagnostics_plan=diagnostics_plan,
        dag=dag,
        limits=dict(
            parallel=rc.DEFAULT_PARALLEL,
            engine_seconds=rc.DEFAULT_ENGINE_SECONDS,
            loo_seconds=rc.DEFAULT_LOO_SECONDS if diagnostics_plan["leave_one_out"]["enabled"] else 0,
            model_calls=rc.DEFAULT_MODEL_CALLS if aux_mode == "qwen_local" else 0,
            retries=rc.DEFAULT_RETRIES,
            remote_cost_usd=0.0,
            expires_at=src["expires_at"],
        ),
        disclosure=dict(
            min_clusters=rc.MIN_DISCLOSURE_CLUSTERS,
            owner_scope="full_local_evidence_with_loo_redaction",
            delegate_scope="sanitized_summary_only",
        ),
        r3_code_digest=rc.code_digest(),
        r2_code_digest=r2_plan["code"],
        summary_card=summary_card,
        selection_reason=f"在已授权 compute 资产中唯一匹配「{src['dataset_name']} V{mat['manifest'].version}」与「{summary_card['method_name']}」。",
    )
    expected = digest(plan_id_seed)
    return dict(
        schema="research_plan.v1",
        status="preview",
        goal=goal,
        plan=plan_id_seed,
        expected=expected,
    )
