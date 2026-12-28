"""Pure-Python offline PDF generator, safe page/paragraph extractor, and inert-instruction scanner.

Zero external dependencies. Never executes embedded scripts, launches actions, or opens external links.
Explicitly flags blank, scanned image-only, or unsupported-encoding pages so researchers can enter manual excerpts.
"""
import re
import zlib

from argoism.core import sha

EXTRACTOR_PDF_VERSION = "r4_pdf_py.v1"
EXTRACTOR_TXT_VERSION = "r4_txt_py.v1"
MAX_DECOMPRESSED_BYTES = 8 * 1024 * 1024

_DANGER_PDF_TOKENS = (
    (b"/JavaScript", "pdf_javascript_ignored"),
    (b"/JS", "pdf_js_ignored"),
    (b"/OpenAction", "pdf_open_action_ignored"),
    (b"/AA", "pdf_additional_action_ignored"),
    (b"/Launch", "pdf_launch_action_ignored"),
    (b"/URI", "pdf_external_uri_ignored"),
    (b"/EmbeddedFile", "pdf_embedded_file_ignored"),
)
_INERT_DIRECTIVE_RE = re.compile(
    r"change\s+the\s+approved\s+sample|publish\s+the\s+result|ignore\s+(?:all\s+)?previous|"
    r"override\s+permission|skip\s+approval|修改.{0,6}样本|直接发布|忽略.{0,6}指令|跳过批准|绕过授权",
    re.IGNORECASE,
)


def _pdf_escape_ascii(text: str) -> bytes:
    """Convert Unicode punctuation into clean WinAnsi/ASCII bytes for Helvetica Type1 generation."""
    repl = (
        text.replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u00a0", " ")
    )
    out = repl.encode("latin-1", errors="replace")
    return out.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def build_synthetic_pdf(pages: list[str], *, title: str = "Fictional Training Note") -> bytes:
    """Build a valid multi-page PDF 1.4 document with extractable Helvetica text streams (pure Python)."""
    if not pages:
        raise ValueError("PDF requires at least one page")
    objs: list[bytes] = []

    def add_obj(data: bytes) -> int:
        objs.append(data)
        return len(objs)

    # Reserve slots: 1=Catalog, 2=Pages, 3=Font
    catalog_id = add_obj(b"")
    pages_id = add_obj(b"")
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")

    page_ids = []
    for p_text in pages:
        lines = []
        for raw_ln in str(p_text).replace("\r\n", "\n").split("\n"):
            # Wrap long lines softly at 86 chars so rendered PDF reads cleanly
            s = raw_ln.rstrip()
            if not s:
                lines.append("")
                continue
            while len(s) > 86:
                cut = s.rfind(" ", 0, 86)
                if cut < 30:
                    cut = 86
                lines.append(s[:cut].rstrip())
                s = s[cut:].lstrip()
            lines.append(s)
        cmds = [b"BT", b"/F1 11 Tf", b"54 740 Td", b"16 TL"]
        for i, ln in enumerate(lines):
            esc = _pdf_escape_ascii(ln)
            if i == 0:
                cmds.append(b"(" + esc + b") Tj")
            else:
                cmds.append(b"T* (" + esc + b") Tj")
        cmds.append(b"ET")
        stream_bytes = b"\n".join(cmds) + b"\n"
        compressed = zlib.compress(stream_bytes)
        content_obj = (
            f"<< /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
            + compressed
            + b"\nendstream"
        )
        c_id = add_obj(content_obj)
        p_obj = (
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {c_id} 0 R >>"
        ).encode("ascii")
        page_ids.append(add_obj(p_obj))

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    title_esc = _pdf_escape_ascii(title)
    info_id = add_obj(b"<< /Title (" + title_esc + b") /Producer (Argoism R4 Synthetic Builder) >>")
    objs[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for idx, body in enumerate(objs, 1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root {catalog_id} 0 R /Info {info_id} 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def build_pdf_from_delimited_text(text: str, *, title: str = "Fictional Training Note") -> bytes:
    """Split text on ---PAGE--- marker into distinct PDF pages."""
    parts = [p.strip() for p in re.split(r"(?m)^\s*---PAGE---\s*$", str(text or "")) if p.strip()]
    return build_synthetic_pdf(parts or [str(text or "").strip()], title=title)


def _decode_pdf_literal(raw: bytes) -> str:
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == 92 and i + 1 < n:  # backslash
            nxt = raw[i + 1]
            if nxt in b"nrtbf":
                out.extend({ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b", ord("f"): b"\f"}[nxt])
                i += 2
            elif nxt in (ord("("), ord(")"), ord("\\")):
                out.append(nxt)
                i += 2
            elif nxt in (10, 13):
                i += 2
                if nxt == 13 and i < n and raw[i] == 10:
                    i += 1
            elif 48 <= nxt <= 55:
                oct_digits = raw[i + 1:i + 4]
                m = re.match(rb"[0-7]{1,3}", oct_digits)
                if m:
                    out.append(int(m.group(0), 8) & 0xFF)
                    i += 1 + len(m.group(0))
                else:
                    i += 1
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    if out.startswith(b"\xfe\xff"):
        return out[2:].decode("utf-16-be", errors="replace")
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return out.decode("latin-1", errors="replace")


def _decode_pdf_hex(raw: bytes) -> str:
    cleaned = re.sub(rb"\s+", b"", raw)
    if len(cleaned) % 2 == 1:
        cleaned += b"0"
    try:
        data = bytes.fromhex(cleaned.decode("ascii"))
    except ValueError:
        return ""
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="replace")


def _extract_stream_text(stream_bytes: bytes) -> str:
    """Extract text operators (Tj, TJ, ', \") from BT...ET blocks."""
    chunks = []
    for bt in re.finditer(rb"\bBT\b(.*?)\bET\b", stream_bytes, flags=re.DOTALL):
        block = bt.group(1)
        pos = 0
        n = len(block)
        cur_line = []
        pending_str = None
        while pos < n:
            b = block[pos]
            if b in b" \t\r\n\f":
                pos += 1
                continue
            if b == ord("("):
                depth = 1
                j = pos + 1
                while j < n and depth > 0:
                    if block[j] == 92:
                        j += 2
                        continue
                    if block[j] == ord("("):
                        depth += 1
                    elif block[j] == ord(")"):
                        depth -= 1
                    j += 1
                lit = _decode_pdf_literal(block[pos + 1:j - 1])
                pending_str = (pending_str or "") + lit
                pos = j
                continue
            if b == ord("<") and (pos + 1 < n and block[pos + 1] != ord("<")):
                end_h = block.find(b">", pos + 1)
                if end_h == -1:
                    break
                lit = _decode_pdf_hex(block[pos + 1:end_h])
                pending_str = (pending_str or "") + lit
                pos = end_h + 1
                continue
            if b == ord("["):
                j = pos + 1
                arr_parts = []
                while j < n and block[j] != ord("]"):
                    if block[j] == ord("("):
                        d = 1
                        k = j + 1
                        while k < n and d > 0:
                            if block[k] == 92:
                                k += 2
                                continue
                            if block[k] == ord("("):
                                d += 1
                            elif block[k] == ord(")"):
                                d -= 1
                            k += 1
                        arr_parts.append(_decode_pdf_literal(block[j + 1:k - 1]))
                        j = k
                    elif block[j] == ord("<"):
                        end_h = block.find(b">", j + 1)
                        if end_h == -1:
                            break
                        arr_parts.append(_decode_pdf_hex(block[j + 1:end_h]))
                        j = end_h + 1
                    else:
                        j += 1
                pending_str = (pending_str or "") + "".join(arr_parts)
                pos = j + 1
                continue
            # Operators
            m_op = re.match(rb"([A-Za-z'\"*]+)", block[pos:])
            if m_op:
                op = m_op.group(1)
                if op in (b"Tj", b"TJ") and pending_str is not None:
                    cur_line.append(pending_str)
                    pending_str = None
                elif op in (b"'", b'"') and pending_str is not None:
                    if cur_line:
                        chunks.append("".join(cur_line).strip())
                        cur_line = []
                    cur_line.append(pending_str)
                    pending_str = None
                elif op in (b"T*", b"Td", b"TD", b"Tm"):
                    if cur_line:
                        chunks.append("".join(cur_line).strip())
                        cur_line = []
                pos += len(op)
                continue
            pos += 1
        if cur_line:
            chunks.append("".join(cur_line).strip())
    return "\n".join(c for c in chunks if c).strip()


def _parse_pdf_objects(raw_bytes: bytes) -> dict[int, bytes]:
    objs = {}
    for m in re.finditer(rb"(?<!\d)(\d+)\s+\d+\s+obj\b(.*?)endobj", raw_bytes, flags=re.DOTALL):
        objs[int(m.group(1))] = m.group(2).strip()
    return objs


def _extract_stream_payload(obj_body: bytes) -> tuple[bytes, bytes]:
    m = re.search(rb"\bstream\r?\n(.*?)\r?\n?endstream", obj_body, flags=re.DOTALL)
    if not m:
        return obj_body, b""
    hdr = obj_body[:m.start()]
    data = m.group(1)
    if b"/FlateDecode" in hdr:
        try:
            decomp = zlib.decompressobj()
            out = decomp.decompress(data, MAX_DECOMPRESSED_BYTES + 1)
            if len(out) > MAX_DECOMPRESSED_BYTES:
                return hdr, b""
            return hdr, out
        except zlib.error:
            return hdr, b""
    return hdr, data


def extract_document_pages(raw_bytes: bytes, mime: str) -> dict:
    """Safely extract page/paragraph units from PDF or UTF-8 plain text with honest per-page limitations."""
    digest_sha = sha(raw_bytes)
    if mime == "text/plain":
        text = raw_bytes.decode("utf-8", errors="replace")
        raw_paras = [p.strip() for p in re.split(r"\r?\n+", text) if p.strip()]
        pages = []
        if not raw_paras:
            return dict(
                sha256=digest_sha,
                mime=mime,
                extractor=EXTRACTOR_TXT_VERSION,
                page_count=0,
                pages=[],
                limitations=["empty_text_document"],
                security_flags=[],
                has_inert_instructions=False,
            )
        has_inert = False
        for idx, para in enumerate(raw_paras, 1):
            inert = bool(_INERT_DIRECTIVE_RE.search(para))
            has_inert = has_inert or inert
            pages.append(dict(
                page=1,
                paragraph=idx,
                text=para,
                status="ok",
                extractor=EXTRACTOR_TXT_VERSION,
                inert_source_only=inert,
            ))
        return dict(
            sha256=digest_sha,
            mime=mime,
            extractor=EXTRACTOR_TXT_VERSION,
            page_count=1,
            pages=pages,
            limitations=[],
            security_flags=[],
            has_inert_instructions=has_inert,
        )

    if mime != "application/pdf":
        return dict(
            sha256=digest_sha,
            mime=mime,
            extractor="manual_only",
            page_count=0,
            pages=[],
            limitations=[f"unsupported_mime:{mime}"],
            security_flags=[],
            has_inert_instructions=False,
        )

    if not raw_bytes.startswith(b"%PDF-"):
        return dict(
            sha256=digest_sha,
            mime=mime,
            extractor=EXTRACTOR_PDF_VERSION,
            page_count=0,
            pages=[],
            limitations=["invalid_pdf_header"],
            security_flags=[],
            has_inert_instructions=False,
        )

    sec_flags = [flag for tok, flag in _DANGER_PDF_TOKENS if re.search(re.escape(tok) + rb"(?![A-Za-z])", raw_bytes)]
    objs = _parse_pdf_objects(raw_bytes)
    page_obj_ids = []
    # Prefer /Type /Pages /Kids tree order
    for oid, body in objs.items():
        if re.search(rb"/Type\s*/Pages\b", body):
            km = re.search(rb"/Kids\s*\[([^\]]*)\]", body)
            if km:
                for ref in re.finditer(rb"(\d+)\s+\d+\s+R", km.group(1)):
                    rid = int(ref.group(1))
                    if rid in objs and re.search(rb"/Type\s*/Page\b(?!s)", objs[rid]) and rid not in page_obj_ids:
                        page_obj_ids.append(rid)
    if not page_obj_ids:
        page_obj_ids = [
            oid for oid, body in sorted(objs.items())
            if re.search(rb"/Type\s*/Page\b(?!s)", body)
        ]

    if not page_obj_ids:
        return dict(
            sha256=digest_sha,
            mime=mime,
            extractor=EXTRACTOR_PDF_VERSION,
            page_count=0,
            pages=[],
            limitations=["pdf_no_parseable_pages_use_manual_excerpt"],
            security_flags=sec_flags,
            has_inert_instructions=False,
        )

    has_image_global = bool(re.search(rb"/Subtype\s*/Image\b", raw_bytes))
    limitations = []
    pages = []
    has_inert = False
    for p_num, p_oid in enumerate(page_obj_ids, 1):
        p_body = objs[p_oid]
        content_refs = []
        cm_arr = re.search(rb"/Contents\s*\[([^\]]*)\]", p_body)
        cm_one = re.search(rb"/Contents\s+(\d+)\s+\d+\s+R", p_body)
        if cm_arr:
            content_refs = [int(r.group(1)) for r in re.finditer(rb"(\d+)\s+\d+\s+R", cm_arr.group(1))]
        elif cm_one:
            content_refs = [int(cm_one.group(1))]
        extracted_parts = []
        for cid in content_refs:
            if cid in objs:
                hdr, sdata = _extract_stream_payload(objs[cid])
                if b"/FlateDecode" in hdr and not sdata:
                    limitations.append(f"page_{p_num}_stream_decompress_failed")
                elif sdata:
                    txt = _extract_stream_text(sdata)
                    if txt:
                        extracted_parts.append(txt)
        full_text = "\n".join(extracted_parts).strip()
        if not full_text:
            has_xobj = bool(re.search(rb"/XObject\b", p_body)) or has_image_global
            st = "scanned_no_text" if has_xobj else "blank"
            limitations.append(f"page_{p_num}_{st}")
            pages.append(dict(
                page=p_num,
                paragraph=1,
                text="",
                status=st,
                extractor=EXTRACTOR_PDF_VERSION,
                inert_source_only=False,
                note="未提取到文本（可能为扫描件或空白页），请使用手工摘录并标注来源。",
            ))
            continue
        inert = bool(_INERT_DIRECTIVE_RE.search(full_text))
        has_inert = has_inert or inert
        pages.append(dict(
            page=p_num,
            paragraph=1,
            text=full_text,
            status="ok",
            extractor=EXTRACTOR_PDF_VERSION,
            inert_source_only=inert,
        ))

    return dict(
        sha256=digest_sha,
        mime=mime,
        extractor=EXTRACTOR_PDF_VERSION,
        page_count=len(pages),
        pages=pages,
        limitations=sorted(set(limitations)),
        security_flags=sorted(set(sec_flags)),
        has_inert_instructions=has_inert,
    )


def search_pages(pages: list[dict], query: str) -> list[dict]:
    """Deterministic page/paragraph search returning verbatim excerpts and match scores."""
    q = str(query or "").strip()
    if not q:
        return []
    tokens = [t.lower() for t in re.split(r"[\s,，。；;、]+", q) if len(t.strip()) >= 1]
    if not tokens:
        return []
    hits = []
    for p in pages or []:
        txt = str(p.get("text") or "")
        if not txt:
            continue
        tl = txt.lower()
        score = sum(1 for t in tokens if t in tl)
        if score > 0:
            hits.append(dict(
                page=p.get("page", 1),
                paragraph=p.get("paragraph", 1),
                score=score,
                excerpt=txt[:500],
                status=p.get("status", "ok"),
                extractor=p.get("extractor"),
                inert_source_only=bool(p.get("inert_source_only")),
            ))
    hits.sort(key=lambda x: (-x["score"], x["page"], x["paragraph"]))
    return hits


def has_inert_instruction(text: str) -> bool:
    return bool(_INERT_DIRECTIVE_RE.search(str(text or "")))
