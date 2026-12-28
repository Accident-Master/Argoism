"""R4 FastAPI router (/api/v1/r4): Owner research-project workbench + narrow R4 Delegate endpoints."""
import io
import zipfile

from fastapi import APIRouter, Request, Response
from argoism.auth import identity, owner
from argoism.backups import backup_instance
from argoism.core import Problem, audit, canonical, digest, journal, now, sha
from argoism.dataset_routes import Authorization, Key
from argoism.mixed_records import Records
from argoism.study_routes import checked
from argoism.study_service import actor_for, require
from argoism import (
    harness_local,
    r3_contracts as r3c,
    r4_contracts as rc,
    r4_coordinator as coord,
    r4_deepseek,
    r4_goals,
    r4_projects,
    research_assets as r_assets,
    research_flow,
)

router = APIRouter(prefix="/api/v1/r4")


def _env_summary(ledger):
    qwen_info = {"available": False, "reason": "unconfigured"}
    try:
        qwen_info = {"available": True, "lock": harness_local.lock()}
    except Exception as err:
        qwen_info = {"available": False, "reason": str(err)[:120]}
    return dict(
        qwen_local=qwen_info,
        skill_pinned=r_assets.PIN,
        deepseek=r4_deepseek.read_config(allow_remote=False),
        r4_code_digest=rc.code_digest(),
        r3_code_digest=r3c.code_digest(),
        r2_code_digest=research_flow.code(),
        restored_marker=rc.restore_marker(ledger),
    )


@router.get("/environment")
def environment(request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        owner(identity(sql, authorization))
        return _env_summary(request.app.state.ledger)


@router.get("/projects")
def list_projects(request: Request, q: str = "", authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return dict(projects=r4_projects.list_projects(s, q), environment=_env_summary(ledger))


@router.post("/projects")
def create_project(body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            res = r4_projects.create_project(s, body)
            audit(sql, actor, "r4.project.create", res["id"], op, dict(hash=digest(body)))
            return res
        return checked(journal, sql, actor.id, "r4.project.create", key, body, apply)


@router.get("/projects/{project_id}")
def project_detail(project_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return checked(r4_projects.get_project_detail, ledger, s, project_id)


@router.post("/projects/{project_id}/revise")
def revise_project(project_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.revise_project(s, project_id, body)
        return checked(journal, sql, actor.id, "r4.project.revise", key, body, apply)


@router.post("/projects/{project_id}/sources")
def upload_source(project_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.upload_source_and_bind(s, project_id, body)
        return checked(journal, sql, actor.id, "r4.source.upload", key, body, apply)


@router.post("/projects/{project_id}/sources/snapshot")
def bind_snapshot(project_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.bind_snapshot_ref(ledger, s, project_id, body)
        return checked(journal, sql, actor.id, "r4.source.snapshot", key, body, apply)


@router.post("/projects/{project_id}/sources/{ref_id}/revise")
def revise_source(project_id: str, ref_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.revise_reference(s, project_id, ref_id, body)
        return checked(journal, sql, actor.id, "r4.source.revise", key, body, apply)


@router.get("/projects/{project_id}/sources/{ref_id}/search")
def search_source(project_id: str, ref_id: str, request: Request, q: str = "", authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return checked(r4_projects.search_reference_pages, s, project_id, ref_id, q)


@router.post("/projects/{project_id}/imports/r3")
def import_r3(project_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        tid = str((body or {}).get("r3_task_id") or "").strip()
        require(bool(tid), "缺少 r3_task_id")
        def apply(op):
            return r4_projects.import_r3_task(ledger, s, project_id, tid)
        return checked(journal, sql, actor.id, "r4.import.r3", key, body, apply)


@router.post("/projects/{project_id}/imports/r3/{round_id}/unbind")
def unbind_r3(project_id: str, round_id: str, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.detach_imported_r3(s, project_id, round_id)
        return checked(journal, sql, actor.id, "r4.unbind.r3", key, {"round_id": round_id}, apply)


@router.post("/projects/{project_id}/memories")
def add_memory(project_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.create_memory(s, project_id, body)
        return checked(journal, sql, actor.id, "r4.memory.create", key, body, apply)


@router.post("/projects/{project_id}/memories/{mem_id}/revise")
def edit_memory(project_id: str, mem_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.revise_memory(s, project_id, mem_id, body)
        return checked(journal, sql, actor.id, "r4.memory.revise", key, body, apply)


@router.post("/projects/{project_id}/memories/{mem_id}/deactivate")
def stop_memory(project_id: str, mem_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.deactivate_memory(s, project_id, mem_id, body)
        return checked(journal, sql, actor.id, "r4.memory.deactivate", key, body, apply)


@router.post("/projects/{project_id}/methods")
def add_method_note(project_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.create_or_revise_method_note(s, project_id, body)
        return checked(journal, sql, actor.id, "r4.method.create", key, body, apply)


@router.post("/projects/{project_id}/methods/{note_id}/revise")
def edit_method_note(project_id: str, note_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            return r4_projects.create_or_revise_method_note(s, project_id, body, note_id=note_id)
        return checked(journal, sql, actor.id, "r4.method.revise", key, body, apply)


@router.get("/projects/{project_id}/methods/compare")
def diff_methods(project_id: str, left: str, right: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return checked(r4_projects.compare_method_notes, s, project_id, left, right)


@router.get("/projects/{project_id}/reverse")
def reverse(project_id: str, type: str, id: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return checked(lambda: r4_projects.reverse_lookup(s, type, id, project_id=project_id))


@router.post("/projects/{project_id}/retrieve")
def retrieve(project_id: str, body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return checked(lambda: r4_projects.retrieve_project_context(
            ledger, s, project_id,
            str((body or {}).get("query") or ""),
            explicit_parent_round_id=(body or {}).get("parent_round_id"),
        ))


@router.post("/projects/{project_id}/preview")
def preview_round(project_id: str, body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return checked(r4_goals.build_round_plan_preview, ledger, s, project_id, body)


@router.post("/projects/{project_id}/approve")
def approve_round(project_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            res = coord.approve_round(ledger, s, project_id, body)
            audit(sql, actor, "r4.approve", res["round_id"], op, dict(hash=digest(body)))
            return res
        return checked(journal, sql, actor.id, "r4.approve", key, body, apply)


@router.get("/rounds/{round_id}")
def round_detail(round_id: str, request: Request, after: int = 0, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = s.latest(rc.ROUND_KIND, round_id)
        require(rec is not None, "未找到 R4 轮次", 404)
        rb = rec["body"]
        pl = s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"])["body"] if rb.get("plan_id") and s.latest(rc.ROUND_PLAN_KIND, rb["plan_id"]) else None
        events = rc.list_events(sql, s.owner, round_id, after)
        attempts = rc.list_attempts(sql, s.owner, round_id)
        r3_rec = s.latest(r3c.TASK_KIND, rb["r3_task_id"]) if rb.get("r3_task_id") else None
        r3_tb = r3c.redact_task_for_default_api(r3_rec["body"]) if r3_rec else None
        r3_rep = s.latest(r3c.REPORT_KIND, r3_tb["report_id"])["body"] if (r3_tb and r3_tb.get("report_id")) else None
        dlgs = [
            {k: d["body"].get(k) for k in ("id", "label", "allowed_nodes", "allowed_actions", "expires_at", "revoked_at", "disclosure_scope")}
            for d in s.heads(rc.DELEGATE_KIND)
            if d["body"].get("round_id") == round_id
        ]
        return dict(
            id=rb["id"],
            round=rb,
            plan=pl,
            events=events,
            attempts=attempts,
            last_seq=events[-1]["seq"] if events else after,
            r3_task=r3_tb,
            r3_report=r3_rep,
            delegates=dlgs,
            drifts=coord._check_frozen_digests(pl or {}),
        )


@router.post("/rounds/{round_id}/control")
def round_control(round_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        action = str((body or {}).get("action") or "").strip()
        note = str((body or {}).get("note") or "")
        def apply(op):
            rb = coord.control_round(s, round_id, action, note)
            out = dict(round_id=round_id, phase=rb["phase"], paused=bool(rb.get("paused")))
            if isinstance(rb.get("_reconcile"), dict):
                out.update(rb["_reconcile"])
            return out
        return checked(journal, sql, actor.id, f"r4.control.{action}", key, body, apply)


@router.get("/rounds/{round_id}/compare/{other_round_id}")
def compare_pair(round_id: str, other_round_id: str, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return checked(coord.compare_two_rounds, ledger, s, other_round_id, round_id)


@router.get("/rounds/{round_id}/bundle")
def export_bundle(round_id: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = s.latest(rc.ROUND_KIND, round_id)
        require(rec is not None, "未找到 R4 轮次", 404)
        rb = rec["body"]
        rep = rb.get("report")
        require(isinstance(rep, dict), "轮次报告尚未归档", 404)
        events = rc.list_events(sql, s.owner, round_id, 0)
        attempts = rc.list_attempts(sql, s.owner, round_id)
        files = {
            "report.md": rep["report_md"],
            "research.json": canonical(rep["research_json"]),
            "evidence-index.json": canonical(rep["evidence_index"]),
            "comparison.json": canonical(rep.get("comparison") or {}),
            "events.jsonl": "".join(canonical(e) + "\n" for e in events),
            "attempts.jsonl": "".join(canonical(a) + "\n" for a in attempts),
        }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", canonical({k: sha(v.encode("utf-8")) for k, v in files.items()}))
        for k, v in files.items():
            zf.writestr(k, v)
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="r4-{round_id[:8]}.zip"'})


@router.post("/rounds/{round_id}/delegations")
def create_delegate(round_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = s.latest(rc.ROUND_KIND, round_id)
        require(rec is not None, "未找到 R4 轮次", 404)
        ttl = int((body or {}).get("expires_in_seconds") or 600)
        require(30 <= ttl <= 86400, "委托有效期须介于 30 秒与 24 小时")
        return rc.issue_r4_delegate(
            s, rec["body"]["project_id"], round_id,
            allowed_nodes=(body or {}).get("allowed_nodes") or ["r4_review"],
            allowed_actions=(body or {}).get("allowed_actions") or ["read", "claim", "submit", "report"],
            expires_at=now(ttl),
            label=(body or {}).get("label") or "R4 Delegate",
            disclosure_scope=(body or {}).get("disclosure_scope") or "summary",
        )


@router.post("/rounds/{round_id}/delegations/{dlg_id}/revoke")
def revoke_delegate(round_id: str, dlg_id: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = rc.revoke_r4_delegate(s, round_id, dlg_id)
        return dict(delegate_id=dlg_id, revoked_at=rec["body"]["revoked_at"])


@router.post("/backup")
def backup(request: Request, key: Key, authorization: Authorization = None):
    return checked(backup_instance, request.app.state.ledger, authorization, key)


# --- Scoped R4 Delegate endpoints (strictly separate from Owner/V2/R3 tokens) ---

@router.get("/delegate/rounds/{round_id}")
def delegate_status(round_id: str, request: Request, after: int = 0, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        drec = rc.resolve_r4_delegate(sql, authorization, round_id, "read")
        db = drec["body"]
        s = Records(sql, actor_for(sql, db["owner_id"]))
        rec = s.latest(rc.ROUND_KIND, round_id)
        require(rec is not None and rec["body"].get("project_id") == db["project_id"], "未找到绑定轮次", 404)
        pl = s.latest(rc.ROUND_PLAN_KIND, rec["body"]["plan_id"])["body"] if rec["body"].get("plan_id") else {}
        view = rc.sanitize_round_for_delegate(rec["body"], pl, disclosure_scope=db["disclosure_scope"])
        view["events"] = [
            {k: e.get(k) for k in ("seq", "at", "verb", "node", "note")}
            for e in rc.list_events(sql, db["owner_id"], round_id, after)
        ]
        return view


@router.post("/delegate/rounds/{round_id}/claim")
def delegate_claim(round_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        node = str((body or {}).get("node") or "r4_review").strip()
        drec = rc.resolve_r4_delegate(sql, authorization, round_id, "claim", node=node)
        db = drec["body"]
        s = Records(sql, actor_for(sql, db["owner_id"]))
        return coord.claim_review_task(s, round_id, node, db["id"], key)


@router.post("/delegate/rounds/{round_id}/submit")
def delegate_submit(round_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        node = str((body or {}).get("node") or "r4_review").strip()
        drec = rc.resolve_r4_delegate(sql, authorization, round_id, "submit", node=node)
        db = drec["body"]
        s = Records(sql, actor_for(sql, db["owner_id"]))
        return coord.submit_review_choice(
            s, round_id, node, db["id"],
            str((body or {}).get("tool") or "").strip(),
            str((body or {}).get("reason") or ""),
            key,
        )


@router.get("/delegate/rounds/{round_id}/report")
def delegate_report(round_id: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        drec = rc.resolve_r4_delegate(sql, authorization, round_id, "report")
        db = drec["body"]
        require(db.get("disclosure_scope") == "summary", "该委托仅允许查看状态", 403)
        s = Records(sql, actor_for(sql, db["owner_id"]))
        rec = s.latest(rc.ROUND_KIND, round_id)
        require(rec is not None and isinstance(rec["body"].get("report"), dict), "轮次报告尚未归档", 404)
        rep = rec["body"]["report"]
        rj = rep["research_json"]
        safe_rj = {
            k: rj.get(k) for k in (
                "schema", "project_id", "round_id", "round_no", "parent_round_id", "phase",
                "reportable", "accepted", "method_kind", "sample", "core", "sen_slope",
                "main_status", "aux_status", "review_status", "comparison", "review_execution", "warnings",
            )
        }
        return dict(research_json=safe_rj, evidence_index=rep["evidence_index"])


@router.post("/delegate/rounds/{round_id}/cancel")
def delegate_cancel(round_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        drec = rc.resolve_r4_delegate(sql, authorization, round_id, "cancel")
        db = drec["body"]
        s = Records(sql, actor_for(sql, db["owner_id"]))
        return coord.control_round(s, round_id, "cancel", f"受托客户端取消（{db['id'][:8]}）")
