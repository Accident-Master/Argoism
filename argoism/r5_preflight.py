"""R5-02 / R5-04: Pure-Python lossless CSV & key preflight inspector (ZERO estimation, ZERO raw row leaks)."""
from collections import Counter
import csv
import io
import math
import re

from argoism.core import sha
from argoism import r5_contracts as r5c

_INT_CANON_RE = re.compile(r"-?(?:0|[1-9][0-9]*)")
_LEADING_ZERO_INT_RE = re.compile(r"0[0-9]+")
_SCI_OR_FLOAT_KEY_RE = re.compile(r"^-?(?:[0-9]+\.[0-9]+|[0-9]+(?:\.[0-9]+)?[eE][+-]?[0-9]+)$")
_NONFINITE_TOKENS = {"nan", "inf", "-inf", "+inf", "infinity", "-infinity"}
_AMBIG_MISSING_TOKENS = {".", "na", "n/a", "null", "none"}


def ascii_lf_key_sha256(keys, *, numeric_sort: bool = False) -> str:
    """Compute reference ASCII LF key digest: 'code,year\\n' sorted numerically (int) or lexicographically (str)."""
    if numeric_sort:
        ordered = sorted((int(k[0]), int(k[1])) for k in keys)
    else:
        ordered = sorted(((str(k[0]), int(k[1])) for k in keys))
    blob = "".join(f"{k},{t}\n" for k, t in ordered).encode("ascii", errors="strict")
    return sha(blob)


def inspect_csv_bytes(raw_bytes: bytes, *, expected_sha256: str | None = None, max_bytes: int = r5c.DEFAULT_PILOT_MAX_UPLOAD_BYTES):
    """Inspect a single UTF-8 panel CSV strictly for exact 13-col projection, lossless keys, missing union & singletons.

    NEVER coerces leading zeros, NEVER drops bad rows, NEVER exposes raw row contents or raw key lists.
    """
    issues = []
    warnings = []
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
        return dict(ok=False, issues=["文件为空"], warnings=[], bytes=0)
    raw = bytes(raw_bytes)
    nbytes = len(raw)
    if nbytes > max_bytes:
        return dict(ok=False, issues=[f"文件超过单文件上限（{nbytes} > {max_bytes} 字节）"], warnings=[], bytes=nbytes)
    file_sha = sha(raw)
    if expected_sha256 and file_sha.lower() != str(expected_sha256).strip().lower():
        issues.append(f"文件 SHA-256 漂移（实际 {file_sha[:12]}… 与预期 {str(expected_sha256)[:12]}… 不符）")

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return dict(ok=False, file_sha256=file_sha, bytes=nbytes, issues=["文件不是有效的 UTF-8 编码"], warnings=[])

    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        headers = next(reader, None)
    except csv.Error as err:
        return dict(ok=False, file_sha256=file_sha, bytes=nbytes, issues=[f"CSV 语法解析失败：{err}"], warnings=[])

    if not headers:
        return dict(ok=False, file_sha256=file_sha, bytes=nbytes, issues=["CSV 缺少表头"], warnings=[])
    if any(not h or h != h.strip() for h in headers):
        issues.append("CSV 表头存在空列名或首尾空白")
    if len(headers) != len(set(headers)):
        issues.append("CSV 表头存在重复列名")

    # Strict case-sensitive check on all 13 required columns
    missing_req = [c for c in r5c.ALLOWED_13 if c not in headers]
    if missing_req:
        ci_lookup = {h.lower(): h for h in headers}
        hints = [f"{c}(检测到 {ci_lookup[c.lower()]})" if c.lower() in ci_lookup else c for c in missing_req]
        return dict(
            ok=False, file_sha256=file_sha, bytes=nbytes, columns=len(headers),
            headers_count=len(headers), missing_required=missing_req,
            issues=[f"缺少精确大小写匹配的必需列：{'、'.join(hints)}"], warnings=[],
        )

    excluded_cols = [h for h in headers if h not in r5c.ALLOWED_13]
    excluded_sensitive = [c for c in excluded_cols if c.lower() in ("hq", "soe") or "padding" in c.lower()]
    if excluded_sensitive:
        warnings.append(f"已隔离非模型字段 {len(excluded_sensitive)} 列（不会进入计算、汇总或报告）。")

    idx_map = {c: headers.index(c) for c in r5c.ALLOWED_13}
    code_idx = idx_map["code"]
    year_idx = idx_map["year"]
    model_idxs = [(c, idx_map[c]) for c in r5c.MODEL_COLS_11]
    width = len(headers)

    row_count = 0
    seen_raw_keys = set()
    seen_int_codes = set()
    seen_lz_codes = set()
    code_has_lz = False
    code_has_nonint = False
    bad_rows = 0
    empty_keys = 0
    dup_keys = 0
    ws_keys = 0
    float_or_sci_keys = 0
    nonfinite_vals = 0
    ambig_missing_vals = 0
    nonnumeric_vals = 0
    missing_per_col = Counter()
    kept_keys = []
    sample_error_msgs = []

    def _note_err(msg):
        if len(sample_error_msgs) < 5 and msg not in sample_error_msgs:
            sample_error_msgs.append(msg)

    for rno, row in enumerate(reader, start=2):
        row_count += 1
        if len(row) != width:
            bad_rows += 1
            _note_err(f"第 {rno} 行列数与表头不符（{len(row)} != {width}）")
            continue
        c_raw = row[code_idx]
        y_raw = row[year_idx]
        if not c_raw.strip() or not y_raw.strip():
            empty_keys += 1
            _note_err(f"第 {rno} 行主键存在空值")
            continue
        if c_raw != c_raw.strip() or y_raw != y_raw.strip():
            ws_keys += 1
            _note_err(f"第 {rno} 行主键存在首尾空白（禁止隐式截断/合并）")
            continue
        if _SCI_OR_FLOAT_KEY_RE.match(c_raw) or _SCI_OR_FLOAT_KEY_RE.match(y_raw):
            float_or_sci_keys += 1
            _note_err(f"第 {rno} 行主键为浮点或科学计数格式，无法证明无损映射")
            continue
        if not (_INT_CANON_RE.fullmatch(y_raw) and len(y_raw) <= 9):
            float_or_sci_keys += 1
            _note_err(f"第 {rno} 行 year 不是规范整数")
            continue
        yr_int = int(y_raw)

        # Code type fidelity: NEVER collapse '001' into '1'!
        if _LEADING_ZERO_INT_RE.fullmatch(c_raw):
            code_has_lz = True
            seen_lz_codes.add(c_raw.lstrip("0") or "0")
            c_key = c_raw
        elif _INT_CANON_RE.fullmatch(c_raw) and len(c_raw) <= 18:
            seen_int_codes.add(c_raw)
            c_key = c_raw
        else:
            code_has_nonint = True
            c_key = c_raw

        k_pair = (c_key, yr_int)
        if k_pair in seen_raw_keys:
            dup_keys += 1
            _note_err(f"第 {rno} 行存在重复主键")
            continue
        seen_raw_keys.add(k_pair)

        row_missing = False
        for cname, cidx in model_idxs:
            tok = row[cidx]
            st = tok.strip()
            if st == "":
                missing_per_col[cname] += 1
                row_missing = True
                continue
            low = st.lower()
            if low in _NONFINITE_TOKENS:
                nonfinite_vals += 1
                row_missing = True
                _note_err(f"第 {rno} 行字段 {cname} 含非有限值")
                continue
            if low in _AMBIG_MISSING_TOKENS:
                ambig_missing_vals += 1
                row_missing = True
                _note_err(f"第 {rno} 行字段 {cname} 含未登记缺失符号 '{st}'")
                continue
            try:
                fv = float(st)
            except ValueError:
                nonnumeric_vals += 1
                row_missing = True
                _note_err(f"第 {rno} 行字段 {cname} 含非数值文本")
                continue
            if not math.isfinite(fv):
                nonfinite_vals += 1
                row_missing = True
                _note_err(f"第 {rno} 行字段 {cname} 含溢出/非有限数值")
        if not row_missing:
            kept_keys.append(k_pair)

    if bad_rows:
        issues.append(f"存在 {bad_rows} 行宽度不符")
    if empty_keys:
        issues.append(f"存在 {empty_keys} 行主键为空")
    if dup_keys:
        issues.append(f"存在 {dup_keys} 行重复主键")
    if ws_keys:
        issues.append(f"存在 {ws_keys} 行主键含首尾空白（拒绝静默修改标识）")
    if float_or_sci_keys:
        issues.append(f"存在 {float_or_sci_keys} 行主键含小数/科学计数/非整数格式（无法证明无损映射）")
    if nonfinite_vals:
        issues.append(f"模型字段存在 {nonfinite_vals} 处非有限值（NaN/Inf）")
    if ambig_missing_vals:
        issues.append(f"模型字段存在 {ambig_missing_vals} 处未登记缺失符号（仅允许空串表示缺失，禁止把缺失当零）")
    if nonnumeric_vals:
        issues.append(f"模型字段存在 {nonnumeric_vals} 处非数值文本")

    # Collision check if code has both leading-zero and plain integer forms (e.g., "001" and "1")
    lz_collisions = sorted(seen_lz_codes & seen_int_codes)
    if code_has_lz:
        inferred_code_type = "string"
        if lz_collisions:
            warnings.append(f"检测到前导零与去零后同值编码（{len(lz_collisions)} 组），已按 string 无损保留，禁止转整数合并。")
        else:
            warnings.append("检测到前导零企业编码，已按 string 类型无损保留。")
    elif code_has_nonint:
        inferred_code_type = "string"
    else:
        inferred_code_type = "integer"

    complete_n = len(kept_keys)
    missing_union = row_count - complete_n if (not bad_rows and not empty_keys and not dup_keys and not ws_keys and not float_or_sci_keys) else None
    singleton_losses = []
    cur = list(kept_keys)
    if not issues and cur:
        while cur:
            gc = Counter(k for k, _ in cur)
            yc = Counter(t for _, t in cur)
            nxt = [(k, t) for k, t in cur if gc[k] > 1 and yc[t] > 1]
            if len(nxt) == len(cur):
                break
            singleton_losses.append(len(cur) - len(nxt))
            cur = nxt
    final_n = len(cur)
    final_g = len({k for k, _ in cur})
    years = sorted({t for _, t in cur})
    ref_key_sha = None
    if not issues and cur:
        try:
            ref_key_sha = ascii_lf_key_sha256(cur, numeric_sort=(inferred_code_type == "integer"))
        except UnicodeEncodeError:
            ref_key_sha = None
            warnings.append("企业编码含非 ASCII 字符，未生成 ASCII 参考键摘要（内部使用 JSON SHA-256）。")

    return dict(
        ok=(len(issues) == 0),
        bytes=nbytes,
        rows=row_count,
        columns=len(headers),
        file_sha256=file_sha,
        allowed_projection=list(r5c.ALLOWED_13),
        excluded_column_count=len(excluded_cols),
        excluded_sensitive_count=len(excluded_sensitive),
        code_literal_type=inferred_code_type,
        code_has_leading_zeros=code_has_lz,
        leading_zero_collision_count=len(lz_collisions),
        year_literal_type="integer",
        missing={c: int(missing_per_col.get(c, 0)) for c in r5c.MODEL_COLS_11 if missing_per_col.get(c, 0) > 0},
        missing_union=missing_union,
        complete=complete_n,
        singleton_losses=singleton_losses,
        N=final_n,
        G=final_g,
        years=years,
        base=years[0] if years else None,
        df=(final_g - 1) if final_g > 0 else 0,
        key_digest_format=("decimal code,year sorted numerically; ASCII; LF after each pair; no header"
                           if inferred_code_type == "integer"
                           else "string code,year sorted lexicographically; ASCII; LF after each pair; no header"),
        reference_key_sha256=ref_key_sha,
        issues=issues,
        error_samples=sample_error_msgs,
        warnings=warnings,
    )


def build_raw_13col_csv(authorized_csv_bytes: bytes) -> bytes:
    """Build strictly 13-column original-header CSV WITHOUT filtering, dropping, or recoding rows."""
    text = authorized_csv_bytes.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    headers = list(reader.fieldnames or [])
    for c in r5c.ALLOWED_13:
        if c not in headers:
            raise ValueError(f"授权投影缺少必需原始列：{c}")
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(r5c.ALLOWED_13)
    for rec in reader:
        writer.writerow([rec[c] for c in r5c.ALLOWED_13])
    return buf.getvalue().encode("utf-8")


def fixed_design_issue(raw):
    """Two-way FE identifiability on complete, recursively non-singleton rows.
    Alternating projection handles unbalanced panels. No outcome regression.
    """
    from collections import Counter, defaultdict
    from math import fsum, sqrt
    rows = [r for r in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
            if all(r[k].strip() for k in r5c.MODEL_COLS_11)]
    while rows:
        counts = {k: Counter(r[k] for r in rows) for k in ("code", "year")}
        keep = [r for r in rows if all(counts[k][r[k]] > 1 for k in counts)]
        if len(keep) == len(rows):
            break
        rows = keep
    groups = []
    for k in ("code", "year"):
        index = defaultdict(list)
        for i, r in enumerate(rows):
            index[r[k]].append(i)
        groups.append(list(index.values()))
    basis = []
    issues = []
    for name in r5c.ESTIMAND_COLS_10 + ["TFP_LP"]:
        v = [float(r[name]) for r in rows]
        scale = max(map(abs, v), default=0) or 1
        v = [x/scale for x in v]
        for _ in range(500):
            delta = 0
            for partition in groups:
                for group in partition:
                    mean = fsum(v[i] for i in group)/len(group)
                    delta = max(delta, abs(mean))
                    for i in group:
                        v[i] -= mean
            if delta < 1e-13:
                break
        else:
            return "双向固定效应投影未收敛，请检查面板连通性"
        if max(map(abs, v), default=0) < 1e-11:
            issues.append(name+" 被企业或年份效应吸收")
            continue
        if name == "TFP_LP":
            continue
        for u in basis:
            weight = fsum(x*y for x,y in zip(v,u))
            v = [x-weight*y for x,y in zip(v,u)]
        norm = sqrt(fsum(x*x for x in v))
        if norm < 1e-10:
            issues.append(name+" 与其他解释变量共线")
        else:
            basis.append([x/norm for x in v])
    if issues:
        return f"双向固定效应后秩 {len(basis)}/10 · " + "；".join(issues)
