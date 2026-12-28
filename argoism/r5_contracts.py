"""R5 contracts, immutable record kinds, real-public-A0 fail-closed admission policy, and scoped delegates."""
import hashlib
from pathlib import Path
import re
import secrets

from argoism.core import Problem, digest, now, sha
from argoism import r4_contracts as r4c, research_panel as panel
from argoism.study_service import require

HERE = Path(__file__).parent

PILOT_KIND = "r5_pilot_v1"
ADMISSION_KIND = "r5_admission_v1"
PILOT_PLAN_KIND = "r5_pilot_plan_v1"
PILOT_RUN_KIND = "r5_pilot_run_v1"
PILOT_EVENT_KIND = "r5_pilot_event_v1"
PILOT_ATTEMPT_KIND = "r5_attempt_v1"
PILOT_DELEGATE_KIND = "r5_delegate_v1"

PARENT_PLAN_LABEL = "SPEC-01 / CAND-01 / D02"
PARENT_LEDGER_SHA256 = panel.PARENT
CHILD_ID = "SPEC-01/TFP_LP-PILOT"
ALLOWED_13 = list(panel.FIELDS)  # Exact case-sensitive 13 columns: code, year, TFP_LP, ln数字化转型, 9 controls
MODEL_COLS_11 = ALLOWED_13[2:]
ESTIMAND_COLS_10 = ALLOWED_13[3:]
FORBIDDEN_MODEL_TOKENS = {"hq", "soe"}
PLACEHOLDER_TOKENS = {
    "tbd", "todo", "xxx", "n/a", "na", "none", "null", "unknown", "placeholder",
    "example", "sample", "test", "待填", "待定", "占位", "未知", "示例", "测试占位",
}

MAX_PILOT_SECONDS = 7200  # 2-hour max local pilot lifetime
DEFAULT_PILOT_ENGINE_SECONDS = 120
DEFAULT_PILOT_MAX_UPLOAD_BYTES = 16 * 1024 * 1024

STATUS_LADDER = (
    "method_registered",
    "permitted",
    "imported",
    "frozen",
    "executed",
    "numerically_verified",
    "disclosure_authorized",
    "human_accepted",
)

TERMINAL_PHASES = {
    "complete",
    "complete_with_warnings",
    "failed",
    "quarantined",
    "cancelled",
    "revoked",
    "expired",
    "needs_reconcile",
    "stopped_drift",
}


def ref_do_path() -> Path:
    return HERE / "r5_reference_twfe.do"


def ref_do_source() -> str:
    return ref_do_path().read_text(encoding="utf-8")


def code_digest() -> str:
    """Digest all R5 implementation files + adapted independent Stata reference do-file."""
    items = {p.name: sha(p.read_bytes()) for p in sorted(HERE.glob("r5_*.py"))}
    rd = ref_do_path()
    if rd.is_file():
        items[rd.name] = sha(rd.read_bytes())
    return digest(items)


def instance_root_sha(ledger) -> str:
    return sha(str(Path(ledger.root).resolve()).encode("utf-8"))


_ASCII_PLACEHOLDERS = (
    "tbd", "todo", "xxx", "n/a", "na", "none", "null", "unknown",
    "placeholder", "example", "sample", "test",
)
_CJK_PLACEHOLDERS = ("待填", "待定", "占位", "未知", "示例", "测试占位")
_ASCII_PLACEHOLDER_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:" + "|".join(re.escape(t) for t in _ASCII_PLACEHOLDERS) + r")(?:$|[^a-z0-9])",
    re.IGNORECASE,
)


def strict_bool(val, label: str, *, default=None):
    """Accept ONLY true JSON booleans (rejects strings like 'false', ints like 0/1, etc.)."""
    if val is None and default is not None:
        return default
    if not isinstance(val, bool):
        raise Problem(422, "INVALID_BOOLEAN", f"{label} 必须为严格的布尔值 true/false（拒绝字符串或数字）")
    return val


def _is_placeholder(val: str) -> bool:
    s = str(val or "").strip()
    if len(s) < 4:
        return True
    low = s.lower()
    if any(tok in s for tok in _CJK_PLACEHOLDERS):
        return True
    return bool(_ASCII_PLACEHOLDER_RE.search(low))


def validate_source_verification(src_ver):
    """Strictly verify Owner source confirmation for real public non-sensitive A0 admission."""
    require(isinstance(src_ver, dict), "真实公开 A0 准入缺少来源核实声明 (source_verification)", 422)
    source_name = str(src_ver.get("source_name") or "").strip()
    license_basis = str(src_ver.get("license_basis") or "").strip()
    origin_ref = str(src_ver.get("origin_ref") or "").strip()
    require(not _is_placeholder(source_name), "来源名称为空或为占位符，请填写经本机核实的真实公开来源名称", 422)
    require(not _is_placeholder(license_basis), "使用权依据为空或为占位符，请填写明确的许可/公开使用依据", 422)
    require(not _is_placeholder(origin_ref), "来源定位为空或为占位符，请填写可核对的出处/引用标识", 422)
    require(src_ver.get("non_sensitive_confirmed") is True, "必须明确确认数据属于公开非敏感 A0 范围", 422)
    require(src_ver.get("owner_verified_locally") is True, "必须由本机 Owner 确认已完成来源与文件身份核实", 422)
    return dict(
        source_name=source_name[:200],
        license_basis=license_basis[:300],
        origin_ref=origin_ref[:300],
        non_sensitive_confirmed=True,
        owner_verified_locally=True,
        note=str(src_ver.get("note") or "")[:400],
    )


def _latest_admission(sql, owner_id: str, admission_id: str):
    row = sql.execute(
        """SELECT id, body FROM mixed_records e
           WHERE owner_id=? AND kind=? AND stream=?
           AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)""",
        (owner_id, ADMISSION_KIND, admission_id),
    ).fetchone()
    if not row:
        return None
    import json
    return dict(id=row[0], body=json.loads(row[1]))


def real_admission_policy_check(
    ledger,
    sql,
    owner_id: str,
    dataset: dict,
    manifest,
    *,
    snapshot_id: str,
    manifest_hash: str,
    admission_id: str | None = None,
    required_action: str = "compute",
    allow_test_only_policy: bool = False,
):
    """Fail-closed real-public-A0 admission policy shared across R2 discovery, materialize, plan, exec & publish.

    - Both synthetic=True  -> allowed under standard synthetic A0 rules (evidence_origin='synthetic').
    - Mismatched flags     -> ALWAYS rejected (403).
    - Both synthetic=False -> DEFAULT CLOSED unless a live, non-expired, non-revoked, post-restore-fresh
                              r5_admission_v1 strictly matches this exact instance, owner, dataset, snapshot,
                              manifest_hash, file_sha256, dictionary_hash, 13-col scope, and source verification!
    """
    ds = dataset if isinstance(dataset, dict) else dict(dataset)
    ds_syn = bool(ds.get("synthetic"))
    mf_syn = bool(manifest.synthetic)
    if ds_syn != mf_syn:
        raise Problem(403, "SYNTHETIC_CLASSIFICATION_MISMATCH", "数据集与快照的 synthetic 分类标记不一致，拒绝访问")
    if ds_syn and mf_syn:
        if ds.get("access_tier") != "A0":
            raise Problem(403, "ACCESS_TIER_DENIED", "当前仅开放 A0 级数据资产")
        return dict(allowed=True, evidence_origin="synthetic", admission_id=None, batch_kind="synthetic_practice")

    # Real public non-sensitive A0 path — strictly fail closed!
    if ds.get("access_tier") != "A0":
        raise Problem(403, "REAL_ACCESS_TIER_DENIED", "仅允许公开非敏感 A0 真实数据定向准入（A1–A3 已禁用）")
    if ds.get("data_layer") != "D1" or ds.get("asset_type") != "csv" or len(manifest.files) != 1:
        raise Problem(403, "REAL_FORMAT_DENIED", "真实定向准入仅支持 D1 单文件 CSV 面板")
    if not admission_id:
        raise Problem(403, "REAL_ADMISSION_REQUIRED", "未获批的真实 A0 数据默认拒绝；请先在 SPEC-01/TFP_LP-PILOT 子试验完成本机来源核实与定向准入")

    rec = _latest_admission(sql, owner_id, str(admission_id))
    if not rec:
        raise Problem(403, "REAL_ADMISSION_MISSING", "未找到对应的真实公开 A0 定向准入记录")
    adm = rec["body"]
    if adm.get("policy_test_only") and not allow_test_only_policy:
        raise Problem(403, "TEST_ADMISSION_FORBIDDEN", "测试策略准入记录不得用于生产请求")
    if adm.get("revoked_at"):
        raise Problem(403, "REAL_ADMISSION_REVOKED", "该真实公开 A0 准入批次已撤销")
    if adm.get("expires_at", "") <= now():
        raise Problem(403, "REAL_ADMISSION_EXPIRED", "该真实公开 A0 准入批次已过期")
    if adm.get("batch_kind") != "real_public_a0" or adm.get("child_id") != CHILD_ID:
        raise Problem(403, "REAL_ADMISSION_SCOPE_MISMATCH", "准入记录批次类型或子试验 ID 不匹配")
    if adm.get("owner_id") != owner_id:
        raise Problem(403, "REAL_ADMISSION_INSTANCE_MISMATCH", "准入记录主体与当前研究空间不一致")
    if ledger is None:
        raise Problem(403, "REAL_INSTANCE_CONTEXT_REQUIRED", "真实公开 A0 校验缺少实例上下文，默认拒绝")
    if adm.get("instance_root_sha256") != instance_root_sha(ledger):
        raise Problem(403, "REAL_ADMISSION_INSTANCE_MISMATCH", "准入记录实例与当前研究空间不一致（禁止跨实例继承）")
    if adm.get("destination") != "local":
        raise Problem(403, "REAL_DESTINATION_DENIED", "真实定向准入仅限本机 (local) 目的地")

    # Enforce post-restore non-inheritance of execution rights!
    ok_rest, rest_msg = r4c.require_post_restore_grant(ledger, adm.get("created_at"))
    if not ok_rest:
        raise Problem(403, "REGRANT_REQUIRED_AFTER_RESTORE", rest_msg)

    # Exact batch identity checks (snapshot, dataset, manifest, file sha256, dictionary hash, 13 cols)
    file_sha = manifest.files[0].sha256
    if adm.get("dataset_id") != ds.get("id") or adm.get("snapshot_id") != snapshot_id:
        raise Problem(403, "REAL_SNAPSHOT_MISMATCH", "真实准入记录与目标数据集/快照不一致")
    if adm.get("manifest_hash") != manifest_hash or adm.get("file_sha256") != file_sha:
        raise Problem(403, "REAL_FILE_DRIFT", "真实快照清单或文件 SHA-256 与批准准入记录不一致")
    if adm.get("dictionary_hash") != manifest.dictionary_hash:
        raise Problem(403, "REAL_DICT_DRIFT", "真实快照数据字典已变化，需重新准入")
    if list(adm.get("allowed_columns") or []) != ALLOWED_13:
        raise Problem(403, "REAL_COLUMNS_MISMATCH", "真实定向准入仅允许完整 13 个固定研究字段")
    validate_source_verification(adm.get("source_verification"))

    if required_action == "import" and not adm.get("allow_import"):
        raise Problem(403, "REAL_IMPORT_DENIED", "该准入未授予导入权限")
    if required_action == "compute" and not adm.get("allow_compute"):
        raise Problem(403, "REAL_COMPUTE_DENIED", "该准入未授予本机计算权限")
    if required_action == "owner_display" and not adm.get("allow_owner_display"):
        raise Problem(403, "REAL_DISPLAY_DENIED", "该准入未授予本机汇总展示权限")
    if required_action == "delegate_summary" and not adm.get("allow_delegate_summary"):
        raise Problem(403, "REAL_DELEGATE_DISCLOSURE_DENIED", "该准入未授予受托客户端汇总披露权限")

    return dict(
        allowed=True,
        evidence_origin="synthetic_policy_test" if adm.get("policy_test_only") else "real_public_a0",
        admission_id=adm["id"],
        batch_kind="real_public_a0",
        source_verification=adm["source_verification"],
    )


def append_event(s, run_id: str, verb: str, node: str, note: str, *, payload=None):
    latest = s.latest(PILOT_EVENT_KIND, run_id)
    seq = (latest["version"] + 1) if latest else 1
    ev = dict(seq=seq, run_id=run_id, verb=verb, node=node, at=now(), note=str(note)[:300])
    if payload is not None:
        ev["payload"] = payload
    s.append(PILOT_EVENT_KIND, ev, stream=run_id, previous=latest["id"] if latest else None)
    return ev


def list_events(sql, owner_id: str, run_id: str, after: int = 0):
    import json
    rows = sql.execute(
        """SELECT body FROM mixed_records
           WHERE owner_id=? AND kind=? AND stream=? AND version>?
           ORDER BY version ASC""",
        (owner_id, PILOT_EVENT_KIND, run_id, max(0, int(after or 0))),
    ).fetchall()
    return [json.loads(r[0]) for r in rows]


def _token_hash(tok: str) -> str:
    return hashlib.sha256(tok.encode("utf-8")).hexdigest()


def issue_r5_delegate(
    s,
    project_id: str,
    pilot_run_id: str,
    *,
    allowed_actions=None,
    allow_summary_disclosure: bool = False,
    expires_at: str,
    label: str = "R5 Restricted Delegate",
):
    raw_tok = "r5d_" + secrets.token_urlsafe(32)
    dlg_id = secrets.token_hex(12)
    allow_summary_disclosure = strict_bool(allow_summary_disclosure, "allow_summary_disclosure")
    acts = list(dict.fromkeys(allowed_actions or ["discover", "plan", "execute", "status"]))
    valid_acts = {"discover", "plan", "execute", "status", "summary"}
    require(set(acts) <= valid_acts, "包含不支持的 R5 委托动作")
    if "summary" in acts and not allow_summary_disclosure:
        acts = [a for a in acts if a != "summary"]
    body = dict(
        schema="r5_delegate.v1",
        id=dlg_id,
        owner_id=s.owner,
        project_id=project_id,
        pilot_run_id=pilot_run_id,
        token_sha256=_token_hash(raw_tok),
        allowed_actions=acts,
        allow_summary_disclosure=bool(allow_summary_disclosure),
        expires_at=expires_at,
        revoked_at=None,
        label=str(label)[:80],
        created_at=now(),
    )
    s.append(PILOT_DELEGATE_KIND, body, stream=dlg_id)
    return dict(delegate_id=dlg_id, delegate_token=raw_tok, expires_at=expires_at,
                allowed_actions=acts, allow_summary_disclosure=bool(allow_summary_disclosure))


def revoke_r5_delegate(s, pilot_run_id: str, dlg_id: str):
    rec = s.latest(PILOT_DELEGATE_KIND, dlg_id)
    require(rec is not None and rec["body"].get("pilot_run_id") == pilot_run_id, "未找到该 R5 委托", 404)
    if rec["body"].get("revoked_at"):
        return rec
    upd = dict(rec["body"], revoked_at=now())
    return s.append(PILOT_DELEGATE_KIND, upd, stream=dlg_id, previous=rec["id"])


def resolve_r5_delegate(sql, authorization: str | None, pilot_run_id: str | None, action: str):
    """Validate narrow R5 delegate bearer token strictly isolated from Owner/V2/R3/R4 tokens."""
    if not authorization or not authorization.startswith("Bearer "):
        raise Problem(401, "DELEGATE_AUTH_REQUIRED", "缺少 R5 专属受托令牌")
    tok = authorization[7:].strip()
    if not tok.startswith("r5d_"):
        raise Problem(403, "WRONG_TOKEN_SCOPE", "仅允许使用 R5 专属委托令牌 (r5d_...)")
    th = _token_hash(tok)
    import json
    rows = sql.execute(
        """SELECT id, body FROM mixed_records e
           WHERE kind=? AND json_extract(body,'$.token_sha256')=?
           AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)""",
        (PILOT_DELEGATE_KIND, th),
    ).fetchall()
    if not rows:
        raise Problem(401, "DELEGATE_INVALID", "R5 委托令牌无效")
    body = json.loads(rows[0][1])
    if body.get("revoked_at"):
        raise Problem(403, "DELEGATE_REVOKED", "R5 委托令牌已撤销")
    if body.get("expires_at", "") <= now():
        raise Problem(403, "DELEGATE_EXPIRED", "R5 委托令牌已过期")
    if pilot_run_id and body.get("pilot_run_id") != pilot_run_id:
        raise Problem(403, "DELEGATE_CROSS_RUN", "受托令牌无权访问其他试验运行")
    if action == "summary" and not body.get("allow_summary_disclosure"):
        raise Problem(403, "DISCLOSURE_DENIED", "当前受托客户端未获汇总披露权限，仅可读取受限流程状态")
    if action not in (body.get("allowed_actions") or []):
        raise Problem(403, "DELEGATE_ACTION_DENIED", f"受托令牌未获准执行动作：{action}")
    return dict(id=rows[0][0], body=body)


def check_delegate_post_restore(ledger, dlg_body: dict):
    """Ensure pre-restore R5 delegate tokens cannot execute or read summaries after backup restore."""
    ok_rest, rest_msg = r4c.require_post_restore_grant(ledger, dlg_body.get("created_at"))
    if not ok_rest:
        raise Problem(403, "REGRANT_REQUIRED_AFTER_RESTORE", rest_msg)


def register_pilot(s, project_id: str, *, batch_kind: str = "synthetic_practice", note: str = ""):
    """Register or return immutable SPEC-01/TFP_LP-PILOT child record inside an R4 project (never touches parent ledger)."""
    require(s.actor.kind == "owner", "仅研究空间所有者可登记面板研究子试验", 403)
    require(batch_kind in ("synthetic_practice", "real_public_a0"), "不支持的批次类型")
    proj = s.latest(r4c.PROJECT_KIND, project_id)
    require(proj is not None, "未找到研究项目", 404)
    existing = [
        h["body"] for h in s.heads(PILOT_KIND)
        if h["body"].get("project_id") == project_id and h["body"].get("batch_kind") == batch_kind
        and h["body"].get("child_id") == CHILD_ID
    ]
    if existing:
        return existing[0]
    pilot_id = secrets.token_hex(12)
    body = dict(
        schema="r5_pilot.v1",
        id=pilot_id,
        owner_id=s.owner,
        project_id=project_id,
        parent_plan_label=PARENT_PLAN_LABEL,
        parent_ledger_sha256=PARENT_LEDGER_SHA256,
        parent_card_id="CAND-01",
        child_id=CHILD_ID,
        batch_kind=batch_kind,
        evidence_origin="synthetic" if batch_kind == "synthetic_practice" else "real_public_a0",
        capability="asset_twfe.v1",
        allowed_columns=list(ALLOWED_13),
        outcome="TFP_LP",
        exposure=panel.X,
        controls=list(panel.C),
        hq_status="未执行",
        soe_status="不入模",
        parent_plan_mutated=False,
        parent_cards_preserved=True,
        parent_plans_count=14,
        parent_cards_count=6,
        method_revision="r5.asset_twfe.v1",
        assumptions=panel.DESIGN["interpretation"],
        note=str(note or "")[:300],
        created_at=now(),
        status="method_registered",
    )
    s.append(PILOT_KIND, body, stream=pilot_id)
    return body


def list_pilots(s, project_id: str | None = None):
    items = [h["body"] for h in s.heads(PILOT_KIND)]
    if project_id:
        items = [x for x in items if x.get("project_id") == project_id]
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return items


def reserve_pilot_attempt(s, run_id: str, node: str, tool: str, *, input_digest: str | None = None):
    import json
    akey = digest({"run_id": run_id, "node": node, "tool": tool, "input_digest": str(input_digest or "")})
    rows = s.sql.execute(
        """SELECT body FROM mixed_records e
           WHERE owner_id=? AND kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
           AND json_extract(body,'$.run_id')=? AND json_extract(body,'$.action_key')=?""",
        (s.owner, PILOT_ATTEMPT_KIND, run_id, akey),
    ).fetchall()
    if rows:
        prev = json.loads(rows[0][0])
        raise Problem(409, "DUPLICATE_PILOT_ATTEMPT", f"动作 {node}/{tool} 已登记尝试（状态：{prev['state']}），禁止重复执行")
    att_id = secrets.token_hex(12)
    body = dict(
        schema="r5_attempt.v1",
        id=att_id,
        run_id=run_id,
        node=node,
        tool=tool,
        action_key=akey,
        state="reserved",
        input_digest=input_digest,
        output_digest=None,
        receipt_hash=None,
        start=now(),
        end=None,
        elapsed_ms=None,
        error="",
    )
    s.append(PILOT_ATTEMPT_KIND, body, stream=att_id)
    return att_id, body


def finish_pilot_attempt(s, att_id: str, *, state: str, output_digest=None, receipt_hash=None, elapsed_ms=None, error="", receipt_payload=None):
    cur = s.latest(PILOT_ATTEMPT_KIND, att_id)
    if not cur:
        return None
    upd = dict(
        cur["body"],
        state=state,
        output_digest=output_digest,
        receipt_hash=receipt_hash,
        end=now(),
        elapsed_ms=elapsed_ms,
        error=str(error or "")[:240],
    )
    if receipt_payload is not None:
        upd["receipt_payload"] = receipt_payload
    return s.append(PILOT_ATTEMPT_KIND, upd, stream=att_id, previous=cur["id"])["body"]


def list_pilot_attempts(sql, owner_id: str, run_id: str):
    import json
    rows = sql.execute(
        """SELECT body FROM mixed_records e
           WHERE owner_id=? AND kind=? AND NOT EXISTS(SELECT 1 FROM mixed_records n WHERE n.previous=e.id)
           AND json_extract(body,'$.run_id')=?
           ORDER BY created_at ASC""",
        (owner_id, PILOT_ATTEMPT_KIND, run_id),
    ).fetchall()
    return [json.loads(r[0]) for r in rows]


def pilot_unique_key(*, snapshot_id: str, frozen_spec_digest: str, purpose: str, batch_kind: str, admission_id: str | None):
    return digest({
        "parent_ledger_sha256": PARENT_LEDGER_SHA256,
        "child_id": CHILD_ID,
        "snapshot_id": snapshot_id,
        "frozen_spec_digest": frozen_spec_digest,
        "purpose": str(purpose or "").strip(),
        "batch_kind": batch_kind,
        "admission_id": admission_id or "",
    })


def sanitize_pilot_plan_for_delegate(plan_body: dict) -> dict:
    pf = plan_body.get("preflight") or {}
    idents = plan_body.get("identities") or {}
    src_id = idents.get("source") or {}
    snap_id = idents.get("snapshot") or {}
    proj_id = idents.get("projection") or {}
    asset = plan_body.get("asset") or {}
    return dict(
        schema="r5_delegate_plan.v2",
        child_id=plan_body.get("child_id"),
        parent_plan_label=plan_body.get("parent_plan_label"),
        parent_ledger_sha256=plan_body.get("parent_ledger_sha256"),
        batch_kind=plan_body.get("batch_kind"),
        evidence_origin=plan_body.get("evidence_origin"),
        allowed_columns=list(plan_body.get("allowed_columns") or []),
        outcome="TFP_LP",
        exposure=panel.X,
        controls=list(panel.C),
        fe=["code", "year"],
        cluster="code",
        hq_status="未执行",
        soe_status="不入模",
        identities=dict(
            source=dict(
                sha256=src_id.get("sha256") or asset.get("file_sha256"),
                bytes=src_id.get("bytes") or asset.get("source_bytes"),
                columns=src_id.get("columns") or asset.get("source_columns"),
                rows=src_id.get("rows") or pf.get("rows"),
            ),
            snapshot=dict(
                snapshot_id=snap_id.get("snapshot_id") or asset.get("snapshot_id"),
                manifest_hash=snap_id.get("manifest_hash") or asset.get("manifest_hash"),
                dictionary_hash=snap_id.get("dictionary_hash") or asset.get("dictionary_hash"),
            ),
            projection=dict(
                sha256=proj_id.get("sha256") or asset.get("view_hash"),
                bytes=proj_id.get("bytes") or asset.get("projection_bytes"),
                columns=list(proj_id.get("columns") or plan_body.get("allowed_columns") or []),
                rows=proj_id.get("rows") or pf.get("rows"),
            ),
        ),
        preflight_summary=dict(
            rows=pf.get("rows"),
            columns=pf.get("columns"),
            missing_union=pf.get("missing_union"),
            complete=pf.get("complete"),
            singleton_losses=pf.get("singleton_losses"),
            N=pf.get("N"),
            G=pf.get("G"),
            years=pf.get("years"),
            df=pf.get("df"),
            source_file_sha256=src_id.get("sha256") or asset.get("file_sha256"),
            projection_sha256=proj_id.get("sha256") or asset.get("view_hash"),
        ),
        budget=plan_body.get("budget"),
        disclosure=plan_body.get("disclosure"),
    )


def create_admission(
    ledger,
    s,
    *,
    dataset_id: str | None = None,
    snapshot_id: str | None = None,
    manifest_hash: str | None = None,
    file_sha256: str,
    dictionary_hash: str | None = None,
    source_verification: dict,
    allow_import: bool = False,
    allow_compute: bool = False,
    allow_owner_display: bool = True,
    allow_delegate_summary: bool = False,
    ttl_seconds: int = MAX_PILOT_SECONDS,
    policy_test_only: bool = False,
    purpose: str = "SPEC-01/TFP_LP-PILOT real public A0 pilot",
    label: str = "",
):
    """Create an immutable versioned r5_admission_v1 binding source rights, file identity, instance & permissions."""
    require(s.actor.kind == "owner", "仅研究空间所有者可核实来源并创建真实公开 A0 定向准入", 403)
    require(isinstance(file_sha256, str) and re.fullmatch(r"[a-f0-9]{64}", file_sha256.lower()),
            "file_sha256 必须为 64 位小写十六进制 SHA-256 摘要", 422)
    require(isinstance(ttl_seconds, int) and not isinstance(ttl_seconds, bool) and 30 <= ttl_seconds <= MAX_PILOT_SECONDS,
            f"准入有效期须介于 30 与 {MAX_PILOT_SECONDS} 秒之间", 422)
    allow_import = strict_bool(allow_import, "allow_import")
    allow_compute = strict_bool(allow_compute, "allow_compute")
    allow_owner_display = strict_bool(allow_owner_display, "allow_owner_display")
    allow_delegate_summary = strict_bool(allow_delegate_summary, "allow_delegate_summary")
    policy_test_only = strict_bool(policy_test_only, "policy_test_only")
    sv = validate_source_verification(source_verification)
    adm_id = secrets.token_hex(12)
    ts = now()
    exp = now(ttl_seconds)
    body = dict(
        schema="r5_admission.v1",
        id=adm_id,
        owner_id=s.owner,
        instance_root_sha256=instance_root_sha(ledger),
        batch_kind="real_public_a0",
        child_id=CHILD_ID,
        parent_ledger_sha256=PARENT_LEDGER_SHA256,
        dataset_id=dataset_id,
        snapshot_id=snapshot_id,
        manifest_hash=manifest_hash,
        file_sha256=file_sha256.lower(),
        dictionary_hash=dictionary_hash,
        allowed_columns=list(ALLOWED_13),
        destination="local",
        purpose=str(purpose or "")[:160],
        label=str(label or sv["source_name"])[:120],
        source_verification=sv,
        allow_import=bool(allow_import),
        allow_compute=bool(allow_compute),
        allow_owner_display=bool(allow_owner_display),
        allow_delegate_summary=bool(allow_delegate_summary),
        policy_test_only=bool(policy_test_only),
        revoked_at=None,
        created_at=ts,
        expires_at=exp,
    )
    s.append(ADMISSION_KIND, body, stream=adm_id)
    return body


def bind_admission_snapshot(ledger, s, admission_id: str, *, dataset_id: str, snapshot_id: str, manifest_hash: str, file_sha256: str, dictionary_hash: str):
    """Materialize a pre-import admission onto the exact imported snapshot after verifying zero file/dict drift."""
    cur = s.latest(ADMISSION_KIND, admission_id)
    require(cur is not None, "未找到对应的真实公开 A0 准入记录", 404)
    adm = cur["body"]
    require(not adm.get("revoked_at"), "该准入记录已撤销，禁止绑定快照", 403)
    require(adm.get("expires_at", "") > now(), "该准入记录已过期，禁止绑定快照", 403)
    require(adm.get("owner_id") == s.owner and adm.get("instance_root_sha256") == instance_root_sha(ledger),
            "准入记录与当前实例或主体不一致", 403)
    require(adm.get("file_sha256") == file_sha256.lower(),
            "导入文件 SHA-256 与事前批准的准入记录不一致（检测到漂移），已停止绑定", 409)
    if adm.get("dictionary_hash"):
        require(adm["dictionary_hash"] == dictionary_hash,
                "导入字典哈希与事前批准的准入记录不一致（检测到漂移），已停止绑定", 409)
    if adm.get("snapshot_id"):
        require(adm["snapshot_id"] == snapshot_id and adm["dataset_id"] == dataset_id and adm["manifest_hash"] == manifest_hash,
                "该准入已绑定至其他快照，禁止跨快照复用", 409)
        return adm
    upd = dict(
        adm,
        dataset_id=dataset_id,
        snapshot_id=snapshot_id,
        manifest_hash=manifest_hash,
        dictionary_hash=dictionary_hash,
        snapshot_bound_at=now(),
    )
    s.append(ADMISSION_KIND, upd, stream=admission_id, previous=cur["id"])
    return upd


def revoke_admission(s, admission_id: str, reason: str = "owner_revoked"):
    require(s.actor.kind == "owner", "仅研究空间所有者可撤销准入", 403)
    cur = s.latest(ADMISSION_KIND, admission_id)
    require(cur is not None, "未找到对应的准入记录", 404)
    if cur["body"].get("revoked_at"):
        return cur["body"]
    upd = dict(cur["body"], revoked_at=now(), revoke_reason=str(reason or "")[:160])
    s.append(ADMISSION_KIND, upd, stream=admission_id, previous=cur["id"])
    return upd


def list_admissions(s):
    require(s.actor.kind == "owner", "仅研究空间所有者可查看准入列表", 403)
    items = [h["body"] for h in s.heads(ADMISSION_KIND)]
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return items


def check_pre_import_admission(ledger, sql, owner_id: str, admission_id: str, file_sha256: str, *, allow_test_only_policy: bool = False):
    """Fail-closed check before staging/importing a real public A0 CSV."""
    rec = _latest_admission(sql, owner_id, str(admission_id or ""))
    if not rec:
        raise Problem(403, "REAL_ADMISSION_MISSING", "未找到对应的真实公开 A0 导入准入记录")
    adm = rec["body"]
    if adm.get("policy_test_only") and not allow_test_only_policy:
        raise Problem(403, "TEST_ADMISSION_FORBIDDEN", "测试策略准入记录不得用于生产导入")
    if adm.get("revoked_at"):
        raise Problem(403, "REAL_ADMISSION_REVOKED", "该真实公开 A0 准入记录已撤销")
    if adm.get("expires_at", "") <= now():
        raise Problem(403, "REAL_ADMISSION_EXPIRED", "该真实公开 A0 准入记录已过期")
    if not adm.get("allow_import"):
        raise Problem(403, "REAL_IMPORT_DENIED", "该准入未授予导入权限")
    if adm.get("owner_id") != owner_id or adm.get("instance_root_sha256") != instance_root_sha(ledger):
        raise Problem(403, "REAL_ADMISSION_INSTANCE_MISMATCH", "准入记录与当前实例或主体不一致")
    ok_rest, rest_msg = r4c.require_post_restore_grant(ledger, adm.get("created_at"))
    if not ok_rest:
        raise Problem(403, "REGRANT_REQUIRED_AFTER_RESTORE", rest_msg)
    if adm.get("file_sha256") != file_sha256.lower():
        raise Problem(403, "REAL_FILE_DRIFT", "上传文件 SHA-256 与事前核实的准入摘要不一致")
    validate_source_verification(adm.get("source_verification"))
    return adm


def sanitize_admission_view(adm: dict):
    if not isinstance(adm, dict):
        return None
    return {
        k: adm.get(k) for k in (
            "schema", "id", "batch_kind", "child_id", "dataset_id", "snapshot_id",
            "file_sha256", "dictionary_hash", "manifest_hash", "allowed_columns",
            "destination", "label", "source_verification",
            "allow_import", "allow_compute", "allow_owner_display", "allow_delegate_summary",
            "policy_test_only", "revoked_at", "revoke_reason", "created_at", "expires_at", "snapshot_bound_at",
        )
    }


def list_pilot_runs(s, *, project_id: str | None = None):
    items = [h["body"] for h in s.heads(PILOT_RUN_KIND)]
    if project_id:
        items = [x for x in items if x.get("project_id") == project_id]
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return items
