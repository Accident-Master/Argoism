"""Launch the actual local Codex CLI with ephemeral process-only MCP settings."""
import json
import os
from pathlib import Path
import subprocess
import sys


def invoke(base, token, prompt, output):
    output.mkdir(parents=True, exist_ok=True)
    wire = output / "wire.jsonl"
    if wire.exists():
        raise ValueError("Use a fresh Codex evidence directory")
    args = ["codex", "-a", "never", "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
            "--disable", "apps", "--disable", "mcp_2026_07_28", "--sandbox", "read-only",
            "--skip-git-repo-check", "--json", "--color", "never"]
    settings = {"command": sys.executable, "args": ["tools/codex_stdio_relay.py"],
                "cwd": str(Path.cwd()), "env_vars": ["ARGOISM_DELEGATE_TOKEN", "ARGOISM_URL", "ARGOISM_WIRE_LOG"],
                "required": True, "startup_timeout_sec": 25, "tool_timeout_sec": 35,
                "env.CODEX_MCP_PROTOCOL_VERSION": "2025-11-25"}
    if os.environ.get("ARGOISM_V1_MCP") == "1":
        settings["env.ARGOISM_V1_MCP"]="1"
    if os.environ.get("ARGOISM_V2_MCP")=="1":
        settings["env.ARGOISM_V2_MCP"]="1"
    for key, val in settings.items():
        args.extend(["-c", f"mcp_servers.argoism.{key}={json.dumps(val)}"])
    env = {**os.environ, "ARGOISM_DELEGATE_TOKEN": token, "ARGOISM_URL": base, "ARGOISM_WIRE_LOG": str(wire.resolve())}
    env.pop("DEEPSEEK_API_KEY", None)
    env.pop("OPENAI_API_KEY", None)
    env.pop("CODEX_API_KEY", None)
    timeout = 300
    def safe(value):
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        if value is None:
            return ""
        return value.replace(token, "[REDACTED]").replace(str(Path.home()), "%USERPROFILE%")

    try:
        result = subprocess.run([*args, prompt], env=env, text=True, encoding="utf-8", errors="replace",
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        stdout, stderr, exit_code, timed_out = exc.stdout, exc.stderr, None, True
    else:
        stdout, stderr, exit_code, timed_out = result.stdout, result.stderr, result.returncode, False
    (output / "codex-events.jsonl").write_text(safe(stdout), encoding="utf-8")
    (output / "stderr.log").write_text(safe(stderr), encoding="utf-8")
    (output / "command.json").write_text(json.dumps({"argv": [safe(arg) for arg in args], "prompt": prompt,
        "exit_code": exit_code, "timeout_seconds": timeout, "timed_out": timed_out,
        "codex_version": subprocess.check_output(["codex", "--version"], text=True).strip()},
        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if timed_out:
        raise RuntimeError(f"Codex timed out after {timeout} seconds; see {output}")
    if exit_code:
        raise RuntimeError(f"Codex exited {exit_code}; see {output}")
    return [json.loads(line) for line in wire.read_text("utf-8").splitlines()]
