"""Argoism Live 01 contracts, alias validation, sanitized lineage events, and in-memory local broker."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import threading
import uuid

from argoism.core import Problem, now
from argoism.study_service import require

APP_NAME = "Argoism"
LIVE_VERSION = "live-01-r1"
ALLOWED_ACTIONS = ("watch", "run-approved", "follow", "status", "stop")
ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
WINDOW_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")

LIVE_PAIRING_KIND = "live_pairing_v1"
LIVE_EVENT_KIND = "live_event_v1"
LIVE_REQUEST_KIND = "live_request_v1"
LIVE_DEFAULT_ALIAS = "default"
LIVE_MAX_PAIRING_SECONDS = 3600
LIVE_REQUEST_TTL_SECONDS = 600
LIVE_HANDSHAKE_TTL_SECONDS = 4.0
LIVE_PRETRIGGER_STATES = {"awaiting_owner_confirm", "ambiguous", "awaiting_window"}
LIVE_TERMINAL_REQUEST_STATES = {
    "rejected", "no_task", "reused_receipt", "terminal_history",
    "expired", "cancelled", "invalidated", "superseded", "completed", "failed",
}

# Forbidden substrings in any external alias or note to prevent token/path leakage
_FORBIDDEN_ALIAS_PREFIXES = ("r5d_", "http", "file", "cmd", "powershell", "sk-", "bearer")


def instance_id_for(root: Path) -> str:
    return hashlib.sha256(str(Path(root).resolve()).encode("utf-8")).hexdigest()[:16]


def viewer_ref(owner_id: str) -> str:
    """Non-secret viewer reference so the UI can clear state before a different account loads."""
    return hashlib.sha256(str(owner_id).encode("utf-8")).hexdigest()[:12]


def validate_window_session(raw: str | None, *, required: bool = False) -> str:
    value = str(raw or "").strip()
    if not value:
        if required:
            raise Problem(422, "WINDOW_SESSION_REQUIRED", "run-approved 必须绑定发起请求的具体窗口会话")
        return ""
    if not WINDOW_SESSION_RE.fullmatch(value):
        raise Problem(422, "INVALID_WINDOW_SESSION", "窗口会话标识格式无效")
    return value


def frontend_build_info(repo_product: Path | None = None) -> dict:
    base = (repo_product or Path(__file__).resolve().parents[1]) / "frontend" / "dist"
    idx = base / "index.html"
    js = base / "src.js"
    if not idx.is_file() or not js.is_file():
        return {"ui_ready": False, "frontend_build_sha256": None}
    h = hashlib.sha256(idx.read_bytes() + js.read_bytes()).hexdigest()
    return {"ui_ready": True, "frontend_build_sha256": h[:16]}


def validate_alias(raw: str | None) -> str:
    val = str(raw if raw is not None else "").strip().lower()
    if not val:
        return ""
    if any(val.startswith(p) for p in _FORBIDDEN_ALIAS_PREFIXES):
        raise Problem(422, "INVALID_ALIAS", "任务别名不允许包含令牌前缀、网址或命令关键词")
    if not ALIAS_RE.fullmatch(val):
        raise Problem(422, "INVALID_ALIAS", "任务别名仅允许小写字母、数字、下划线和连字符（1-32 位）")
    return val


def validate_action(raw: str) -> str:
    val = str(raw or "").strip().lower()
    if val not in ALLOWED_ACTIONS:
        raise Problem(422, "INVALID_ACTION", f"仅允许白名单动作：{', '.join(ALLOWED_ACTIONS)}")
    return val


def append_live_event(
    s,
    pilot_run_id: str,
    *,
    actor: str,
    action: str,
    status: str,
    note: str = "",
    request_id: str | None = None,
    tool: str | None = None,
    receipt_id: str | None = None,
    node_key: str | None = None,
    payload: dict | None = None,
) -> dict:
    """Append a strictly ordered, sanitized lineage event onto mixed_records."""
    latest = s.latest(LIVE_EVENT_KIND, pilot_run_id)
    seq = (latest["version"] + 1) if latest else 1
    ev = dict(
        schema="live_event.v1",
        seq=seq,
        pilot_run_id=pilot_run_id,
        at=now(),
        actor=str(actor)[:40],
        action=str(action)[:80],
        status=str(status)[:32],
        note=str(note or "")[:240],
        request_id=request_id,
        tool=tool,
        receipt_id=receipt_id,
        node_key=node_key,
    )
    if payload is not None:
        ev["payload"] = payload
    s.append(LIVE_EVENT_KIND, ev, stream=pilot_run_id, previous=latest["id"] if latest else None)
    return ev


def list_live_events(sql, owner_id: str, pilot_run_id: str, after: int = 0) -> list[dict]:
    rows = sql.execute(
        """SELECT body FROM mixed_records
           WHERE owner_id=? AND kind=? AND stream=? AND version>?
           ORDER BY version ASC""",
        (owner_id, LIVE_EVENT_KIND, pilot_run_id, max(0, int(after or 0))),
    ).fetchall()
    return [json.loads(r[0]) for r in rows]


def sanitize_pairing(p: dict, broker=None) -> dict:
    if not isinstance(p, dict):
        return {}
    has_mem = broker.has_token(p["id"]) if broker is not None else False
    revoked = bool(p.get("revoked_at"))
    expired = bool(p.get("expires_at") and p["expires_at"] <= now())
    if revoked:
        state = "revoked"
    elif expired:
        state = "expired"
    elif not has_mem:
        state = "re_pair_required"
    else:
        state = "active"
    return dict(
        id=p.get("id"),
        project_id=p.get("project_id"),
        pilot_run_id=p.get("pilot_run_id"),
        alias=p.get("alias"),
        delegate_id=p.get("delegate_id"),
        allow_execute=bool(p.get("allow_execute")),
        allow_summary_disclosure=False,
        expires_at=p.get("expires_at"),
        revoked_at=p.get("revoked_at"),
        created_at=p.get("created_at"),
        state=state,
        has_memory_token=has_mem,
    )


def find_pairing_for_run(s, pilot_run_id: str, *, active_only: bool = False):
    items = [
        h["body"] for h in s.heads(LIVE_PAIRING_KIND)
        if h["body"].get("pilot_run_id") == pilot_run_id
    ]
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    if active_only:
        ts = now()
        items = [x for x in items if not x.get("revoked_at") and (x.get("expires_at") or "") > ts]
    return items[0] if items else None


def find_pairings_by_alias(s, alias: str):
    ts = now()
    items = [
        h["body"] for h in s.heads(LIVE_PAIRING_KIND)
        if (h["body"].get("alias") or "") == alias
        and not h["body"].get("revoked_at")
        and (h["body"].get("expires_at") or "") > ts
    ]
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return items


class LocalLiveBroker:
    """In-memory credential vault & trigger coordinator for the local Argoism live bridge.

    Security invariants:
      - Raw r5d_ delegate tokens live STRICTLY in Python process memory (never disk, URL, browser, CLI, logs).
      - Per-instance local client key lives at <instance>/secrets/live_client.key (distinct from owner.token).
      - Single-flight trigger lock ensures one pilot_run_id is triggered via MCP at most once.
    """

    def __init__(self, instance_root: Path):
        self.root = Path(instance_root).resolve()
        self.instance_id = instance_id_for(self.root)
        self.launch_id = os.environ.get("ARGO_LIVE_LAUNCH_ID") or ""
        self._lock = threading.Lock()
        self._tokens: dict[str, str] = {}
        self._trigger_locks: dict[str, threading.Lock] = {}
        self._active_workers: dict[str, threading.Thread] = {}
        self._handshakes: dict[str, dict] = {}
        self._last_ui_ping: str | None = None
        self._latest_focus: dict | None = None
        self._client_key_path = self.root / "secrets" / "live_client.key"
        self._client_key = self._load_or_create_client_key()

    def _load_or_create_client_key(self) -> str:
        self._client_key_path.parent.mkdir(parents=True, exist_ok=True)
        if self._client_key_path.is_file():
            val = self._client_key_path.read_text(encoding="utf-8").strip()
            if len(val) >= 24:
                return val
        val = secrets.token_urlsafe(32)
        self._client_key_path.write_text(val, encoding="utf-8")
        try:
            self._client_key_path.chmod(0o600)
        except OSError:
            pass
        return val

    def verify_client_request(self, request) -> None:
        """Strictly validate local CLI caller; block ALL browser origins and DNS rebinding."""
        hdrs = request.headers
        if hdrs.get("origin") or hdrs.get("sec-fetch-site") or hdrs.get("sec-fetch-mode"):
            raise Problem(403, "BROWSER_ORIGIN_FORBIDDEN", "禁止网页来源直接调用本机受控客户端接口")
        host = str(hdrs.get("host") or "").strip().lower()
        if not (host == "127.0.0.1" or re.fullmatch(r"127\.0\.0\.1:\d{1,5}", host) or host == "testserver"):
            raise Problem(403, "INVALID_HOST", "仅接受本机回环 Host (127.0.0.1)")
        supplied = str(hdrs.get("x-argo-live-client") or "").strip()
        if not supplied or not hmac.compare_digest(supplied, self._client_key):
            raise Problem(401, "LIVE_CLIENT_AUTH_REQUIRED", "缺少或无效的本机受控客户端凭据")

    def store_token(self, pairing_id: str, delegate_token: str) -> None:
        with self._lock:
            self._tokens[pairing_id] = delegate_token

    def get_token(self, pairing_id: str) -> str | None:
        with self._lock:
            return self._tokens.get(pairing_id)

    def has_token(self, pairing_id: str) -> bool:
        with self._lock:
            return pairing_id in self._tokens

    def drop_token(self, pairing_id: str) -> None:
        with self._lock:
            self._tokens.pop(pairing_id, None)

    def clear_all_tokens(self) -> None:
        with self._lock:
            self._tokens.clear()

    def trigger_lock(self, pilot_run_id: str) -> threading.Lock:
        with self._lock:
            lk = self._trigger_locks.get(pilot_run_id)
            if lk is None:
                lk = threading.Lock()
                self._trigger_locks[pilot_run_id] = lk
            return lk

    def register_worker(self, pilot_run_id: str, thread: threading.Thread) -> None:
        with self._lock:
            self._active_workers[pilot_run_id] = thread

    def is_worker_running(self, pilot_run_id: str) -> bool:
        with self._lock:
            t = self._active_workers.get(pilot_run_id)
            return bool(t is not None and t.is_alive())

    def mark_handshake(self, grant: dict) -> dict:
        """Replace any prior grant for this request with a new request-scoped handshake."""
        rec = dict(grant)
        rec["handshake_id"] = rec.get("handshake_id") or str(uuid.uuid4())
        rec["active"] = True
        rec["created_at"] = rec.get("created_at") or now()
        rec["last_seen_at"] = rec.get("last_seen_at") or rec["created_at"]
        with self._lock:
            old = self._handshakes.get(rec["request_id"])
            if old and old.get("handshake_id") != rec["handshake_id"]:
                old["active"] = False
                old["revoked_reason"] = "replaced_by_new_handshake"
            self._handshakes[rec["request_id"]] = rec
            self._last_ui_ping = rec["last_seen_at"]
        return dict(rec)

    def handshake_for(self, request_id: str) -> dict | None:
        with self._lock:
            rec = self._handshakes.get(request_id)
            if not rec:
                return None
            if not rec.get("active") or (rec.get("expires_at") or "") <= now():
                if rec.get("active"):
                    rec["active"] = False
                    rec["revoked_reason"] = rec.get("revoked_reason") or "handshake_expired"
                return None
            return dict(rec)

    def touch_handshake(self, request_id: str, handshake_id: str, *, nonce: str, window_session_id: str) -> dict | None:
        with self._lock:
            rec = self._handshakes.get(request_id)
            if not rec or not rec.get("active") or rec.get("handshake_id") != handshake_id:
                return None
            if rec.get("expires_at", "") <= now():
                rec["active"] = False
                rec["revoked_reason"] = "handshake_expired"
                return None
            if rec.get("nonce") != nonce or rec.get("window_session_id") != window_session_id:
                return None
            ts = now()
            rec["last_seen_at"] = ts
            rec["expires_at"] = now(LIVE_HANDSHAKE_TTL_SECONDS)
            self._last_ui_ping = ts
            return dict(rec)

    def consume_handshake(self, request_id: str, handshake_id: str) -> bool:
        with self._lock:
            rec = self._handshakes.get(request_id)
            if not rec or not rec.get("active") or rec.get("handshake_id") != handshake_id:
                return False
            if (rec.get("expires_at") or "") <= now():
                rec["active"] = False
                rec["revoked_reason"] = "handshake_expired"
                return False
            rec["active"] = False
            rec["consumed_at"] = now()
            rec["revoked_reason"] = "consumed_by_trigger"
            return True

    def revoke_handshake(self, request_id: str, reason: str = "revoked") -> dict | None:
        with self._lock:
            rec = self._handshakes.get(request_id)
            if not rec:
                return None
            rec["active"] = False
            rec["revoked_reason"] = reason
            rec["revoked_at"] = now()
            return dict(rec)

    def last_ui_ping(self) -> str | None:
        with self._lock:
            return self._last_ui_ping

    def set_focus(self, *, action: str, alias: str, pilot_run_id: str | None, request_id: str | None) -> dict:
        rec = dict(action=action, alias=alias or "", pilot_run_id=pilot_run_id or "", request_id=request_id or "", at=now())
        with self._lock:
            self._latest_focus = rec
        return rec

    def latest_focus(self) -> dict | None:
        with self._lock:
            return dict(self._latest_focus) if self._latest_focus else None


def resolve_target_run(s, *, alias: str = "", pilot_run_id: str = ""):
    """Safely resolve a single run without EVER defaulting to 'latest' on ambiguity."""
    from argoism import r5_contracts as r5c

    if pilot_run_id:
        rec = s.latest(r5c.PILOT_RUN_KIND, pilot_run_id)
        if not rec:
            return None, "not_found", []
        return rec["body"], "exact", [rec["body"]]

    if alias:
        pairings = find_pairings_by_alias(s, alias)
        unique_runs = list(dict.fromkeys(p["pilot_run_id"] for p in pairings))
        if not unique_runs:
            # Also check any non-revoked historical pairing for follow/watch on completed runs
            all_p = [h["body"] for h in s.heads(LIVE_PAIRING_KIND) if (h["body"].get("alias") or "") == alias]
            all_p.sort(key=lambda x: x.get("created_at") or "", reverse=True)
            hist_runs = list(dict.fromkeys(p["pilot_run_id"] for p in all_p))
            if len(hist_runs) == 1:
                rec = s.latest(r5c.PILOT_RUN_KIND, hist_runs[0])
                if rec:
                    return rec["body"], "alias_history", [rec["body"]]
            if len(hist_runs) > 1:
                cands = [s.latest(r5c.PILOT_RUN_KIND, rid)["body"] for rid in hist_runs if s.latest(r5c.PILOT_RUN_KIND, rid)]
                return None, "ambiguous", cands
            return None, "not_found", []
        if len(unique_runs) > 1:
            cands = [s.latest(r5c.PILOT_RUN_KIND, rid)["body"] for rid in unique_runs if s.latest(r5c.PILOT_RUN_KIND, rid)]
            return None, "ambiguous", cands
        rec = s.latest(r5c.PILOT_RUN_KIND, unique_runs[0])
        if not rec:
            return None, "not_found", []
        return rec["body"], "alias", [rec["body"]]

    # No alias / run ID specified: only auto-bind if strictly ONE run exists!
    runs = r5c.list_pilot_runs(s)
    if not runs:
        return None, "empty", []
    if len(runs) == 1:
        return runs[0], "single", runs
    return None, "ambiguous", runs


def build_execution_tree(
    run_body: dict,
    plan_body: dict,
    live_events: list[dict],
    r2_branches: dict | None,
    *,
    results_readable: bool,
    pairing_info: dict | None,
) -> list[dict]:
    """Build the eight factual lineage nodes; absent branch evidence stays a placeholder."""
    rn = run_body.get("nodes") or {}
    r3_node = rn.get("r3_execute") or {}
    ref_node = rn.get("independent_ref") or {}
    tw_node = rn.get("three_way_verify") or {}
    arc_node = rn.get("memo_archive") or {}
    pre_node = rn.get("preflight_recheck") or {}
    trig_info = run_body.get("delegate_trigger") or {}

    state_label = {
        "waiting": "待执行", "ready": "已就绪", "waiting_approval": "等待批准",
        "running": "进行中", "paused": "已暂停", "done": "已完成", "failed": "失败",
        "skipped": "已跳过", "revoked": "已撤销", "expired": "已过期",
        "cancelled": "已取消", "quarantined": "已隔离",
    }

    def _norm_state(value):
        value = value or "waiting"
        return {"complete": "done", "complete_with_warnings": "done", "in_progress": "running"}.get(value, value)

    def _ev_state(evs):
        if not evs:
            return "waiting"
        last = evs[-1].get("status")
        if last in ("failed", "denied", "error", "revoked", "expired", "superseded", "invalidated", "cancelled", "aborted"):
            return "failed"
        if last in ("running", "in_progress", "triggering", "pending"):
            return "running"
        return "done"

    client_all = [
        e for e in live_events
        if e.get("actor") in ("local_client", "antigravity")
        and not str(e.get("action") or "").startswith("collab:")
    ]
    client_exec = [e for e in client_all if e.get("action") == "run-approved"]
    client_evs = client_exec or client_all
    mcp_evs = [e for e in live_events if e.get("actor") == "mcp_delegate"]
    trig_ev = next((e for e in reversed(mcp_evs) if e.get("tool") == "r5_request_execute"), None)

    client_state = _ev_state(client_evs)
    if client_state == "running":
        # A pending intent has not started an execution. Keep its node factual.
        last_status = client_evs[-1].get("status") if client_evs else ""
        if last_status in ("pending", "triggering"):
            client_state = "waiting"
    mcp_state = _ev_state(mcp_evs)
    if not mcp_evs and run_body.get("phase") == "awaiting_delegate":
        allowed = bool(pairing_info and pairing_info.get("allow_execute") and pairing_info.get("state") == "active")
        mcp_state = "ready" if allowed else "waiting_approval"
    if trig_info and not trig_ev:
        mcp_state = "done"
    if trig_ev and trig_ev.get("status") == "done" and trig_ev.get("receipt_id"):
        mcp_state = "done"

    client_out = {
        "waiting": "待确认", "running": "请求处理中", "done": "请求已受理", "failed": "请求未受理或已失效",
    }.get(client_state, state_label.get(client_state, "待确认"))
    if client_evs and client_evs[-1].get("status") == "done" and trig_info:
        client_out = "请求已受理并完成交接"

    mcp_out = {
        "ready": "已授权，等待可信监看窗口确认",
        "waiting_approval": "等待研究者批准并授权本次请求",
        "waiting": "尚未触发",
        "running": "正在请求单次执行",
        "done": "已取得触发回执",
        "failed": "触发未完成",
    }.get(mcp_state, state_label.get(mcp_state, "尚未触发"))
    if trig_ev and trig_ev.get("status") == "failed":
        mcp_out = trig_ev.get("note") or "触发未完成"
    mcp_end = None
    if mcp_state in ("done", "failed"):
        if trig_ev:
            mcp_end = trig_ev.get("at")
        elif mcp_evs:
            mcp_end = mcp_evs[-1].get("at")
        elif trig_info:
            mcp_end = trig_info.get("at")

    # Scheduler state is the actual R5 → R3 → R2 parent phase, not a copy of its children.
    sched_state = _norm_state(pre_node.get("state"))
    if pre_node.get("state") == "done" and r3_node.get("state"):
        sched_state = _norm_state(r3_node.get("state"))
    elif pre_node.get("state") in ("failed", "running"):
        sched_state = _norm_state(pre_node.get("state"))
    if run_body.get("paused") and run_body.get("phase") == "active" and sched_state == "running":
        sched_state = "paused"
    sched_out = {
        "waiting": "等待触发后复核准入",
        "ready": "已就绪，等待放行",
        "running": "R3 → R2 双引擎阶段进行中",
        "paused": "已暂停，进度保持",
        "done": "调度与计算阶段已完成",
        "failed": "调度阶段未通过",
    }.get(sched_state, state_label.get(sched_state, "等待"))
    if sched_state == "failed":
        sched_out = pre_node.get("safe_error") or r3_node.get("safe_error") or "调度阶段未通过"

    # Branch evidence is shown ONLY when the R2 ledger actually contains each branch record.
    def _branch_node(key, label, br):
        has_evidence = isinstance(br, dict) and (
            _norm_state(br.get("state")) != "waiting"
            or bool(br.get("start")) or bool(br.get("end"))
            or br.get("elapsed") is not None or bool(br.get("receipt"))
        )
        if has_evidence:
            bstate = _norm_state(br.get("state"))
            if run_body.get("paused") and bstate == "running":
                bstate = "paused"
            return dict(
                key=key,
                label=label,
                actor="R2 受控执行",
                deps=["argoism_scheduler"],
                parallel_group="r2_dual_engine",
                state=bstate,
                start=br.get("start"),
                end=br.get("end"),
                action="Stata 主估计 · 企业×年份双向固定效应" if key == "stata_main" else "Python 独立复算 · 公司聚类稳健标准误",
                input_ref=(plan_body.get("asset") or {}).get("view_hash", "")[:12] or "—",
                output_status={"done": "分支计算完成", "running": "分支计算中", "paused": "分支已暂停", "failed": "分支失败", "waiting": "等待分支执行"}.get(bstate, state_label.get(bstate, "等待分支")),
                elapsed=br.get("elapsed"),
                version=br.get("version"),
                receipt=br.get("receipt"),
                error=br.get("error") or "",
                has_real_record=True,
                awaiting_record=False,
            )
        return dict(
            key=key,
            label=label,
            actor="R2 受控执行",
            deps=["argoism_scheduler"],
            parallel_group=None,
            state="waiting",
            start=None,
            end=None,
            action="等待 R2 上级记录提供独立分支状态",
            input_ref=(plan_body.get("asset") or {}).get("view_hash", "")[:12] or "—",
            output_status="等待分支记录",
            elapsed=None,
            version=None,
            receipt=None,
            error="",
            has_real_record=False,
            awaiting_record=True,
        )

    st_br = (r2_branches or {}).get("Stata")
    py_br = (r2_branches or {}).get("Python")

    tw_data = (run_body.get("three_way") or {}) if results_readable else {}
    if results_readable and tw_data.get("three_way_match") and tw_data.get("max_abs_diff") is not None:
        tw_out = f"50/50 一致 · 最大绝对差 {tw_data['max_abs_diff']:.2e}"
    elif not results_readable and run_body.get("phase") in ("complete", "complete_with_warnings", "quarantined"):
        tw_out = "核验已完成（数值未授权展示）"
    else:
        tw_state = _norm_state(tw_node.get("state"))
        tw_out = {"waiting": "等待独立参考完成", "running": "正在比对三路结果", "done": "三路核验完成", "failed": "三路核验未通过"}.get(tw_state, state_label.get(tw_state, "等待核验"))

    ref_state = _norm_state(ref_node.get("state"))
    if run_body.get("paused") and ref_state == "running":
        ref_state = "paused"
    ref_out = {"waiting": "等待主估计与复算完成", "running": "独立参考估计中", "paused": "独立参考已暂停", "done": "独立参考估计完成", "failed": "独立参考失败", "skipped": "已跳过"}.get(ref_state, state_label.get(ref_state, "等待参考"))
    arc_state = _norm_state(arc_node.get("state"))
    if arc_state == "done":
        arc_out = "证据已封存 · 未作人工正式接纳"
    elif arc_state == "failed":
        arc_out = "证据归档失败"
    else:
        arc_out = "等待三路比对完成后封存"

    return [
        dict(
            key="antigravity_request",
            label="本机客户端请求",
            actor="本机客户端",
            deps=[],
            parallel_group=None,
            state=client_state,
            start=client_evs[0]["at"] if client_evs else None,
            end=client_evs[-1]["at"] if client_evs and client_state in ("done", "failed") else None,
            action=(client_evs[-1].get("note") or client_evs[-1].get("action")) if client_evs else "等待本机客户端发起查看或执行请求",
            input_ref=(client_evs[-1].get("request_id") or "—")[:12] if client_evs else "—",
            output_status=client_out,
            receipt=None,
            error=client_evs[-1].get("note") if client_evs and client_state == "failed" else "",
            has_real_record=bool(client_evs),
        ),
        dict(
            key="mcp_delegate",
            label="本机受托客户端触发",
            actor="R5 MCP（内存令牌）",
            deps=["antigravity_request"],
            parallel_group=None,
            state=mcp_state,
            start=mcp_evs[0]["at"] if mcp_evs else trig_info.get("at"),
            end=mcp_end,
            action="核对受托范围 → 读取冻结规格 → 请求单次执行",
            input_ref=(pairing_info or {}).get("alias") or (run_body.get("id") or "")[:8],
            output_status=mcp_out,
            receipt=(trig_ev or {}).get("receipt_id") or trig_info.get("receipt_id"),
            error=mcp_evs[-1].get("note") if mcp_evs and mcp_state == "failed" else "",
            has_real_record=bool(mcp_evs or trig_info),
            substeps=[
                dict(tool=e.get("tool") or e.get("action"), status=e.get("status"),
                     status_label=state_label.get(e.get("status"), e.get("status")),
                     at=e.get("at"), receipt_id=e.get("receipt_id"))
                for e in mcp_evs[-8:]
            ],
        ),
        dict(
            key="argoism_scheduler",
            label="Argoism 调度",
            actor="R5 → R3 协调器",
            deps=["mcp_delegate"],
            parallel_group=None,
            state=sched_state,
            start=pre_node.get("start") or r3_node.get("start"),
            end=r3_node.get("end") if sched_state == "done" else (pre_node.get("end") if sched_state == "failed" else None),
            action="复核准入与快照，并单次放行 R3 → R2 执行",
            input_ref=(plan_body.get("frozen_spec_digest") or "")[:12] or "—",
            output_status=sched_out,
            receipt=run_body.get("r3_task_id", "")[:12] or None,
            error=pre_node.get("safe_error") or r3_node.get("safe_error") or "",
            has_real_record=pre_node.get("state") not in (None, "waiting"),
        ),
        _branch_node("stata_main", "Stata 主估计", st_br),
        _branch_node("python_check", "Python 核验", py_br),
        dict(
            key="stata_ref",
            label="独立 Stata 参考",
            actor="AppContainer 沙箱",
            deps=["stata_main", "python_check"],
            parallel_group=None,
            state=ref_state,
            start=ref_node.get("start"),
            end=ref_node.get("end"),
            action="独立参考估计 · 使用原始 13 列投影",
            input_ref=(plan_body.get("ref_do_sha256") or "")[:12] or "—",
            output_status=ref_out,
            receipt=(run_body.get("ref_meta") or {}).get("receipt") if isinstance(run_body.get("ref_meta"), dict) else None,
            elapsed=(run_body.get("ref_meta") or {}).get("elapsed") if isinstance(run_body.get("ref_meta"), dict) else None,
            version=(run_body.get("ref_meta") or {}).get("version") if isinstance(run_body.get("ref_meta"), dict) else None,
            error=ref_node.get("safe_error") or "",
            has_real_record=ref_state != "waiting",
        ),
        dict(
            key="three_way_verify",
            label="三路比对",
            actor="规则核验器",
            deps=["stata_ref"],
            parallel_group=None,
            state=_norm_state(tw_node.get("state")),
            start=tw_node.get("start"),
            end=tw_node.get("end"),
            action="50 项数值矩阵容差比对",
            input_ref="绝对容差 1e-8 · 相对容差 1e-6",
            output_status=tw_out,
            receipt=None,
            error=tw_node.get("safe_error") or "",
            has_real_record=tw_node.get("state") != "waiting",
        ),
        dict(
            key="archive",
            label="证据归档",
            actor="本地账本封存",
            deps=["three_way_verify"],
            parallel_group=None,
            state=arc_state,
            start=arc_node.get("start"),
            end=arc_node.get("end"),
            action="研究备忘录、核验记录与不可变回执封存",
            input_ref=(plan_body.get("asset") or {}).get("snapshot_id", "")[:12] or "—",
            output_status=arc_out,
            receipt=None,
            error=arc_node.get("safe_error") or "",
            has_real_record=arc_state != "waiting",
        ),
    ]
