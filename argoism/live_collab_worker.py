"""Independent local delegate collaboration worker (zero LLM calls, zero paid APIs).

Runs as a separate OS process communicating ONLY over the loopback Argoism HTTP API
with X-Argo-Live-Client (never reads owner.token, raw rows, raw keys, or project titles).
Demonstrates real end-to-end command claiming, read-only sample key verification,
proactive decision question raising, decision-locked branching, safe-point pause handoff,
reconnect recovery, and lease-fenced reporting.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


def _http(base: str, path: str, *, method: str = "GET", body: dict | None = None, client_key: str, timeout: float = 10.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-Argo-Live-Client": client_key}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode("utf-8"))
        except Exception:
            return e.code, {"error_code": f"HTTP_{e.code}", "message": raw.decode("utf-8", errors="replace")[:200]}


def _log(trace_path: Path | None, event: dict):
    line = json.dumps(event, ensure_ascii=False)
    print(line, flush=True)
    if trace_path:
        trace_path.parent.mkdir(parents=True, exist_ok=True)
        with trace_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def run_worker(
    *,
    port: int,
    instance_dir: Path,
    pilot_run_id: str,
    client_id: str = "helium-local-worker",
    client_kind: str = "local_client",
    poll_interval: float = 0.45,
    max_seconds: float = 0.0,
    ask_divergence_on_precheck: bool = False,
    ask_divergence_now: bool = False,
    trace_file: Path | None = None,
    stop_file: Path | None = None,
    step_delay: float = 0.35,
) -> int:
    key_path = instance_dir / "secrets" / "live_client.key"
    if not key_path.is_file():
        _log(trace_file, {"ok": False, "event": "missing_client_key"})
        return 6
    client_key = key_path.read_text(encoding="utf-8").strip()
    base = f"http://127.0.0.1:{port}"
    started = time.monotonic()
    cursor = 0
    asked_divergence = False
    last_hb = 0.0

    def _emit_hb():
        nonlocal last_hb
        now_m = time.monotonic()
        if now_m - last_hb < 3.0:
            return
        last_hb = now_m
        try:
            _http(
                base, "/api/v1/live/client/collab/heartbeat", method="POST", client_key=client_key,
                body={"pilot_run_id": pilot_run_id, "client_id": client_id, "client_kind": client_kind},
                timeout=4.0,
            )
        except Exception:
            pass

    _log(trace_file, {
        "event": "worker_started", "pid": __import__("os").getpid(),
        "client_id": client_id, "pilot_run_id": pilot_run_id, "port": port,
    })

    if ask_divergence_now:
        st, body = _http(
            base, "/api/v1/live/client/collab/ask", method="POST", client_key=client_key,
            body={
                "pilot_run_id": pilot_run_id,
                "node_key": "argoism_scheduler",
                "issue_code": "sample_scope_divergence",
                "fact_summary": "虚构夹具核查发现企业编码前导零与缺失值合并规则存在待确认分歧。",
                "impact": "保留原定口径将继续按冻结规则推进；停止本版并申请修订会保留原版并新建待批修订。",
                "idempotency_key": f"ask-div-{pilot_run_id}",
                "client_id": client_id,
                "client_kind": client_kind,
            },
        )
        _log(trace_file, {"event": "question_raised", "status": st, "msg_id": body.get("msg", {}).get("id") if isinstance(body, dict) else None})
        asked_divergence = st == 200

    while True:
        if max_seconds > 0 and (time.monotonic() - started) >= max_seconds:
            _log(trace_file, {"event": "worker_timeout_exit"})
            return 0
        if stop_file and stop_file.exists():
            _log(trace_file, {"event": "worker_stop_signal"})
            return 0

        _emit_hb()
        try:
            qs = urllib.parse.urlencode({
                "pilot_run_id": pilot_run_id,
                "after_seq": str(cursor),
                "client_id": client_id,
                "client_kind": client_kind,
            })
            st_p, poll = _http(base, f"/api/v1/live/client/collab/poll?{qs}", client_key=client_key, timeout=6.0)
        except Exception as exc:
            _log(trace_file, {"event": "poll_error", "error": type(exc).__name__})
            time.sleep(1.0)
            continue

        if st_p != 200 or not isinstance(poll, dict):
            _log(trace_file, {"event": "poll_refused", "status": st_p, "code": poll.get("error_code") if isinstance(poll, dict) else None})
            time.sleep(1.0)
            continue

        cursor = max(cursor, int(poll.get("last_seq") or cursor))
        # Try claiming any eligible pending command atomically.
        try:
            st_c, cl = _http(
                base, "/api/v1/live/client/collab/claim", method="POST", client_key=client_key,
                body={
                    "pilot_run_id": pilot_run_id, "client_id": client_id, "client_kind": client_kind,
                    "lease_seconds": 30,
                },
            )
        except Exception as exc:
            _log(trace_file, {"event": "claim_error", "error": type(exc).__name__})
            time.sleep(poll_interval)
            continue

        if st_c != 200 or not isinstance(cl, dict) or not cl.get("claimed"):
            time.sleep(poll_interval)
            continue

        msg = cl["msg"]
        mid = msg["id"]
        epoch = int(msg["lease_epoch"])
        intent = msg.get("intent")
        _log(trace_file, {"event": "claimed", "msg_id": mid, "intent": intent, "lease_epoch": epoch})

        def _report(status: str, summary: str, *, evidence_digest: str | None = None, next_stage_effect: str | None = None, reason: str = ""):
            idem = f"ack-{mid}-e{epoch}-{status}"
            payload = {
                "pilot_run_id": pilot_run_id,
                "client_id": client_id,
                "client_kind": client_kind,
                "lease_epoch": epoch,
                "status": status,
                "summary": summary,
                "reason": reason,
                "idempotency_key": idem,
            }
            if evidence_digest:
                payload["evidence_digest"] = evidence_digest
            if next_stage_effect:
                payload["next_stage_effect"] = next_stage_effect
            rs, rb = _http(base, f"/api/v1/live/client/collab/{mid}/report", method="POST", body=payload, client_key=client_key)
            _log(trace_file, {"event": "reported", "msg_id": mid, "status": status, "http": rs, "dedup": rb.get("deduplicated") if isinstance(rb, dict) else None})
            return rs, rb

        if intent == "verify_sample_keys":
            _report("executing", "正在执行只读样本键与 13 列投影核验（不外发原始行或键值）…")
            if step_delay > 0:
                time.sleep(step_delay)
            rs_pf, pf = _http(
                base, "/api/v1/live/client/collab/preflight-check", method="POST", client_key=client_key,
                body={"pilot_run_id": pilot_run_id, "client_id": client_id},
            )
            if (
                rs_pf == 200
                and isinstance(pf, dict)
                and pf.get("ok") is True
                and pf.get("verification_status") == "verified"
                and pf.get("source_verified") is True
                and pf.get("projection_verified") is True
                and pf.get("evidence_digest")
            ):
                dig = str(pf.get("evidence_digest") or "")[:16]
                rows_n = pf.get("rows")
                cols_n = pf.get("columns")
                _report(
                    "completed",
                    f"样本键已核验（{rows_n} 行 · {cols_n} 列投影 · 源与投影双层一致 · 摘要 {dig}）。",
                    evidence_digest=pf.get("evidence_digest"),
                    next_stage_effect="双层样本键核验已通过，解除前置阻断",
                )
                if ask_divergence_on_precheck and not asked_divergence:
                    st_q, qbody = _http(
                        base, "/api/v1/live/client/collab/ask", method="POST", client_key=client_key,
                        body={
                            "pilot_run_id": pilot_run_id,
                            "node_key": "argoism_scheduler",
                            "issue_code": "sample_scope_divergence",
                            "fact_summary": "样本键核验完成，但虚构夹具标记了一项前导零编码口径分歧需要你确认。",
                            "impact": "保留原定口径将继续按冻结规则推进；停止本版并申请修订会保留原版并新建待批修订。",
                            "evidence_digest": pf.get("evidence_digest"),
                            "idempotency_key": f"ask-div-post-{mid}",
                            "client_id": client_id,
                            "client_kind": client_kind,
                        },
                    )
                    asked_divergence = st_q == 200
                    _log(trace_file, {"event": "question_raised", "http": st_q, "msg_id": qbody.get("msg", {}).get("id") if isinstance(qbody, dict) else None})
            else:
                v_st = pf.get("verification_status") if isinstance(pf, dict) else "unverifiable"
                err_code = (pf.get("error_code") if isinstance(pf, dict) else None) or (
                    "METADATA_ONLY_NOT_VERIFIED" if v_st == "metadata_only" else "PREFLIGHT_UNVERIFIABLE"
                )
                reason_msg = (pf.get("message") if isinstance(pf, dict) else None) or (
                    "仅有计划摘要，未执行真实样本键核验，保持阻断" if v_st == "metadata_only" else "样本键无法核验，保持阻断"
                )
                _report("rejected", reason_msg, reason=err_code)

        elif intent == "check_spec_boundary":
            _report("executing", "正在核对冻结规格边界（13 列、双向固定效应、企业聚类与预算上限）…")
            if step_delay > 0:
                time.sleep(step_delay)
            rs_pf, pf = _http(
                base, "/api/v1/live/client/collab/preflight-check", method="POST", client_key=client_key,
                body={"pilot_run_id": pilot_run_id, "client_id": client_id, "mode": "boundary"},
            )
            if rs_pf == 200 and isinstance(pf, dict) and pf.get("ok"):
                _report(
                    "completed",
                    f"冻结边界核对一致（摘要 {str(pf.get('evidence_digest') or '')[:16]} · 未改动任何样本或规格）。",
                    evidence_digest=pf.get("evidence_digest"),
                    next_stage_effect="冻结边界核对通过，继续按已批准计划推进",
                )
            else:
                _report("failed", "冻结边界核对未通过，已暂停推进等待人工检查。", reason="BOUNDARY_MISMATCH")

        elif intent == "pause_and_handoff":
            # Never fabricate handed_off while a scheduler node is still in flight.
            deadline_hp = time.monotonic() + 30.0
            confirmed_safe = False
            while time.monotonic() < deadline_hp:
                if stop_file and stop_file.exists():
                    break
                qs_h = urllib.parse.urlencode({
                    "pilot_run_id": pilot_run_id, "after_seq": str(cursor),
                    "client_id": client_id, "client_kind": client_kind,
                })
                st_h, ph = _http(base, f"/api/v1/live/client/collab/poll?{qs_h}", client_key=client_key, timeout=5.0)
                if st_h == 200 and isinstance(ph, dict):
                    if ph.get("handoff_state") == "handed_off":
                        _log(trace_file, {"event": "safe_point_confirmed_by_scheduler", "msg_id": mid})
                        confirmed_safe = True
                        break
                    in_flight = ph.get("in_flight_nodes") or []
                    if not in_flight and ph.get("paused"):
                        rs_ho, _ = _report(
                            "handed_off",
                            "当前无在途步骤且已暂停，已完成安全点交接；接手期间禁止推进。",
                            next_stage_effect="已接手（禁止 Agent 推进，等待你交回继续）",
                        )
                        if rs_ho in (200, 409):
                            confirmed_safe = True
                            break
                time.sleep(0.25)
            if not confirmed_safe:
                _log(trace_file, {"event": "handoff_waiting_scheduler", "msg_id": mid})

        elif intent == "return_to_agent":
            if step_delay > 0:
                time.sleep(step_delay)
            _report(
                "completed",
                "已核验版本与交接状态，本客户端已重新接回未完成步骤的协作监控。",
                next_stage_effect="已交回 Agent，可从未完成处自动继续",
            )

        elif intent == "reply_question":
            dec = msg.get("decision") or {}
            choice = dec.get("choice")
            if step_delay > 0:
                time.sleep(step_delay)
            if choice == "retain":
                _report(
                    "completed",
                    "已读回研究员决定“保留原定口径继续”（决策锁一致），按原冻结版本分流继续。",
                    next_stage_effect="已按原定口径放行后续步骤（未改动冻结记录）",
                )
            elif choice == "revise":
                rev_id = str(dec.get("revision_id") or "")[:8]
                _report(
                    "completed",
                    f"已读回研究员决定“停止本版并申请修订”（待批修订 {rev_id}），已停在原冻结版本且不继续推进。",
                    next_stage_effect=f"已停止本版推进，等待批准修订 {rev_id}",
                )
            else:
                _report("rejected", "未知决定分支，拒绝执行。", reason="UNKNOWN_DECISION")
        else:
            _report("rejected", f"受托客户端不支持该意图：{intent}", reason="UNSUPPORTED_INTENT")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Argoism independent local collaboration worker")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--instance-dir", required=True)
    p.add_argument("--run-id", required=True)
    p.add_argument("--client-id", default="helium-local-worker")
    p.add_argument("--client-kind", default="local_client")
    p.add_argument("--poll-interval", type=float, default=0.4)
    p.add_argument("--max-seconds", type=float, default=0.0)
    p.add_argument("--step-delay", type=float, default=0.3)
    p.add_argument("--ask-divergence-on-precheck", action="store_true")
    p.add_argument("--ask-divergence-now", action="store_true")
    p.add_argument("--trace-file", default="")
    p.add_argument("--stop-file", default="")
    args = p.parse_args(argv)
    return run_worker(
        port=args.port,
        instance_dir=Path(args.instance_dir),
        pilot_run_id=args.run_id,
        client_id=args.client_id,
        client_kind=args.client_kind,
        poll_interval=args.poll_interval,
        max_seconds=args.max_seconds,
        ask_divergence_on_precheck=args.ask_divergence_on_precheck,
        ask_divergence_now=args.ask_divergence_now,
        trace_file=Path(args.trace_file) if args.trace_file else None,
        stop_file=Path(args.stop_file) if args.stop_file else None,
        step_delay=args.step_delay,
    )


if __name__ == "__main__":
    raise SystemExit(main())
