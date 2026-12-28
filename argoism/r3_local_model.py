"""R3-05: Opt-in local Qwen2.5-0.5B constrained tool router (reuses harness_local.lock & llama-completion).

Strictly sends anonymous counts and controlled enum keys ONLY. Never passes raw rows,
entity names, dataset names, credentials, or host paths. Never silently spoofs model success.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import time

from argoism.core import canonical, digest, now
from argoism import harness_local


def select_aux_tool(observation_brief, menu, *, cancel=None, allow_rule_fallback=True, expected_lock=None):
    """Select one tool from the approved 2-item constrained menu using pinned local Qwen2.5-0.5B."""
    options = list(menu.keys())
    if len(options) != 2:
        only = options[0]
        return dict(
            decision_kind="rule",
            source="rule_single_option",
            selected_tool=only,
            available=menu,
            input_brief=observation_brief,
            fallback_reason=None,
            model_lock=None,
            receipt_hash=digest({"selected": only, "brief": observation_brief, "source": "rule_single_option"}),
        )

    def _rule_fallback(reason):
        pick = options[0] if (observation_brief.get("missing_dropped") or observation_brief.get("singleton_dropped")) else options[1]
        return dict(
            decision_kind="rule_fallback",
            source="rule_fallback",
            selected_tool=pick,
            available=menu,
            input_brief=observation_brief,
            fallback_reason=str(reason)[:160],
            model_lock=None,
            receipt_hash=digest({"selected": pick, "brief": observation_brief, "source": "rule_fallback", "reason": str(reason)[:160]}),
        )

    try:
        model_lock = harness_local.lock()
        if expected_lock and model_lock.get("sha256") != expected_lock.get("sha256"):
            raise RuntimeError("local_model_lock_drift")
        exe, model = harness_local.paths()
    except Exception as err:
        if allow_rule_fallback:
            return _rule_fallback(f"model_unavailable: {err}")
        raise

    request = (
        "Choose one approved read-only diagnostic check for this anonymized summary. "
        "Prefer A when losses or exclusions exist; otherwise prefer B. Return just A or B.\n"
        + canonical(observation_brief)
        + f"\nA: {menu[options[0]]}\nB: {menu[options[1]]}"
    )
    prompt = (
        "<|im_start|>system\nYou route read-only research checks.<|im_end|>\n"
        f"<|im_start|>user\n{request}<|im_end|>\n<|im_start|>assistant\n"
    )
    started = now()
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="argo-r3-qwen-") as folder:
        root = Path(folder)
        (root / "task.txt").write_text(prompt, "utf-8")
        (root / "tools.gbnf").write_text('root ::= "A" | "B"\n', "ascii")
        args = [
            str(exe), "-m", str(model), "--offline", "--color", "off", "-no-cnv",
            "--no-display-prompt", "-f", "task.txt", "--grammar-file", "tools.gbnf",
            "--temp", "0", "--seed", "17", "--no-warmup", "-ngl", "0", "-t", "3", "-c", "1024", "-n", "1",
        ]
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")}
        proc = subprocess.Popen(
            args, cwd=root, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        try:
            while True:
                if cancel and cancel():
                    raise InterruptedError("cancelled")
                try:
                    raw = proc.communicate(timeout=0.08)[0].strip()
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() - t0 > 30:
                        raise TimeoutError("qwen_timeout")
        except Exception as err:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if isinstance(err, InterruptedError):
                raise
            if allow_rule_fallback:
                return _rule_fallback(f"model_exec_error: {err}")
            raise
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
    if proc.returncode != 0 or raw not in (b"A", b"B"):
        if allow_rule_fallback:
            return _rule_fallback(f"invalid_model_output rc={proc.returncode}")
        raise RuntimeError("本机模型未返回有效工具编号")

    token = raw.decode("ascii")
    selected = options[int(token == "B")]
    rec = dict(
        decision_kind="model_assisted",
        source="local_qwen",
        selected_tool=selected,
        token=token,
        available=menu,
        input_brief=observation_brief,
        fallback_reason=None,
        model_lock=model_lock,
        start=started,
        end=now(),
        elapsed_ms=elapsed_ms,
    )
    rec["receipt_hash"] = digest({k: v for k, v in rec.items() if k not in ("elapsed_ms", "start", "end")})
    return rec
