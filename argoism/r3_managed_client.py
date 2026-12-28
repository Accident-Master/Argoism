"""R3-05: Isolated managed subprocess client for constrained auxiliary tool selection.

Runs in an isolated child process (`python -I -X utf8`) with zero Owner credentials,
zero network access, and zero arbitrary command/code execution. Host validates every proposal
and executes the selected read-only tool itself.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from argoism.core import canonical, digest, now

_MANAGED_WORKER = r'''
import json
import sys

def main():
    pkt = json.loads(sys.stdin.readline())
    brief = pkt.get("brief") or {}
    menu = pkt.get("menu") or {}
    options = list(menu.keys())
    if not options:
        sys.stderr.write("empty_menu\n")
        return 2
    # Deterministic observation-driven selection within the approved 2-item menu
    if brief.get("method_kind") == "twfe":
        if (brief.get("missing_dropped") or 0) > 0 or (brief.get("singleton_dropped") or 0) > 0:
            selected = "reconcile_missing_and_singletons" if "reconcile_missing_and_singletons" in menu else options[0]
            reason = "observed_missing_or_singleton_losses"
        else:
            selected = "verify_dual_engine_sample_summary" if "verify_dual_engine_sample_summary" in menu else options[-1]
            reason = "clean_sample_verify_dual_engine_summary"
    else:
        if (brief.get("tied_x_pairs_excluded") or 0) > 0:
            selected = "audit_sen_pair_coverage" if "audit_sen_pair_coverage" in menu else options[0]
            reason = "observed_tied_x_pairs"
        else:
            selected = "summarize_sen_distribution" if "summarize_sen_distribution" in menu else options[-1]
            reason = "inspect_sen_distribution_spread"
    sys.stdout.write(json.dumps({
        "action": "select_aux_tool",
        "tool": selected,
        "reason": reason,
    }, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0

if __name__ == "__main__":
    sys.exit(main())
'''


def run_managed_aux_client(observation_brief, menu, *, timeout_seconds=15):
    """Spawn isolated managed client process, receive structured proposal, and validate against approved menu."""
    started = now()
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="argo-r3-managed-") as td:
        root = Path(td)
        script = root / "managed_client.py"
        script.write_text(_MANAGED_WORKER, "utf-8")
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")}
        payload = canonical({"brief": observation_brief, "menu": menu}) + "\n"
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-X", "utf8", str(script)],
            cwd=str(root), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        try:
            out_bytes, _ = proc.communicate(payload.encode("utf-8"), timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise TimeoutError("托管客户端超时")
    elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
    if proc.returncode != 0 or not out_bytes.strip():
        raise RuntimeError(f"托管客户端异常退出（rc={proc.returncode}）")
    proposal = json.loads(out_bytes.decode("utf-8").splitlines()[0])
    if proposal.get("action") != "select_aux_tool" or proposal.get("tool") not in menu:
        raise ValueError("托管客户端返回了未获准的动作或工具")
    rec = dict(
        decision_kind="managed_client",
        source="managed_subprocess",
        selected_tool=proposal["tool"],
        reason=proposal.get("reason"),
        available=menu,
        input_brief=observation_brief,
        pid=proc.pid,
        exit_code=proc.returncode,
        start=started,
        end=now(),
        elapsed_ms=elapsed_ms,
        model_lock=None,
        fallback_reason=None,
    )
    rec["receipt_hash"] = digest({k: v for k, v in rec.items() if k not in ("elapsed_ms", "pid", "start", "end")})
    return rec
