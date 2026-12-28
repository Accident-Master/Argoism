"""R3 FastAPI router (/api/v1/r3): Owner workbench + narrow R3 Delegate endpoints with unified LOO disclosure."""
import io
import zipfile

from fastapi import APIRouter, Request, Response
from argoism.auth import identity, owner
from argoism.core import Problem, audit, canonical, digest, journal, now, sha
from argoism.dataset_routes import Authorization, Key
from argoism.mixed_records import Records
from argoism.study_routes import checked
from argoism.study_service import actor_for, require
from argoism import (
    harness_local,
    r3_contracts as rc,
    r3_coordinator as coord,
    r3_goals,
    r3_reports,
    research_assets as r_assets,
    research_flow,
)

router = APIRouter(prefix="/api/v1/r3")


def _env_readiness():
    qwen_info = {"available": False, "reason": "unconfigured"}
    try:
        qwen_info = {"available": True, "lock": harness_local.lock()}
    except Exception as err:
        qwen_info = {"available": False, "reason": str(err)[:120]}
    return dict(
        qwen_local=qwen_info,
        skill_pinned=r_assets.PIN,
        loo_algorithm="loo.twfe.v1",
    )


@router.get("")
def index(request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        tasks = []
        for rec in s.heads(rc.TASK_KIND):
            tb = rec["body"]
            pl = s.latest(rc.PLAN_KIND, tb["plan_id"])["body"]
            summ = tb.get("summary") or {}
            tasks.append(dict(
                id=tb["id"],
                plan_id=tb["plan_id"],
                revision=pl.get("revision", 1),
                parent_plan_id=pl.get("parent_plan_id"),
                r2_run_id=tb.get("r2_run_id"),
                goal=pl["goal"]["raw_goal"],
                method_kind=pl["method_kind"],
                aux_mode=pl.get("aux_mode"),
                phase=tb["phase"],
                paused=bool(tb.get("paused")),
                pause_requested=bool(tb.get("pause_requested")),
                reportable=bool(summ.get("reportable")),
                quarantined=bool(summ.get("quarantined")),
                main_status=summ.get("main_status"),
                aux_status=summ.get("aux_status"),
                dataset_name=(pl.get("summary_card") or {}).get("dataset_name"),
                snapshot_id=(pl.get("summary_card") or {}).get("snapshot_id"),
                snapshot_version=(pl.get("summary_card") or {}).get("snapshot_version"),
                created_at=tb["created_at"],
                updated_at=tb["updated_at"],
            ))
        tasks.sort(key=lambda x: x["created_at"], reverse=True)
        return dict(tasks=tasks, environment=_env_readiness())


@router.post("/preview")
def preview(body: dict, request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        return checked(r3_goals.build_plan_preview, ledger, s, body)


@router.post("/approve")
def approve(body: dict, request: Request, key: Key, authorization: Authorization = None):
    ledger = request.app.state.ledger
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        def apply(op):
            res = coord.approve_plan(ledger, s, body)
            audit(sql, actor, "r3.approve", res["task_id"], op, dict(hash=digest(body)))
            return res
        return checked(journal, sql, actor.id, "r3.approve", key, body, apply)


@router.get("/tasks/{task_id}")
def detail(task_id: str, request: Request, after: int = 0, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = s.latest(rc.TASK_KIND, task_id)
        require(rec is not None, "未找到 R3 任务", 404)
        tb = rc.redact_task_for_default_api(rec["body"])
        plan_body = s.latest(rc.PLAN_KIND, tb["plan_id"])["body"]
        events = rc.list_events(sql, s.owner, task_id, after)
        attempts = rc.list_attempts(sql, s.owner, task_id)
        rep = s.latest(rc.REPORT_KIND, tb["report_id"])["body"] if tb.get("report_id") else None
        delegates = []
        for drec in s.heads(rc.DELEGATE_KIND):
            db = drec["body"]
            if db.get("task_id") == task_id:
                delegates.append({k: db.get(k) for k in ("id", "label", "allowed_nodes", "allowed_actions", "expires_at", "revoked_at", "disclosure_scope")})
        drifts = coord._check_frozen_locks(plan_body)
        return dict(
            id=tb["id"],
            task=tb,
            plan=plan_body,
            events=events,
            attempts=attempts,
            last_seq=events[-1]["seq"] if events else after,
            report=rep,
            delegates=delegates,
            r3_code_drift=("r3_code_digest" in drifts),
            drift_details=drifts or tb.get("drift_details"),
        )


@router.post("/tasks/{task_id}/control")
def control(task_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        action = str(body.get("action") or "").strip()
        note = str(body.get("note") or "")
        def apply(op):
            tb = coord.control_task(s, task_id, action, note)
            audit(sql, actor, f"r3.{action}", task_id, op, dict(hash=digest(body)))
            out = dict(task_id=task_id, phase=tb["phase"], paused=bool(tb.get("paused")),
                       pause_requested=bool(tb.get("pause_requested")))
            if isinstance(tb.get("_reconcile"), dict):
                out.update(tb["_reconcile"])
            return out
        return checked(journal, sql, actor.id, f"r3.control.{action}", key, body, apply)


@router.post("/tasks/{task_id}/delegations")
def create_delegate(task_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        actor = owner(identity(sql, authorization))
        s = Records(sql, actor)
        ttl = int(body.get("expires_in_seconds") or 600)
        require(30 <= ttl <= 86400, "委托有效期须介于 30 秒与 24 小时")
        return rc.issue_r3_delegate(
            s, task_id,
            allowed_nodes=body.get("allowed_nodes") or ["aux_route"],
            allowed_actions=body.get("allowed_actions") or ["read", "claim", "submit", "report"],
            expires_at=now(ttl),
            label=body.get("label") or "R3 Delegate",
            disclosure_scope=body.get("disclosure_scope") or "summary",
        )


@router.post("/tasks/{task_id}/delegations/{dlg_id}/revoke")
def revoke_delegate(task_id: str, dlg_id: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = rc.revoke_r3_delegate(s, task_id, dlg_id)
        return dict(delegate_id=dlg_id, revoked_at=rec["body"]["revoked_at"])


@router.get("/tasks/{task_id}/report")
def get_report(task_id: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = s.latest(rc.TASK_KIND, task_id)
        require(rec is not None, "未找到 R3 任务", 404)
        rep_id = rec["body"].get("report_id")
        require(bool(rep_id), "报告尚未生成或因冻结锁变化已停止", 404)
        return s.latest(rc.REPORT_KIND, rep_id)["body"]


@router.get("/tasks/{task_id}/bundle")
def export_bundle(task_id: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        s = Records(sql, owner(identity(sql, authorization)))
        rec = s.latest(rc.TASK_KIND, task_id)
        require(rec is not None, "未找到 R3 任务", 404)
        tb = rc.redact_task_for_default_api(rec["body"])
        rep_id = tb.get("report_id")
        require(bool(rep_id), "报告尚未归档", 404)
        rep = s.latest(rc.REPORT_KIND, rep_id)["body"]
        events = rc.list_events(sql, s.owner, task_id, 0)
        attempts = rc.list_attempts(sql, s.owner, task_id)
        files = {
            "report.md": rep["report_md"],
            "research.json": canonical(rep["research_json"]),
            "evidence-index.json": canonical(rep["evidence_index"]),
            "events.jsonl": "".join(canonical(e) + "\n" for e in events),
            "attempts.jsonl": "".join(canonical(a) + "\n" for a in attempts),
        }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", canonical({k: sha(v.encode("utf-8")) for k, v in files.items()}))
        for k, v in files.items():
            zf.writestr(k, v)
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="r3-{task_id[:8]}.zip"'})


# --- Scoped R3 Delegate endpoints (strictly separate from Owner & V2 tokens) ---

@router.get("/delegate/tasks/{task_id}")
def delegate_status(task_id: str, request: Request, after: int = 0, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        drec = rc.resolve_r3_delegate(sql, authorization, task_id, "read")
        db = drec["body"]
        s = Records(sql, actor_for(sql, db["owner_id"]))
        rec = s.latest(rc.TASK_KIND, task_id)
        require(rec is not None, "未找到 R3 任务", 404)
        plan_body = s.latest(rc.PLAN_KIND, rec["body"]["plan_id"])["body"]
        view = rc.sanitize_task_for_delegate(rec["body"], plan_body, disclosure_scope=db["disclosure_scope"])
        view["events"] = [
            {k: e.get(k) for k in ("seq", "at", "verb", "node", "note")}
            for e in rc.list_events(sql, db["owner_id"], task_id, after)
        ]
        return view


@router.post("/delegate/tasks/{task_id}/claim")
def delegate_claim(task_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        node = str(body.get("node") or "aux_route").strip()
        drec = rc.resolve_r3_delegate(sql, authorization, task_id, "claim", node=node)
        db = drec["body"]
        s = Records(sql, actor_for(sql, db["owner_id"]))
        return coord.claim_aux_task(s, task_id, node, db["id"], key)


@router.post("/delegate/tasks/{task_id}/submit")
def delegate_submit(task_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        node = str(body.get("node") or "aux_route").strip()
        drec = rc.resolve_r3_delegate(sql, authorization, task_id, "submit", node=node)
        db = drec["body"]
        s = Records(sql, actor_for(sql, db["owner_id"]))
        return coord.submit_aux_choice(
            s, task_id, node, db["id"],
            str(body.get("tool") or "").strip(),
            str(body.get("reason") or ""),
            key,
        )


@router.post("/delegate/tasks/{task_id}/cancel")
def delegate_cancel(task_id: str, body: dict, request: Request, key: Key, authorization: Authorization = None):
    with request.app.state.ledger.connection(write=True) as sql:
        drec = rc.resolve_r3_delegate(sql, authorization, task_id, "cancel")
        db = drec["body"]
        s = Records(sql, actor_for(sql, db["owner_id"]))
        rec = s.latest(rc.TASK_KIND, task_id)
        require(rec is not None, "未找到 R3 任务", 404)
        tb = dict(rec["body"])
        if tb["phase"] in rc.TERMINAL_PHASES:
            return dict(task_id=task_id, phase=tb["phase"])
        if tb.get("r2_run_id"):
            try:
                research_flow.change(s, {"action": "cancel", "run": tb["r2_run_id"]})
            except Problem:
                pass
        tb.update(phase="cancelled", paused=False, pause_requested=False, terminal_reason="delegate_cancelled", updated_at=now(),
                  summary=dict(reportable=False, quarantined=True, main_status="cancelled", aux_status="skipped",
                               headline_reason="绑定受托客户端取消研究", difference_keys=[]))
        coord._save_task(s, task_id, tb, rec["id"])
        rc.append_event(s, task_id, "cancel", "root", f"受托客户端取消（{db['id'][:8]}）")
        return dict(task_id=task_id, phase="cancelled")


@router.get("/delegate/tasks/{task_id}/report")
def delegate_report(task_id: str, request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        drec = rc.resolve_r3_delegate(sql, authorization, task_id, "report")
        db = drec["body"]
        require(db.get("disclosure_scope") == "summary", "该委托仅允许查看状态，不含报告摘要", 403)
        s = Records(sql, actor_for(sql, db["owner_id"]))
        rec = s.latest(rc.TASK_KIND, task_id)
        require(rec is not None and rec["body"].get("report_id"), "报告尚未生成或因冻结锁变化已停止", 404)
        rep = s.latest(rc.REPORT_KIND, rec["body"]["report_id"])["body"]
        return r3_reports.sanitize_report_for_delegate(rep)
