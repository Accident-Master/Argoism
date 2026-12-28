"""R5 FastAPI router (/api/v1/r5): Owner panel trial endpoints + narrow restricted R5 Delegate endpoints."""
from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from argoism import (
    live_collab as lcol,
    r3_contracts as r3c,
    r4_contracts as r4c,
    r5_contracts as r5c,
    r5_pilot,
    r5_preflight,
    r5_verify,
    research_assets as r_assets,
    research_flow,
)
from argoism.auth import identity, owner
from argoism.core import Problem, audit, digest, journal, now, sha
from argoism.dataset_routes import Authorization, Key
from argoism.mixed_records import Records
from argoism.study_routes import checked
from argoism.study_service import actor_for, require

router = APIRouter(prefix="/api/v1/r5")


def _env_readiness(ledger):
    return dict(
        schema="r5_environment.v1",
        child_id=r5c.CHILD_ID,
        parent_plan_label=r5c.PARENT_PLAN_LABEL,
        parent_ledger_sha256=r5c.PARENT_LEDGER_SHA256,
        real_path_default="closed_requires_admission",
        hq_status="未执行",
        soe_status="不入模",
        r5_code_digest=r5c.code_digest(),
        r4_code_digest=r4c.code_digest(),
        r3_code_digest=r3c.code_digest(),
        r2_code_digest=research_flow.code(),
        ref_do_sha256=sha(r5c.ref_do_path().read_bytes()),
        restored_marker=r4c.restore_marker(ledger),
        max_upload_bytes=r5c.DEFAULT_PILOT_MAX_UPLOAD_BYTES,
        max_pilot_seconds=r5c.MAX_PILOT_SECONDS,
        allowed_columns=list(r5c.ALLOWED_13),
    )


@router.get("/environment")
def environment(request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        owner(identity(sql, authorization))
        return _env_readiness(ledger)


# --- Admissions (real public non-sensitive A0 controlled gate; default CLOSED) ---

@router.get("/admissions")
def list_admissions(request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return dict(admissions=[r5c.sanitize_admission_view(a) for a in r5c.list_admissions(s)])


@router.post("/admissions")
def create_admission(body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        if hasattr(request.app.state,"workspace64"):
            from .panel64 import context
            context(request,sql,authorization)
        raw = body if isinstance(body, dict) else {}
        pto = r5c.strict_bool(raw.get("policy_test_only"), "policy_test_only", default=False)
        require(not pto, "生产接口禁止创建 policy_test_only 测试准入记录", 403)
        require(not getattr(request.app.state,"native",None) or getattr(request.app.state,"real_enabled",False),"练习窗口未启用真实准入",403)
        allow_imp = r5c.strict_bool(raw.get("allow_import"), "allow_import", default=False)
        allow_comp = r5c.strict_bool(raw.get("allow_compute"), "allow_compute", default=False)
        allow_own = r5c.strict_bool(raw.get("allow_owner_display"), "allow_owner_display", default=True)
        allow_del = r5c.strict_bool(raw.get("allow_delegate_summary"), "allow_delegate_summary", default=False)
        ttl_raw = raw.get("ttl_seconds")
        ttl_val = r5c.MAX_PILOT_SECONDS if ttl_raw is None else ttl_raw
        require(isinstance(ttl_val, int) and not isinstance(ttl_val, bool),
                "ttl_seconds 必须为整数秒", 422)
        def apply(op):
            adm = r5c.create_admission(
                ledger, s,
                dataset_id=raw.get("dataset_id"),
                snapshot_id=raw.get("snapshot_id"),
                manifest_hash=raw.get("manifest_hash"),
                file_sha256=raw.get("file_sha256"),
                dictionary_hash=raw.get("dictionary_hash"),
                source_verification=raw.get("source_verification"),
                allow_import=allow_imp,
                allow_compute=allow_comp,
                allow_owner_display=allow_own,
                allow_delegate_summary=allow_del,
                ttl_seconds=ttl_val,
                policy_test_only=False,
                purpose=raw.get("purpose") or f"{r5c.CHILD_ID} real public A0 pilot",
                label=raw.get("label") or "",
            )
            audit(sql, actor, "r5.admission.create", adm["id"], op, dict(file_sha256=adm["file_sha256"]))
            return r5c.sanitize_admission_view(adm)
        return checked(journal, sql, actor.id, "r5.admission.create", key, raw, apply)


@router.post("/admissions/{admission_id}/bind")
def bind_admission(admission_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            ds_row, snap_row, manifest = r_assets.load_snapshot(sql, actor, str(body.get("snapshot_id") or ""))
            require(not bool(ds_row["synthetic"]) and not bool(manifest.synthetic),
                    "虚构练习快照不得绑定到真实公开 A0 准入记录", 403)
            require(ds_row["data_layer"] == "D1" and ds_row["asset_type"] == "csv" and len(manifest.files) == 1,
                    "仅支持绑定 D1 单文件 CSV 快照", 422)
            upd = r5c.bind_admission_snapshot(
                ledger, s, admission_id,
                dataset_id=ds_row["id"], snapshot_id=snap_row["id"],
                manifest_hash=snap_row["manifest_hash"],
                file_sha256=manifest.files[0].sha256,
                dictionary_hash=manifest.dictionary_hash,
            )
            audit(sql, actor, "r5.admission.bind", admission_id, op, dict(snapshot_id=snap_row["id"]))
            return r5c.sanitize_admission_view(upd)
        return checked(journal, sql, actor.id, "r5.admission.bind", key, {"admission_id": admission_id, **(body or {})}, apply)


@router.post("/admissions/{admission_id}/revoke")
def revoke_admission(admission_id: str, body: dict, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        upd = r5c.revoke_admission(s, admission_id, reason=str((body or {}).get("reason") or "owner_revoked"))
        return r5c.sanitize_admission_view(upd)


@router.post("/admissions/{admission_id}/stage")
async def stage_admitted_csv(admission_id: str, request: Request, key: Key, authorization: Authorization = None):
    """Controlled real-public-A0 pre-import gate: blocks staging unless admission & file SHA-256 & preflight pass."""
    ledger = request.app.state.ledger
    def _auth():
        with ledger.connection() as sql:
            actor=owner(identity(sql, authorization))
            current=r5c._latest_admission(sql,actor.id,admission_id)
            require(current is not None,"缺少准入",403)
            r5c.check_pre_import_admission(ledger,sql,actor.id,admission_id,current["body"]["file_sha256"],allow_test_only_policy=False)
            return actor
    await run_in_threadpool(_auth)
    async with request.form(max_files=1, max_fields=0) as form:
        f = form.get("file")
        if not isinstance(f, UploadFile):
            raise Problem(422, "INVALID_REQUEST", "请上传待导入的单个 CSV 文件")
        raw = await f.read(r5c.DEFAULT_PILOT_MAX_UPLOAD_BYTES + 1)
        filename = f.filename
    return await run_in_threadpool(stage_checked,ledger,authorization,key,admission_id,filename,raw)


def stage_checked(ledger,authorization,key,admission_id,filename,raw):
    from argoism.datasets import stage as d1_stage
    file_sha = sha(raw)
    with ledger.connection() as sql:
        actor = owner(identity(sql, authorization))
        adm = r5c.check_pre_import_admission(ledger, sql, actor.id, admission_id, file_sha, allow_test_only_policy=False)
        if adm.get("snapshot_id") is not None:
            raise Problem(409, "ADMISSION_ALREADY_BOUND", "该准入记录已绑定快照，禁止继续暂存新文件")
    pf = r5_preflight.inspect_csv_bytes(raw, expected_sha256=adm["file_sha256"])
    if not pf["ok"]:
        raise Problem(422, "PREFLIGHT_FAILED", "预检未通过，拒绝暂存：" + "；".join(pf["issues"][:3]))
    staged = d1_stage(ledger, authorization, key, filename, raw, False)
    return dict(**staged, admission_id=admission_id, preflight=pf)



@router.post("/admissions/{admission_id}/import")
def import_admitted_csv(admission_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    """Controlled real-public-A0 D1 import + atomic snapshot binding onto r5_admission_v1 (zero drift, safe replay)."""
    from argoism.contracts import ImportDataset
    from argoism.datasets import import_dataset_in_tx
    ledger = request.app.state.ledger
    raw_body = dict(body or {})
    if "access_tier" in raw_body and raw_body["access_tier"] != "A0":
        raise Problem(422, "REAL_ACCESS_TIER_DENIED", "真实准入导入 access_tier 必须为 A0")
    if "data_layer" in raw_body and raw_body["data_layer"] != "D1":
        raise Problem(422, "REAL_FORMAT_DENIED", "真实准入导入 data_layer 必须为 D1")
    if "synthetic" in raw_body and r5c.strict_bool(raw_body["synthetic"], "synthetic") is not False:
        raise Problem(422, "SYNTHETIC_CLASSIFICATION_MISMATCH", "真实准入导入 synthetic 必须为 false")
    if "grain" in raw_body and raw_body["grain"] != "panel":
        raise Problem(422, "REAL_FORMAT_DENIED", "真实准入导入 grain 必须为 panel")
    req_model = ImportDataset.model_validate({
        **raw_body,
        "access_tier": raw_body.get("access_tier", "A0"),
        "data_layer": raw_body.get("data_layer", "D1"),
        "synthetic": raw_body.get("synthetic", False),
        "grain": raw_body.get("grain", "panel"),
    })
    j_payload = {"admission_id": admission_id, **req_model.model_dump(mode="json")}

    def _before_publish(sql, actor, upload, body_bytes, pre_obj, dict_hash, col_count):
        adm = r5c.check_pre_import_admission(ledger, sql, actor.id, admission_id, upload["sha256"], allow_test_only_policy=False)
        if adm.get("snapshot_id") is not None:
            raise Problem(409, "ADMISSION_ALREADY_BOUND", "该准入记录已绑定快照，禁止跨请求或并发重复导入")
        pf = r5_preflight.inspect_csv_bytes(body_bytes, expected_sha256=adm["file_sha256"])
        if not pf["ok"]:
            raise Problem(422, "PREFLIGHT_FAILED", "预检未通过，拒绝导入：" + "；".join(pf["issues"][:3]))
        if adm.get("dictionary_hash") and adm["dictionary_hash"] != dict_hash:
            raise Problem(409, "REAL_DICT_DRIFT", "导入字典哈希与事前批准的准入记录不一致（检测到漂移），已回滚且未产生新快照")

    def _after_insert(sql, actor, dataset_id, snapshot_id, manifest, manifest_hash):
        s = Records(sql, actor)
        adm_upd = r5c.bind_admission_snapshot(
            ledger, s, admission_id,
            dataset_id=dataset_id, snapshot_id=snapshot_id,
            manifest_hash=manifest_hash,
            file_sha256=manifest.files[0].sha256,
            dictionary_hash=manifest.dictionary_hash,
        )
        return dict(
            source_file_sha256=manifest.files[0].sha256,
            source_bytes=manifest.files[0].size_bytes,
            source_columns=len(manifest.columns),
            admission=r5c.sanitize_admission_view(adm_upd),
        )

    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        return checked(
            lambda: import_dataset_in_tx(
                sql, ledger, actor, key, req_model,
                before_publish=_before_publish,
                after_insert=_after_insert,
                journal_op="r5.admission.import",
                journal_payload=j_payload,
                audit_action="r5.admission.import",
            )
        )


# --- Read-only preflight inspection (ZERO estimation, ZERO auto-import, Owner-only) ---

@router.post("/preflight")
async def preflight_csv(request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    def _auth():
        with ledger.connection() as sql:
            owner(identity(sql, authorization))
            if hasattr(request.app.state,"workspace64"):
                from .panel64 import context
                context(request,sql,authorization)
    await run_in_threadpool(_auth)
    ctype = request.headers.get("content-type", "").lower()
    if ctype.startswith("multipart/form-data;"):
        import json, urllib.parse
        try:
            declaration=json.loads(urllib.parse.unquote(request.headers.get("x-argo-source","{}")))
        except ValueError:
            raise Problem(422,"SOURCE","请先核实公开来源与使用权")
        require(isinstance(declaration,dict) and declaration.get("access_tier")=="A0","仅限明确的 A0 来源",403)
        r5c.validate_source_verification(declaration)
        require(not getattr(request.app.state,"native",None) or getattr(request.app.state,"real_enabled",False),"练习窗口未启用真实准入",403)
        async with request.form(max_files=1, max_fields=2) as form:
            f = form.get("file")
            if not isinstance(f, UploadFile):
                raise Problem(422, "INVALID_REQUEST", "请上传待预检的单个 CSV 文件")
            raw = await f.read(r5c.DEFAULT_PILOT_MAX_UPLOAD_BYTES + 1)
            exp_sha = form.get("expected_sha256")
            return await run_in_threadpool(
                lambda: r5_preflight.inspect_csv_bytes(raw, expected_sha256=str(exp_sha) if exp_sha else None)
            )
    body = await request.json()
    def _snap_pf():
        with ledger.connection() as sql:
            actor = owner(identity(sql, authorization))
            s = Records(sql, actor)
            mat = r_assets.materialize_asset_grant(
                ledger, s, actor,
                {"session_id": body["session_id"], "grant_id": body["grant_id"], "snapshot_id": body["snapshot_id"]},
                r5_admission_id=body.get("admission_id"),
            )
            res = r5_preflight.inspect_csv_bytes(mat["payload_bytes"], expected_sha256=body.get("expected_sha256"))
            res["evidence_origin"] = mat["evidence_origin"]
            res["synthetic"] = mat["synthetic"]
            return res
    return await run_in_threadpool(_snap_pf)


# --- Project pilot registration, preview, approve, detail, control & bundle ---

@router.get("/projects/{project_id}/pilots")
def project_pilots(project_id: str, request: Request, admission_id: str = "", authorization: Authorization = None):
    ledger = request.app.state.ledger
    adm_filter = str(admission_id or "").strip() or None
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        runs = r5c.list_pilot_runs(s, project_id=project_id)
        safe_runs = []
        for r in runs:
            pl_rec = s.latest(r5c.PILOT_PLAN_KIND, r["plan_id"])
            pl = pl_rec["body"] if pl_rec else {}
            safe_runs.append(r5_pilot.project_run_list_item(ledger, sql, s.owner, r, pl))
        sources = r_assets.list_authorized_sources(
            ledger, s, r5_admission_id=adm_filter, allow_test_only_policy=False
        )
        synth_eligible = [x for x in sources if x.get("eligible") and x.get("synthetic") is True]
        real_all = [x for x in sources if x.get("synthetic") is False]
        real_eligible = [x for x in real_all if x.get("eligible")] if adm_filter else []
        ineligible_counts = {}
        for x in real_all:
            if not x.get("eligible"):
                rc = str(x.get("ineligible_reason") or "ineligible")[:64]
                ineligible_counts[rc] = ineligible_counts.get(rc, 0) + 1
        return dict(
            pilots=r5c.list_pilots(s, project_id),
            runs=safe_runs,
            authorized_sources=synth_eligible + real_eligible,
            admission_filter=adm_filter,
            admission_source_summary=dict(
                total_real_grants=len(real_all),
                eligible_for_admission=len(real_eligible),
                ineligible_count=sum(ineligible_counts.values()),
                ineligible_reasons=ineligible_counts,
            ),
            admissions=[r5c.sanitize_admission_view(a) for a in r5c.list_admissions(s)],
            environment=_env_readiness(ledger),
        )


@router.post("/projects/{project_id}/pilots")
def register_project_pilot(project_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            rec = r5c.register_pilot(
                s, project_id,
                batch_kind=str((body or {}).get("batch_kind") or "synthetic_practice"),
                note=str((body or {}).get("note") or ""),
            )
            audit(sql, actor, "r5.pilot.register", rec["id"], op, dict(batch_kind=rec["batch_kind"]))
            return rec
        return checked(journal, sql, actor.id, "r5.pilot.register", key, body, apply)


@router.post("/projects/{project_id}/pilots/preview")
def preview_project_pilot(project_id: str, body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return checked(r5_pilot.preview_pilot, ledger, s, project_id, body or {})


@router.post("/projects/{project_id}/pilots/approve")
def approve_project_pilot(project_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            res = r5_pilot.approve_pilot(ledger, s, project_id, body or {})
            audit(sql, actor, "r5.pilot.approve", res["pilot_run_id"], op, dict(hash=digest(body or {})))
            return res
        return checked(journal, sql, actor.id, "r5.pilot.approve", key, body or {}, apply)


@router.get("/pilots/{run_id}")
def pilot_detail(run_id: str, request: Request, after: int = 0, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
        require(rec is not None, "未找到面板研究试验运行", 404)
        rb = rec["body"]
        pl = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]
        events = r5c.list_events(sql, s.owner, run_id, after)
        attempts = [
            {k: v for k, v in a.items() if k != "receipt_payload"}
            for a in r5c.list_pilot_attempts(sql, s.owner, run_id)
        ]
        dlgs = [
            {k: d["body"].get(k) for k in ("id", "label", "allowed_actions", "allow_summary_disclosure", "expires_at", "revoked_at", "created_at")}
            for d in s.heads(r5c.PILOT_DELEGATE_KIND)
            if d["body"].get("pilot_run_id") == run_id
        ]
        return r5_pilot.project_run_detail(ledger, sql, s.owner, rb, pl, events, attempts, dlgs, after=after)


@router.post("/pilots/{run_id}/control")
def pilot_control(run_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        action = str((body or {}).get("action") or "").strip()
        note = str((body or {}).get("note") or "")
        def apply(op):
            rb = r5_pilot.control_pilot(s, run_id, action, note, ledger=ledger)
            out = dict(pilot_run_id=run_id, phase=rb["phase"], paused=bool(rb.get("paused")))
            if isinstance(rb.get("_reconcile"), dict):
                out.update(rb["_reconcile"])
            return out
        return checked(journal, sql, actor.id, f"r5.pilot.control.{action}", key, body or {}, apply)


@router.post("/pilots/{run_id}/delegations")
def create_delegate(run_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
        require(rec is not None, "未找到面板研究试验运行", 404)
        pl = s.latest(r5c.PILOT_PLAN_KIND, rec["body"]["plan_id"])["body"]
        allow_sum = r5c.strict_bool((body or {}).get("allow_summary_disclosure"), "allow_summary_disclosure", default=False)
        if allow_sum and not (pl.get("disclosure") or {}).get("delegate_summary"):
            raise Problem(403, "DISCLOSURE_NOT_AUTHORIZED", "当前冻结计划未开启受托汇总披露许可")
        if allow_sum and pl.get("batch_kind") == "real_public_a0":
            ab = pl["asset"]
            ds_row, snap_row, manifest = r_assets.load_snapshot(sql, s.actor, ab["snapshot_id"])
            r5c.real_admission_policy_check(
                ledger, sql, s.owner, ds_row, manifest,
                snapshot_id=ab["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
                admission_id=pl.get("admission_id"), required_action="delegate_summary",
                allow_test_only_policy=False,
            )
        ttl_raw = (body or {}).get("expires_in_seconds")
        ttl = 600 if ttl_raw is None else ttl_raw
        require(isinstance(ttl, int) and not isinstance(ttl, bool) and 30 <= ttl <= r5c.MAX_PILOT_SECONDS,
                f"委托有效期须介于 30 与 {r5c.MAX_PILOT_SECONDS} 秒之间", 422)
        exp = min(now(ttl), rec["body"].get("expires_at") or now(ttl))
        return r5c.issue_r5_delegate(
            s, rec["body"]["project_id"], run_id,
            allowed_actions=(body or {}).get("allowed_actions") or ["discover", "plan", "execute", "status", "summary"],
            allow_summary_disclosure=allow_sum,
            expires_at=exp,
            label=str((body or {}).get("label") or "R5 Restricted MCP Client"),
        )


@router.post("/pilots/{run_id}/delegations/{dlg_id}/revoke")
def revoke_delegate(run_id: str, dlg_id: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = r5c.revoke_r5_delegate(s, run_id, dlg_id)
        return dict(delegate_id=dlg_id, revoked_at=rec["body"]["revoked_at"])


@router.get("/pilots/{run_id}/bundle")
def pilot_bundle(run_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        actor = owner(identity(sql, authorization))
        data = r5_pilot.build_bundle_bytes(ledger, sql, actor.id, run_id)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="r5-{run_id[:8]}.zip"'})


@router.get("/pilots/{run_id}/verify")
def pilot_offline_verify(run_id: str, request: Request, authorization: Authorization = None):
    import tempfile
    from pathlib import Path
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        actor = owner(identity(sql, authorization))
        data = r5_pilot.build_bundle_bytes(ledger, sql, actor.id, run_id)
    with tempfile.TemporaryDirectory(prefix="argo-r5-ver-") as td:
        zp = Path(td) / "bundle.zip"
        zp.write_bytes(data)
        return r5_verify.verify_evidence_bundle(zp)


# --- Restricted R5 Delegate endpoints (strictly isolated from Owner/V2/R3/R4 tokens) ---

@router.get("/delegate/discover")
def delegate_discover(request: Request, pilot_run_id: str = "", authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        drec = r5c.resolve_r5_delegate(sql, authorization, pilot_run_id or None, "discover")
        db = drec["body"]
        r5c.check_delegate_post_restore(ledger, db)
        s = Records(sql, actor_for(sql, db["owner_id"]))
        rec = s.latest(r5c.PILOT_RUN_KIND, db["pilot_run_id"])
        require(rec is not None, "未找到绑定试验运行", 404)
        rb = rec["body"]
        return dict(
            schema="r5_delegate_discover.v1",
            pilot_run_id=rb["id"],
            child_id=rb["child_id"],
            batch_kind=rb["batch_kind"],
            evidence_origin=rb["evidence_origin"],
            phase=rb["phase"],
            allowed_actions=db["allowed_actions"],
            allow_summary_disclosure=bool(db.get("allow_summary_disclosure")),
            expires_at=min(db["expires_at"], rb.get("expires_at") or db["expires_at"]),
            hq_status="未执行",
            soe_status="不入模",
        )


@router.get("/delegate/pilots/{run_id}/plan")
def delegate_plan(run_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        drec = r5c.resolve_r5_delegate(sql, authorization, run_id, "plan")
        db = drec["body"]
        r5c.check_delegate_post_restore(ledger, db)
        s = Records(sql, actor_for(sql, db["owner_id"]))
        rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
        require(rec is not None, "未找到绑定试验运行", 404)
        pl = s.latest(r5c.PILOT_PLAN_KIND, rec["body"]["plan_id"])["body"]
        return r5c.sanitize_pilot_plan_for_delegate(pl)


@router.post("/delegate/pilots/{run_id}/execute")
def delegate_execute(run_id: str, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        drec = r5c.resolve_r5_delegate(sql, authorization, run_id, "execute")
        db = drec["body"]
        r5c.check_delegate_post_restore(ledger, db)
        s = Records(sql, actor_for(sql, db["owner_id"]))
        return checked(r5_pilot.trigger_delegate_execute, ledger, s, run_id, db["id"], key)


@router.get("/delegate/pilots/{run_id}/status")
def delegate_status(run_id: str, request: Request, after: int = 0, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        drec = r5c.resolve_r5_delegate(sql, authorization, run_id, "status")
        db = drec["body"]
        r5c.check_delegate_post_restore(ledger, db)
        s = Records(sql, actor_for(sql, db["owner_id"]))
        rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
        require(rec is not None, "未找到绑定试验运行", 404)
        rb = rec["body"]
        pl = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]
        rb = r5_pilot.checked_result(sql, s.owner, rb, pl)
        safe_nodes = {
            k: {fk: v.get(fk) for fk in ("state", "role", "label", "attempts", "start", "end")}
            for k, v in (rb.get("nodes") or {}).items()
        }
        evs = [
            dict(seq=e["seq"], verb=e["verb"], node=e["node"], at=e["at"],
                 note=r5_verify.sanitize_text_no_paths(e.get("note") or ""))
            for e in r5c.list_events(sql, db["owner_id"], run_id, after)
        ]
        disp = r5_pilot.evaluate_owner_display(ledger, sql, db["owner_id"], rb, pl)
        return dict(
            schema="r5_delegate_status.v1",
            pilot_run_id=rb["id"],
            child_id=rb["child_id"],
            batch_kind=rb["batch_kind"],
            evidence_origin=rb["evidence_origin"],
            phase=rb["phase"],
            paused=bool(rb.get("paused")),
            accepted=False,
            status_ladder=r5_pilot._status_ladder(rb, pl, live_display_ok=disp["results_readable"]),
            budget_used=rb.get("budget_used"),
            nodes=safe_nodes,
            events=evs,
            last_seq=evs[-1]["seq"] if evs else after,
            expires_at=min(db["expires_at"], rb.get("expires_at") or db["expires_at"]),
        )


@router.get("/delegate/pilots/{run_id}/summary")
def delegate_summary(run_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        drec = r5c.resolve_r5_delegate(sql, authorization, run_id, "summary")
        db = drec["body"]
        r5c.check_delegate_post_restore(ledger, db)
        s = Records(sql, actor_for(sql, db["owner_id"]))
        rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
        require(rec is not None, "未找到绑定试验运行", 404)
        rb = rec["body"]
        pl = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]
        require(bool((pl.get("disclosure") or {}).get("delegate_summary")),
                "当前冻结计划未授权受托汇总披露", 403)
        if pl.get("batch_kind") == "real_public_a0":
            ab = pl["asset"]
            ds_row, snap_row, manifest = r_assets.load_snapshot(sql, s.actor, ab["snapshot_id"])
            r5c.real_admission_policy_check(
                ledger, sql, s.owner, ds_row, manifest,
                snapshot_id=ab["snapshot_id"], manifest_hash=snap_row["manifest_hash"],
                admission_id=pl.get("admission_id"), required_action="delegate_summary",
            )
        require(rb["phase"] in ("complete", "complete_with_warnings", "quarantined"),
                "试验尚未形成获准汇总结果", 409)
        rb = r5_pilot.checked_result(sql, s.owner, rb, pl)
        tw = rb.get("three_way") or {}
        return dict(
            schema="r5_delegate_summary.v1",
            pilot_run_id=rb["id"],
            child_id=rb["child_id"],
            batch_kind=rb["batch_kind"],
            evidence_origin=rb["evidence_origin"],
            phase=rb["phase"],
            accepted=False,
            three_way_match=bool(tw.get("three_way_match")),
            quarantined=bool(tw.get("quarantined")),
            headline_reason=r5_verify.sanitize_text_no_paths(tw.get("headline_reason") or ""),
            sample=tw.get("sample"),
            core=tw.get("core") if tw.get("three_way_match") else None,
            direction=tw.get("direction") if tw.get("three_way_match") else None,
            significance=tw.get("significance") if tw.get("three_way_match") else None,
            pre_specified_direction="+",
            direction_matches_prespecified=tw.get("direction_matches_prespecified") if tw.get("three_way_match") else None,
            max_abs_diff=tw.get("max_abs_diff") if tw.get("three_way_match") else None,
            tolerance=tw.get("tolerance"),
            ranks=tw.get("ranks"),
            memo_md=r5_verify.sanitize_text_no_paths(rb.get("memo_md") or ""),
        )


# --- Restricted R5 Delegate collaboration endpoints (strictly scoped & sanitized) ---

def _r5_delegate_collab_ctx(ledger, sql, authorization, run_id: str, action: str):
    drec = r5c.resolve_r5_delegate(sql, authorization, run_id, action)
    db = drec["body"]
    r5c.check_delegate_post_restore(ledger, db)
    s = Records(sql, actor_for(sql, db["owner_id"]))
    rec = s.latest(r5c.PILOT_RUN_KIND, run_id)
    require(rec is not None, "未找到绑定试验运行", 404)
    rb = rec["body"]
    pl = s.latest(r5c.PILOT_PLAN_KIND, rb["plan_id"])["body"]
    return db, s, rb, pl


@router.get("/delegate/pilots/{run_id}/collab/poll")
def delegate_collab_poll(run_id: str, request: Request, after_seq: int = 0, client_id: str = "mcp-delegate", authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        db, s, rb, pl = _r5_delegate_collab_ctx(ledger, sql, authorization, run_id, "status")
        lcol.touch_presence(s, rb["id"], client_id=client_id, client_kind="mcp_delegate")
        msgs = [lcol.sanitize_msg_for_delegate(m) for m in lcol.list_msgs(s, rb["id"], after_seq=after_seq)]
        cstate = lcol.get_collab_state(s, rb["id"])
        all_msgs = lcol.list_msgs(s, rb["id"], after_seq=0)
        return dict(
            ok=True, pilot_run_id=rb["id"], frozen_spec_digest=pl.get("frozen_spec_digest"),
            phase=rb.get("phase"), paused=bool(rb.get("paused")),
            handoff_state=cstate.get("handoff_state"), precheck_status=cstate.get("precheck_status"),
            verification_status=cstate.get("verification_status") or "none",
            revision_locked=bool(lcol.is_revision_locked(s, rb["id"], cstate)),
            in_flight_nodes=lcol.in_flight_nodes(rb),
            last_seq=max((int(m.get("seq") or 0) for m in all_msgs), default=after_seq),
            messages=msgs,
        )


@router.post("/delegate/pilots/{run_id}/collab/claim")
def delegate_collab_claim(run_id: str, body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    raw = body if isinstance(body, dict) else {}
    with ledger.connection(write=True) as sql:
        db, s, rb, _ = _r5_delegate_collab_ctx(ledger, sql, authorization, run_id, "status")
        claimed = lcol.claim_next_command(
            s, request.app.state.live, rb,
            client_id=str(raw.get("client_id") or db["id"][:12]),
            client_kind="mcp_delegate",
            msg_id=raw.get("msg_id"),
            lease_seconds=int(raw.get("lease_seconds") or lcol.DEFAULT_LEASE_SECONDS),
        )
        return dict(ok=True, claimed=claimed is not None, msg=lcol.sanitize_msg_for_delegate(claimed) if claimed else None)


@router.post("/delegate/pilots/{run_id}/collab/{msg_id}/report")
def delegate_collab_report(run_id: str, msg_id: str, body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    raw = body if isinstance(body, dict) else {}
    with ledger.connection(write=True) as sql:
        db, s, rb, pl = _r5_delegate_collab_ctx(ledger, sql, authorization, run_id, "status")
        msg, dedup = lcol.report_command_progress(
            s, request.app.state.live, rb, msg_id, raw,
            client_id=str(raw.get("client_id") or db["id"][:12]),
            client_kind="mcp_delegate",
            plan=pl,
        )
        return dict(ok=True, deduplicated=dedup, msg=lcol.sanitize_msg_for_delegate(msg))


@router.post("/delegate/pilots/{run_id}/collab/ask")
def delegate_collab_ask(run_id: str, body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    raw = body if isinstance(body, dict) else {}
    with ledger.connection(write=True) as sql:
        db, s, rb, pl = _r5_delegate_collab_ctx(ledger, sql, authorization, run_id, "status")
        msg, dedup = lcol.raise_agent_question(
            s, request.app.state.live, rb, pl, raw,
            client_id=str(raw.get("client_id") or db["id"][:12]),
            client_kind="mcp_delegate",
        )
        return dict(ok=True, deduplicated=dedup, msg=lcol.sanitize_msg_for_delegate(msg))
