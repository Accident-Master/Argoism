"""R4-01..04: Persistent projects, immutable references (PDF/text/data/R3), memories, method notes, retrieval & reverse lookup."""
import base64
import uuid

from argoism.core import Problem, digest, now, sha
from argoism import (
    r3_contracts as r3c,
    r4_contracts as rc,
    r4_pdf,
    research_assets as r_assets,
)
from argoism.study_service import require


def _project_items(s, kind, project_id):
    return [
        h for h in s.heads(kind)
        if h["body"].get("project_id") == project_id
    ]


def create_project(s, body):
    require(s.actor.kind == "owner", "仅研究空间所有者可创建研究项目", 403)
    title = str((body or {}).get("title") or "").strip()
    question = str((body or {}).get("question") or "").strip()
    require(0 < len(title) <= 120, "项目名称须为 1–120 字")
    require(0 < len(question) <= 600, "研究问题须为 1–600 字")
    pid = str(uuid.uuid4())
    ts = now()
    pbody = dict(
        schema="project.v1",
        id=pid,
        owner_id=s.owner,
        title=title,
        question=question,
        scope_note=str((body or {}).get("scope_note") or "")[:300],
        status="active",
        r3_project_code=str((body or {}).get("r3_project_code") or "SPEC-01").strip()[:32],
        created_at=ts,
        updated_at=ts,
    )
    rec = s.append(rc.PROJECT_KIND, pbody, stream=pid)
    seed_default_method_notes(s, pid)
    return dict(id=pid, version=rec["version"], project=rec["body"])


def revise_project(s, project_id, body):
    require(s.actor.kind == "owner", "仅研究空间所有者可修订项目", 403)
    cur = s.latest(rc.PROJECT_KIND, project_id)
    require(cur is not None, "未找到研究项目", 404)
    exp_v = (body or {}).get("expected_version")
    if exp_v is not None:
        require(cur["version"] == int(exp_v), "项目修订已变化，请刷新后再提交", 409)
    b = dict(cur["body"])
    if "title" in (body or {}):
        t = str(body["title"]).strip()
        require(0 < len(t) <= 120, "项目名称须为 1–120 字")
        b["title"] = t
    if "question" in (body or {}):
        q = str(body["question"]).strip()
        require(0 < len(q) <= 600, "研究问题须为 1–600 字")
        b["question"] = q
    if "scope_note" in (body or {}):
        b["scope_note"] = str(body["scope_note"])[:300]
    if "status" in (body or {}):
        require(body["status"] in ("active", "paused", "archived"), "不支持的项目状态")
        b["status"] = body["status"]
    b["updated_at"] = now()
    rec = s.append(rc.PROJECT_KIND, b, stream=project_id, previous=cur["id"])
    return dict(id=project_id, version=rec["version"], project=rec["body"])


def list_projects(s, query=""):
    require(s.actor.kind == "owner", "仅研究空间所有者可查看研究项目", 403)
    q = str(query or "").strip().lower()
    out = []
    for h in s.heads(rc.PROJECT_KIND):
        pb = h["body"]
        if q and q not in (pb.get("title") or "").lower() and q not in (pb.get("question") or "").lower():
            continue
        pid = pb["id"]
        rounds = _project_items(s, rc.ROUND_KIND, pid)
        refs = _project_items(s, rc.REFERENCE_KIND, pid)
        mems = _project_items(s, rc.MEMORY_KIND, pid)
        rounds.sort(key=lambda r: r["body"].get("created_at") or "", reverse=True)
        latest_r = rounds[0]["body"] if rounds else None
        out.append(dict(
            id=pid,
            version=h["version"],
            title=pb["title"],
            question=pb["question"],
            status=pb.get("status", "active"),
            r3_project_code=pb.get("r3_project_code", "SPEC-01"),
            round_count=len(rounds),
            reference_count=len(refs),
            memory_count=sum(1 for m in mems if m["body"].get("status") == "active"),
            latest_round=(
                dict(id=latest_r["id"], round_no=latest_r.get("round_no"), phase=latest_r.get("phase"),
                     method_kind=(latest_r.get("summary") or {}).get("method_kind"), updated_at=latest_r.get("updated_at"))
                if latest_r else None
            ),
            created_at=pb.get("created_at"),
            updated_at=pb.get("updated_at"),
        ))
    out.sort(key=lambda x: x["updated_at"] or "", reverse=True)
    return out


def get_project_detail(ledger, s, project_id):
    require(s.actor.kind == "owner", "仅研究空间所有者可查看研究项目", 403)
    h = s.latest(rc.PROJECT_KIND, project_id)
    require(h is not None, "未找到研究项目", 404)
    refs = []
    for r in _project_items(s, rc.REFERENCE_KIND, project_id):
        rb = dict(r["body"])
        refs.append(dict(rb, version=r["version"]))
    refs.sort(key=lambda x: x.get("created_at") or "", reverse=True)

    mems = [dict(m["body"], version=m["version"]) for m in _project_items(s, rc.MEMORY_KIND, project_id)]
    mems.sort(key=lambda x: x.get("created_at") or "", reverse=True)

    methods = [dict(m["body"], version=m["version"]) for m in _project_items(s, rc.METHOD_NOTE_KIND, project_id)]
    methods.sort(key=lambda x: (x.get("method_kind") or "", -x.get("version", 1)))

    rounds = []
    for rn in _project_items(s, rc.ROUND_KIND, project_id):
        rb = dict(rn["body"])
        pl = s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"])["body"] if rb.get("plan_id") and s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"]) else {}
        rounds.append(dict(
            id=rb["id"],
            round_no=rb.get("round_no"),
            origin=rb.get("origin", "r4"),
            parent_round_id=rb.get("parent_round_id"),
            r3_task_id=rb.get("r3_task_id"),
            r2_run_id=rb.get("r2_run_id"),
            goal=pl.get("raw_goal") or rb.get("goal") or "",
            method_kind=pl.get("method_kind") or (rb.get("summary") or {}).get("method_kind"),
            phase=rb.get("phase"),
            paused=bool(rb.get("paused")),
            reportable=bool((rb.get("summary") or {}).get("reportable")),
            main_status=(rb.get("summary") or {}).get("main_status"),
            aux_status=(rb.get("summary") or {}).get("aux_status"),
            review_status=(rb.get("summary") or {}).get("review_status"),
            estimate=(rb.get("summary") or {}).get("sen_slope") if (rb.get("summary") or {}).get("method_kind") == "sen" else ((rb.get("summary") or {}).get("core") or {}).get("b"),
            snapshot_version=((pl.get("r3_summary_card") or {}).get("snapshot_version") or (rb.get("summary") or {}).get("snapshot_version")),
            dataset_name=((pl.get("r3_summary_card") or {}).get("dataset_name") or (rb.get("summary") or {}).get("dataset_name")),
            comparison_status=(rb.get("comparison") or {}).get("status"),
            detached=bool(rb.get("detached")),
            created_at=rb.get("created_at"),
            updated_at=rb.get("updated_at"),
        ))
    rounds.sort(key=lambda x: (x.get("round_no") or 0, x.get("created_at") or ""), reverse=True)
    return dict(
        project=dict(h["body"], version=h["version"]),
        references=refs,
        memories=mems,
        method_notes=methods,
        rounds=rounds,
        restored_marker=rc.restore_marker(ledger),
    )


def upload_source_and_bind(s, project_id, body):
    """Upload a synthetic A0 text or PDF document, extract verifiable pages, and create immutable reference.v1."""
    require(s.actor.kind == "owner", "仅研究空间所有者可绑定资料", 403)
    require(s.latest(rc.PROJECT_KIND, project_id) is not None, "未找到研究项目", 404)
    role = str((body or {}).get("role") or "literature").strip()
    require(role in ("literature", "theory"), "上传资料角色须为 literature 或 theory")
    title = str((body or {}).get("title") or "").strip()
    mime = str((body or {}).get("mime") or "text/plain").strip()
    require(0 < len(title) <= 160, "资料标题须为 1–160 字")
    require(mime in ("text/plain", "application/pdf"), "当前仅支持 text/plain 与 application/pdf")

    if body.get("content_b64"):
        raw = base64.b64decode(body["content_b64"], validate=True)
    elif isinstance(body.get("text"), str):
        raw = body["text"].encode("utf-8")
    else:
        raise Problem(422, "INVALID_REQUEST", "请提供 content_b64 或 text 内容")
    require(0 < len(raw) <= 6_000_000, "资料须为 1 字节至 6 MB")

    content_sha = sha(raw)
    blob_id = content_sha
    existing_blob = s.latest(rc.SOURCE_BLOB_KIND, blob_id)
    if existing_blob is None:
        s.append(
            rc.SOURCE_BLOB_KIND,
            dict(
                schema="r4_source_blob.v1",
                sha256=content_sha,
                mime=mime,
                size=len(raw),
                content_b64=base64.b64encode(raw).decode("ascii"),
                created_at=now(),
            ),
            stream=blob_id,
        )

    extracted = r4_pdf.extract_document_pages(raw, mime)
    manual_excerpt = str((body or {}).get("manual_excerpt") or "").strip()
    req_page = int((body or {}).get("page") or 1)
    req_para = int((body or {}).get("paragraph") or 1)
    if manual_excerpt:
        chosen_excerpt = manual_excerpt[:1000]
        extractor = "manual"
        inert_flag = r4_pdf.has_inert_instruction(chosen_excerpt)
    else:
        matched_page = next((p for p in extracted["pages"] if p["page"] == req_page and p["text"]), None)
        if not matched_page:
            matched_page = next((p for p in extracted["pages"] if p["text"]), None)
        chosen_excerpt = matched_page["text"][:1000] if matched_page else ""
        if matched_page:
            req_page = matched_page["page"]
            req_para = matched_page["paragraph"]
        extractor = extracted["extractor"]
        inert_flag = bool(extracted["has_inert_instructions"])

    ref_id = str(body.get("stream_id") or uuid.uuid4())
    prev = s.latest(rc.REFERENCE_KIND, ref_id)
    ref_body = dict(
        schema="reference.v1",
        id=ref_id,
        project_id=project_id,
        role=role,
        title=title,
        origin=str((body or {}).get("origin") or "local_a0_upload")[:240],
        mime=mime,
        blob_sha256=content_sha,
        content_sha256=content_sha,
        size=len(raw),
        page=req_page,
        paragraph=req_para,
        page_count=extracted["page_count"],
        excerpt=chosen_excerpt,
        extractor=extractor,
        limitations=extracted["limitations"],
        security_flags=extracted["security_flags"],
        inert_source_only=inert_flag,
        purpose=str((body or {}).get("purpose") or "仅作只读文献/理论依据，无权改变执行权限")[:200],
        visibility="project",
        active=True,
        created_at=now(),
        pages=[{k: p.get(k) for k in ("page", "paragraph", "text", "status", "extractor", "inert_source_only", "note")} for p in extracted["pages"]],
    )
    rec = s.append(rc.REFERENCE_KIND, ref_body, stream=ref_id, previous=prev["id"] if prev else None)
    return dict(id=ref_id, version=rec["version"], reference=rec["body"])


def revise_reference(s, project_id, ref_id, body):
    cur = s.latest(rc.REFERENCE_KIND, ref_id)
    require(cur is not None and cur["body"].get("project_id") == project_id, "未找到项目内该资料引用", 404)
    exp_v = (body or {}).get("expected_version")
    if exp_v is not None:
        require(cur["version"] == int(exp_v), "资料引用版本已变化，请刷新后再修订", 409)
    merged = dict(body or {}, stream_id=ref_id, role=cur["body"]["role"], title=(body or {}).get("title") or cur["body"]["title"])
    if not merged.get("content_b64") and not merged.get("text"):
        # Re-bind metadata/manual excerpt against same immutable blob
        b = dict(cur["body"])
        if "manual_excerpt" in (body or {}):
            b["excerpt"] = str(body["manual_excerpt"]).strip()[:1000]
            b["extractor"] = "manual"
            b["inert_source_only"] = r4_pdf.has_inert_instruction(b["excerpt"])
        if "page" in (body or {}):
            b["page"] = int(body["page"])
        if "active" in (body or {}):
            b["active"] = bool(body["active"])
        if "title" in (body or {}):
            b["title"] = str(body["title"]).strip()[:160]
        rec = s.append(rc.REFERENCE_KIND, b, stream=ref_id, previous=cur["id"])
        return dict(id=ref_id, version=rec["version"], reference=rec["body"])
    return upload_source_and_bind(s, project_id, merged)


def search_reference_pages(s, project_id, ref_id, query):
    cur = s.latest(rc.REFERENCE_KIND, ref_id)
    require(cur is not None and cur["body"].get("project_id") == project_id, "未找到项目内该资料", 404)
    rb = cur["body"]
    hits = r4_pdf.search_pages(rb.get("pages") or [], query)
    return dict(
        ref_id=ref_id,
        version=cur["version"],
        title=rb.get("title"),
        content_sha256=rb.get("content_sha256"),
        page_count=rb.get("page_count"),
        limitations=rb.get("limitations") or [],
        security_flags=rb.get("security_flags") or [],
        hits=hits,
    )


def bind_snapshot_ref(ledger, s, project_id, body):
    """Explicitly link an currently authorized compute snapshot into this project (never copies large tables)."""
    require(s.actor.kind == "owner", "仅研究空间所有者可绑定数据资产", 403)
    require(s.latest(rc.PROJECT_KIND, project_id) is not None, "未找到研究项目", 404)
    snap_id = str((body or {}).get("snapshot_id") or "").strip()
    sources = r_assets.list_authorized_sources(ledger, s)
    src = next((x for x in sources if x["snapshot_id"] == snap_id and x.get("eligible")), None)
    require(src is not None, "所选数据快照不存在或当前无 compute 授权，无法绑定", 403)
    for existing in _project_items(s, rc.REFERENCE_KIND, project_id):
        if existing["body"].get("role") == "data_snapshot" and existing["body"].get("snapshot_id") == snap_id:
            return dict(id=existing["stream"], version=existing["version"], reference=existing["body"], replay=True)
    ref_id = str(uuid.uuid4())
    rb = dict(
        schema="reference.v1",
        id=ref_id,
        project_id=project_id,
        role="data_snapshot",
        title=f"{src['dataset_name']} V{src['version']}",
        origin="data_governance",
        snapshot_id=snap_id,
        dataset_id=src.get("dataset_id"),
        dataset_name=src["dataset_name"],
        snapshot_version=src["version"],
        grant_id=src["grant_id"],
        content_sha256=digest({"snapshot_id": snap_id, "columns": src.get("allowed_columns"), "key_fields": src.get("key_fields")}),
        page=1,
        paragraph=1,
        excerpt=f"授权列：{', '.join(src.get('allowed_columns') or [])}",
        extractor="r4_snapshot_meta.v1",
        limitations=[],
        security_flags=[],
        inert_source_only=False,
        visibility="project",
        active=True,
        created_at=now(),
    )
    rec = s.append(rc.REFERENCE_KIND, rb, stream=ref_id)
    return dict(id=ref_id, version=rec["version"], reference=rec["body"], replay=False)


def seed_default_method_notes(s, project_id):
    """Create initial structured method_note.v1 cards linked to real registered TWFE/Skill and Sen contracts."""
    existing_kinds = {h["body"].get("method_kind") for h in _project_items(s, rc.METHOD_NOTE_KIND, project_id)}
    twfe_m = next((h for h in s.heads(r_assets.METHOD) if h["body"].get("status") == "registered" and h["body"].get("enabled", True)), None)
    sk_rec = next((h for h in s.heads(r_assets.SKILL) if h["body"].get("source") == r_assets.UPSTREAM and h["body"].get("pinned")), None)
    created = []
    if "sen" not in existing_kinds:
        nid = str(uuid.uuid4())
        body = dict(
            schema="method_note.v1",
            id=nid,
            project_id=project_id,
            method_kind="sen",
            name="受控单变量 Sen 斜率说明卡",
            executable_method_id="controlled_a0.sen_slope",
            executable_version="1.0",
            skill_commit=None,
            purpose="在无需参数分布或固定效应假设下，稳健描述两个数值变量的成对中位数斜率。",
            data_requirements="单张获准面板/表，至少 2 行有效观测且 X 不全相同；至多 1 个单列筛选。",
            variable_roles=dict(exposure="数值自变量 X", outcome="数值因变量 Y"),
            units_rule="X 与 Y 须标明可比较单位；单位变化时禁止直接与历史结果作差。",
            key_assumptions=["无参数中位数斜率，不构建置信区间", "自动排除相同 X 配对"],
            stop_conditions=["X 全相同", "多条件筛选或要求固定效应/聚类"],
            unsupported_inferences=["因果效应", "控制变量后的偏效应", "参数显著性检验"],
            source_refs=[],
            lean_status="未证明",
            evidence_level="descriptive_only",
            active=True,
            created_at=now(),
        )
        created.append(s.append(rc.METHOD_NOTE_KIND, body, stream=nid)["body"])
    if "twfe" not in existing_kinds:
        nid = str(uuid.uuid4())
        body = dict(
            schema="method_note.v1",
            id=nid,
            project_id=project_id,
            method_kind="twfe",
            name="双向固定效应（TWFE）说明卡",
            executable_method_id=twfe_m["id"] if twfe_m else None,
            executable_version=str(twfe_m["version"]) if twfe_m else None,
            skill_commit=sk_rec["body"].get("commit") if sk_rec else r_assets.PIN,
            purpose="企业×年份双向固定效应与企业键聚类标准误（CR1，df=G−1），Stata 18 主估计 + Python 50 项独立复算。",
            data_requirements="含企业/年份双键及固定角色列的获准面板；自动执行缺失与迭代单例剔除。",
            variable_roles=dict(exposure="ln数字化转型", outcome="TFP_LP"),
            units_rule="严格校验别名与角色身份；单位/变量变化不得混用旧规格。",
            key_assumptions=["平行/无未观测时变混杂仅作背景讨论，不自动成立", "仅支持企业键聚类"],
            stop_conditions=["附加行筛选", "非企业聚类", "别名冲突", "单向 FE"],
            unsupported_inferences=["严格因果识别", "显著性筛选或选择性汇报"],
            source_refs=[],
            lean_status="未证明",
            evidence_level="conditional_association",
            active=True,
            created_at=now(),
        )
        created.append(s.append(rc.METHOD_NOTE_KIND, body, stream=nid)["body"])
    return created


def create_or_revise_method_note(s, project_id, body, *, note_id=None):
    require(s.actor.kind == "owner", "仅研究空间所有者可修订方法说明卡", 403)
    require(s.latest(rc.PROJECT_KIND, project_id) is not None, "未找到研究项目", 404)
    prev = s.latest(rc.METHOD_NOTE_KIND, note_id) if note_id else None
    if note_id:
        require(prev is not None and prev["body"].get("project_id") == project_id, "未找到方法说明卡", 404)
        exp_v = (body or {}).get("expected_version")
        if exp_v is not None:
            require(prev["version"] == int(exp_v), "方法说明卡版本已变化，请刷新后再修订", 409)
    base = dict(prev["body"]) if prev else dict(
        schema="method_note.v1",
        id=str(uuid.uuid4()),
        project_id=project_id,
        method_kind=str((body or {}).get("method_kind") or "sen"),
        executable_method_id=(body or {}).get("executable_method_id"),
        executable_version=str((body or {}).get("executable_version") or "draft"),
        skill_commit=(body or {}).get("skill_commit"),
        lean_status="未证明",
        evidence_level="candidate_note",
        active=True,
        source_refs=[],
        created_at=now(),
    )
    require(base["method_kind"] in ("twfe", "sen"), "方法类型须为 twfe 或 sen")
    for k in ("name", "purpose", "data_requirements", "units_rule", "evidence_level"):
        if k in (body or {}):
            base[k] = str(body[k])[:400]
    for k in ("key_assumptions", "stop_conditions", "unsupported_inferences", "source_refs"):
        if k in (body or {}) and isinstance(body[k], list):
            base[k] = [str(x)[:200] for x in body[k][:20]]
    if "lean_status" in (body or {}):
        # Never allow falsely marking unverified proof as proven without verified proof ref!
        req_ls = str(body["lean_status"])
        base["lean_status"] = "未证明" if req_ls != "未证明" and not (body or {}).get("lean_proof_ref") else req_ls
    if "from_round_id" in (body or {}):
        base["derived_from_round_id"] = str(body["from_round_id"])
    base["updated_at"] = now()
    nid = base["id"]
    rec = s.append(rc.METHOD_NOTE_KIND, base, stream=nid, previous=prev["id"] if prev else None)
    return dict(id=nid, version=rec["version"], method_note=rec["body"])


def compare_method_notes(s, project_id, left_id, right_id):
    lh = s.latest(rc.METHOD_NOTE_KIND, left_id)
    rh = s.latest(rc.METHOD_NOTE_KIND, right_id)
    require(lh and lh["body"].get("project_id") == project_id and rh and rh["body"].get("project_id") == project_id,
            "未找到待对比的方法说明卡", 404)
    lb, rb = lh["body"], rh["body"]
    fields = ("name", "method_kind", "executable_version", "purpose", "data_requirements",
              "units_rule", "key_assumptions", "stop_conditions", "unsupported_inferences", "source_refs", "lean_status")
    diffs = {f: {"left": lb.get(f), "right": rb.get(f)} for f in fields if lb.get(f) != rb.get(f)}
    return dict(left_id=left_id, right_id=right_id, left_version=lh["version"], right_version=rh["version"], diffs=diffs)


def create_memory(s, project_id, body):
    require(s.actor.kind == "owner", "仅研究空间所有者可保存研究记忆", 403)
    require(s.latest(rc.PROJECT_KIND, project_id) is not None, "未找到研究项目", 404)
    mtype = str((body or {}).get("memory_type") or "").strip()
    require(mtype in rc.MEMORY_TYPES, "记忆类型须为 verified_fact/researcher_decision/failure_lesson/candidate_explanation")
    prop = str((body or {}).get("proposition") or "").strip()
    require(0 < len(prop) <= 500, "记忆命题须为 1–500 字")
    src_id = str((body or {}).get("source_ref_id") or "").strip()
    require(bool(src_id), "记忆必须关联具体来源 ID")
    mid = str(uuid.uuid4())
    mb = dict(
        schema="memory.v1",
        id=mid,
        project_id=project_id,
        memory_type=mtype,
        memory_type_label=rc.MEMORY_TYPES[mtype],
        proposition=prop,
        source_ref_id=src_id,
        source_version=int((body or {}).get("source_version") or 1),
        evidence_field=str((body or {}).get("evidence_field") or "manual_note")[:80],
        author=str((body or {}).get("author") or "owner")[:40],
        verification_level=("verified" if mtype == "verified_fact" else "diagnostic" if mtype == "failure_lesson" else "unverified"),
        applicability=str((body or {}).get("applicability") or "仅当前研究项目")[:200],
        supersedes_id=None,
        status="active",
        deactivation_reason=None,
        created_at=now(),
    )
    rec = s.append(rc.MEMORY_KIND, mb, stream=mid)
    return dict(id=mid, version=rec["version"], memory=rec["body"])


def revise_memory(s, project_id, mem_id, body):
    cur = s.latest(rc.MEMORY_KIND, mem_id)
    require(cur is not None and cur["body"].get("project_id") == project_id, "未找到该项目下的记忆", 404)
    exp_v = (body or {}).get("expected_version")
    if exp_v is not None:
        require(cur["version"] == int(exp_v), "记忆版本已变化，请刷新后再修订", 409)
    b = dict(cur["body"])
    if "proposition" in (body or {}):
        p = str(body["proposition"]).strip()
        require(0 < len(p) <= 500, "记忆命题须为 1–500 字")
        b["proposition"] = p
    if "applicability" in (body or {}):
        b["applicability"] = str(body["applicability"])[:200]
    if "memory_type" in (body or {}):
        mt = str(body["memory_type"])
        require(mt in rc.MEMORY_TYPES, "不支持的记忆类型")
        # Candidate explanations CANNOT silently auto-promote without explicit verified evidence_field & source!
        if cur["body"]["memory_type"] == "candidate_explanation" and mt == "verified_fact":
            require(bool((body or {}).get("verified_source_ref_id")), "候选解释升格为已核验事实须提供新的核验来源引用", 422)
            b["source_ref_id"] = str(body["verified_source_ref_id"])
            b["verification_level"] = "verified"
        b["memory_type"] = mt
        b["memory_type_label"] = rc.MEMORY_TYPES[mt]
    b["supersedes_id"] = cur["id"]
    b["updated_at"] = now()
    rec = s.append(rc.MEMORY_KIND, b, stream=mem_id, previous=cur["id"])
    return dict(id=mem_id, version=rec["version"], memory=rec["body"])


def deactivate_memory(s, project_id, mem_id, body):
    cur = s.latest(rc.MEMORY_KIND, mem_id)
    require(cur is not None and cur["body"].get("project_id") == project_id, "未找到该项目下的记忆", 404)
    reason = str((body or {}).get("reason") or "研究者停用").strip()[:200]
    b = dict(cur["body"], status="inactive", deactivation_reason=reason, updated_at=now())
    rec = s.append(rc.MEMORY_KIND, b, stream=mem_id, previous=cur["id"])
    return dict(id=mem_id, version=rec["version"], memory=rec["body"])


def auto_record_round_memories(s, project_id, round_body, r3_report_sha):
    """Persist verified empirical facts or diagnostic failure lessons strictly tied to immutable round evidence."""
    summ = (round_body or {}).get("summary") or {}
    rid = round_body["id"]
    existing_src = {m["body"].get("source_ref_id") for m in _project_items(s, rc.MEMORY_KIND, project_id)}
    if rid in existing_src:
        return []
    out = []
    if summ.get("reportable") and summ.get("main_status") == "verified":
        mk = summ.get("method_kind")
        smp = summ.get("sample") or {}
        if mk == "sen":
            prop = f"R{round_body.get('round_no')} 受控 Sen 斜率 = {summ.get('sen_slope')}（有效 {smp.get('valid_obs')} 行，{smp.get('pairs')} 对；无置信区间）。"
            field = "sen_slope"
        else:
            core = summ.get("core") or {}
            prop = f"R{round_body.get('round_no')} TWFE 核心系数 β = {core.get('b')}（p={core.get('p')}，{summ.get('significance')}，N={smp.get('N')}/G={smp.get('G')}）。"
            field = "core.b"
        out.append(create_memory(s, project_id, dict(
            memory_type="verified_fact",
            proposition=prop,
            source_ref_id=rid,
            source_version=1,
            evidence_field=field,
            author="r4_coordinator",
            applicability=f"关联不可变报告摘要 {str(r3_report_sha or '')[:12]}",
        ))["memory"])
    elif round_body.get("phase") in ("failed", "quarantined", "needs_reconcile", "stopped_drift"):
        prop = f"R{round_body.get('round_no')} 终态 {round_body.get('phase')}：{summ.get('headline_reason') or round_body.get('terminal_reason') or '异常待核查'}（仅作诊断）。"
        out.append(create_memory(s, project_id, dict(
            memory_type="failure_lesson",
            proposition=prop[:500],
            source_ref_id=rid,
            source_version=1,
            evidence_field="terminal_reason",
            author="r4_coordinator",
            applicability="仅作诊断经验，不生成成功结论",
        ))["memory"])
    return out


def import_r3_task(ledger, s, project_id, r3_task_id):
    """Read-only, idempotent, zero-recompute import of an existing R3 task/report into an R4 project."""
    require(s.actor.kind == "owner", "仅研究空间所有者可关联旧 R3 成果", 403)
    require(s.latest(rc.PROJECT_KIND, project_id) is not None, "未找到研究项目", 404)
    t_rec = s.latest(r3c.TASK_KIND, r3_task_id)
    require(t_rec is not None, "未找到或无权访问指定 R3 任务", 404)
    tb = r3c.redact_task_for_default_api(t_rec["body"])
    pl = s.latest(r3c.PLAN_KIND, tb["plan_id"])["body"]
    rep = s.latest(r3c.REPORT_KIND, tb["report_id"])["body"] if tb.get("report_id") else None

    # Idempotent check: already linked (even if previously detached, re-attach cleanly without duplicate!)
    for h in _project_items(s, rc.ROUND_KIND, project_id):
        if h["body"].get("r3_task_id") == r3_task_id:
            if h["body"].get("detached"):
                updated = dict(h["body"], detached=False, updated_at=now())
                rec = s.append(rc.ROUND_KIND, updated, stream=h["stream"], previous=h["id"])
                return dict(round_id=h["stream"], r3_task_id=r3_task_id, replay=True, reattached=True,
                            report_sha256=(rep or {}).get("report_sha256"), round=rec["body"])
            return dict(round_id=h["stream"], r3_task_id=r3_task_id, replay=True, reattached=False,
                        report_sha256=(rep or {}).get("report_sha256"), round=h["body"])

    # Determine next round_no in project
    existing_nos = [h["body"].get("round_no") or 0 for h in _project_items(s, rc.ROUND_KIND, project_id)]
    next_no = max(existing_nos, default=0) + 1
    rid = str(uuid.uuid4())
    card = pl.get("summary_card") or {}
    summ = dict(tb.get("summary") or {})
    summ["snapshot_version"] = card.get("snapshot_version")
    summ["dataset_name"] = card.get("dataset_name")

    # Store reference.v1 pointing to immutable R3 report digest (ZERO edits to R3!)
    ref_id = str(uuid.uuid4())
    s.append(rc.REFERENCE_KIND, dict(
        schema="reference.v1",
        id=ref_id,
        project_id=project_id,
        role="r3_report",
        title=f"R3 成果 · {pl['goal']['raw_goal'][:40]}",
        origin=f"r3:{r3_task_id}",
        r3_task_id=r3_task_id,
        r3_plan_id=tb["plan_id"],
        r3_report_id=tb.get("report_id"),
        snapshot_id=card.get("snapshot_id"),
        content_sha256=(rep or {}).get("report_sha256") or digest(tb),
        page=1,
        paragraph=1,
        excerpt=f"只读关联：{card.get('dataset_name')} V{card.get('snapshot_version')} · {pl.get('method_kind')}",
        extractor="r4_r3_import.v1",
        limitations=[],
        security_flags=[],
        inert_source_only=False,
        visibility="project",
        active=True,
        created_at=now(),
    ), stream=ref_id)

    plan_id = str(uuid.uuid4())
    s.append(rc.ROUND_PLAN_KIND, dict(
        schema="round_plan.v1",
        id=plan_id,
        project_id=project_id,
        origin="imported_r3",
        raw_goal=pl["goal"]["raw_goal"],
        method_kind=pl["method_kind"],
        r3_request=pl.get("r2_request"),
        r3_expected=pl.get("expected"),
        r3_summary_card=card,
        r3_goal=pl.get("goal"),
        identification_boundary=card.get("identification_boundary"),
        created_at=now(),
    ), stream=plan_id)

    round_body = dict(
        schema="round.v1",
        id=rid,
        project_id=project_id,
        round_no=next_no,
        origin="imported_r3",
        parent_round_id=None,
        plan_id=plan_id,
        r3_task_id=r3_task_id,
        r2_run_id=tb.get("r2_run_id"),
        goal=pl["goal"]["raw_goal"],
        phase=tb["phase"],
        paused=bool(tb.get("paused")),
        terminal_reason=tb.get("terminal_reason"),
        summary=summ,
        r3_report_id=tb.get("report_id"),
        r3_report_sha256=(rep or {}).get("report_sha256"),
        imported_ref_id=ref_id,
        nodes={},
        budget=tb.get("budget") or {},
        detached=False,
        created_at=now(),
        updated_at=now(),
    )
    rec = s.append(rc.ROUND_KIND, round_body, stream=rid)
    auto_record_round_memories(s, project_id, round_body, (rep or {}).get("report_sha256"))
    return dict(round_id=rid, r3_task_id=r3_task_id, replay=False, report_sha256=(rep or {}).get("report_sha256"), round=rec["body"])


def detach_imported_r3(s, project_id, round_id):
    """Reversible detach of an imported R3 link (NEVER modifies original R3 record)."""
    h = s.latest(rc.ROUND_KIND, round_id)
    require(h is not None and h["body"].get("project_id") == project_id, "未找到该项目下的轮次", 404)
    require(h["body"].get("origin") == "imported_r3", "仅支持撤回只读关联的历史 R3 成果")
    updated = dict(h["body"], detached=True, updated_at=now())
    rec = s.append(rc.ROUND_KIND, updated, stream=round_id, previous=h["id"])
    return dict(round_id=round_id, detached=True, round=rec["body"])


def reverse_lookup(s, target_type, target_id, *, project_id=None):
    """Trace which projects, rounds, memories, and claims reference a snapshot, method, reference, or memory."""
    require(s.actor.kind == "owner", "仅研究空间所有者可执行反向查询", 403)
    rounds_hit = []
    memories_hit = []
    methods_hit = []
    for h in s.heads(rc.ROUND_KIND):
        rb = h["body"]
        if rb.get("detached"):
            continue
        if project_id and rb.get("project_id") != project_id:
            continue
        pl = s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"])["body"] if rb.get("plan_id") and s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"]) else {}
        card = pl.get("r3_summary_card") or {}
        matched = False
        if target_type == "dataset_snapshot" and card.get("snapshot_id") == target_id:
            matched = True
        elif target_type in ("method_note", "method"):
            if (pl.get("frozen_method_note") or {}).get("id") == target_id or (pl.get("r3_request") or {}).get("method") == target_id:
                matched = True
            elif pl.get("method_kind") == target_id:
                matched = True
        elif target_type == "reference":
            ref_ids = {r.get("id") for r in (pl.get("frozen_refs") or [])}
            if target_id in ref_ids or rb.get("imported_ref_id") == target_id:
                matched = True
        elif target_type == "memory":
            mem_ids = {m.get("id") for m in (pl.get("frozen_memories") or [])}
            if target_id in mem_ids:
                matched = True
        elif target_type == "r3_task" and rb.get("r3_task_id") == target_id:
            matched = True
        if matched:
            rounds_hit.append(dict(
                project_id=rb["project_id"],
                round_id=rb["id"],
                round_no=rb.get("round_no"),
                phase=rb.get("phase"),
                goal=rb.get("goal") or pl.get("raw_goal"),
                method_kind=pl.get("method_kind"),
                snapshot_id=card.get("snapshot_id"),
                snapshot_version=card.get("snapshot_version"),
                r3_report_sha256=rb.get("r3_report_sha256"),
            ))
    for m in s.heads(rc.MEMORY_KIND):
        mb = m["body"]
        if project_id and mb.get("project_id") != project_id:
            continue
        if mb.get("source_ref_id") == target_id:
            memories_hit.append(dict(id=mb["id"], project_id=mb["project_id"], memory_type=mb["memory_type"],
                                     proposition=mb["proposition"], status=mb["status"]))
    for mn in s.heads(rc.METHOD_NOTE_KIND):
        nb = mn["body"]
        if project_id and nb.get("project_id") != project_id:
            continue
        if target_id in (nb.get("source_refs") or []) or nb.get("executable_method_id") == target_id:
            methods_hit.append(dict(id=nb["id"], project_id=nb["project_id"], name=nb["name"], method_kind=nb["method_kind"]))
    return dict(target_type=target_type, target_id=target_id, rounds=rounds_hit, memories=memories_hit, method_notes=methods_hit)


def retrieve_project_context(ledger, s, project_id, query, *, explicit_parent_round_id=None):
    """Permission-first local deterministic context retrieval (NEVER ranks by p-value, sign, or model preference!)."""
    require(s.actor.kind == "owner", "仅研究空间所有者可检索项目上下文", 403)
    require(s.latest(rc.PROJECT_KIND, project_id) is not None, "未找到研究项目", 404)
    q = str(query or "").strip().lower()
    tokens = [t for t in q.replace("，", " ").replace("。", " ").replace("、", " ").split() if t]

    selected_refs = []
    rejected = []
    # Strictly scan ONLY current project's references!
    for h in _project_items(s, rc.REFERENCE_KIND, project_id):
        rb = h["body"]
        if not rb.get("active", True):
            rejected.append(dict(id=rb["id"], kind="reference", reason="inactive_reference"))
            continue
        if rb.get("role") in ("literature", "theory"):
            hits = r4_pdf.search_pages(rb.get("pages") or [], query) if rb.get("pages") else []
            hay = f"{rb.get('title', '')} {rb.get('excerpt', '')}".lower()
            kw_score = sum(1 for t in tokens if t in hay)
            if hits or kw_score > 0 or rb.get("role") in ("literature", "theory"):
                best_hit = hits[0] if hits else None
                selected_refs.append(dict(
                    id=rb["id"],
                    version=h["version"],
                    role=rb["role"],
                    title=rb["title"],
                    content_sha256=rb["content_sha256"],
                    page=(best_hit["page"] if best_hit else rb.get("page", 1)),
                    paragraph=(best_hit["paragraph"] if best_hit else rb.get("paragraph", 1)),
                    excerpt=(best_hit["excerpt"] if best_hit else rb.get("excerpt", ""))[:600],
                    extractor=(best_hit["extractor"] if best_hit else rb.get("extractor")),
                    inert_source_only=bool(rb.get("inert_source_only")),
                    reason="命中页码/关键词" if hits else ("项目内绑定依据" if kw_score == 0 else "关键词匹配"),
                    score=(best_hit["score"] if best_hit else 0) + kw_score,
                ))

    selected_memories = []
    for h in _project_items(s, rc.MEMORY_KIND, project_id):
        mb = h["body"]
        if mb.get("status") != "active":
            rejected.append(dict(id=mb["id"], kind="memory", reason="inactive_memory"))
            continue
        selected_memories.append(dict(
            id=mb["id"],
            version=h["version"],
            memory_type=mb["memory_type"],
            proposition=mb["proposition"],
            source_ref_id=mb["source_ref_id"],
            evidence_field=mb["evidence_field"],
            verification_level=mb["verification_level"],
            reason="项目内有效记忆",
        ))

    # Candidate parent rounds (ONLY inside this project, non-detached!)
    round_cands = []
    for h in _project_items(s, rc.ROUND_KIND, project_id):
        rb = h["body"]
        if rb.get("detached"):
            rejected.append(dict(id=rb["id"], kind="round", reason="detached_round"))
            continue
        pl = s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"])["body"] if rb.get("plan_id") and s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"]) else {}
        card = pl.get("r3_summary_card") or {}
        summ = rb.get("summary") or {}
        round_cands.append(dict(
            round_id=rb["id"],
            round_no=rb.get("round_no"),
            phase=rb.get("phase"),
            reportable=bool(summ.get("reportable")),
            main_status=summ.get("main_status"),
            method_kind=pl.get("method_kind") or summ.get("method_kind"),
            outcome=card.get("outcome_source"),
            exposure=card.get("exposure_source"),
            sample_filter=card.get("sample_filter") or "",
            dataset_name=card.get("dataset_name"),
            snapshot_id=card.get("snapshot_id"),
            snapshot_version=card.get("snapshot_version"),
            goal=pl.get("raw_goal") or rb.get("goal") or "",
            r3_task_id=rb.get("r3_task_id"),
        ))
    # Sort deterministically by round_no descending (NEVER by p-value, sign, or significance!)
    round_cands.sort(key=lambda x: x["round_no"] or 0, reverse=True)

    # Check authorized compute sources (permission-first: unauthorized existence NOT leaked!)
    auth_sources = r_assets.list_authorized_sources(ledger, s)
    eligible = [
        dict(
            dataset_name=src["dataset_name"],
            snapshot_id=src["snapshot_id"],
            version=src["version"],
            grant_id=src["grant_id"],
            allowed_columns=src["allowed_columns"],
            key_fields=src["key_fields"],
            expires_at=src["expires_at"],
        )
        for src in auth_sources if src.get("eligible")
    ]

    selected_parent = None
    if explicit_parent_round_id:
        selected_parent = next((c for c in round_cands if c["round_id"] == explicit_parent_round_id), None)
        require(selected_parent is not None, "指定的父轮次不在当前项目内或已撤回", 404)

    ctx_body = dict(
        schema="context.v1",
        project_id=project_id,
        query=query,
        selected_parent=selected_parent,
        selected_references=sorted(selected_refs, key=lambda x: (-x["score"], x["title"], x["page"])),
        selected_memories=selected_memories,
        authorized_sources=eligible,
        round_candidates=round_cands,
        rejected=rejected,
        manifest_digest=digest({
            "project_id": project_id,
            "refs": [(r["id"], r["version"], r["content_sha256"]) for r in selected_refs],
            "mems": [(m["id"], m["version"], m["memory_type"]) for m in selected_memories],
            "parent": selected_parent["round_id"] if selected_parent else None,
        }),
        retrieved_at=now(),
    )
    return ctx_body
