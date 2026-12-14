"""Run one release registry and a combined rerun against one clean product revision."""
import argparse
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid


def git(*args):
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8").strip()


def timestamp():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def npm_version(cli_path):
    if cli_path:
        cli = Path(cli_path).resolve()
        if not cli.is_file():
            raise ValueError("The npm CLI script does not exist")
        command = ["node", str(cli)]
    else:
        executable = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not executable:
            raise ValueError("npm is unavailable. Pass --npm-cli with the path to npm-cli.js")
        command = [executable]
    return subprocess.check_output([*command, "--version"], text=True, encoding="utf-8").strip()


def execute(nodes, out, *, environment, commit):
    out.mkdir(parents=True, exist_ok=False)
    command = [sys.executable, "-m", "pytest", "-q", *nodes]
    started, start_clock = timestamp(), time.monotonic()
    with tempfile.TemporaryDirectory(prefix="argoism-a1-run-") as temp:
        runtime = Path(temp)
        env = {**os.environ, "PYTHONUTF8": "1", "ARGOISM_RELEASE_EVIDENCE": "1", "PYTEST_ADDOPTS":
               "-s --basetemp " + shlex.quote((runtime / "pytest").as_posix())}
        env.pop("PYTEST_PLUGINS", None)
        if os.environ.get("ARGOISM_GROUP_REPORT") == "1":
            command.extend(["--junitxml",str(out.resolve()/"cases.xml")])
        completed = subprocess.run(command, check=False, capture_output=True,
                                   encoding="utf-8", errors="replace", env=env)
        def redact(text):
            for path, name in [(runtime, "%TEST_TEMP%"), (Path.cwd(), "%PRODUCT_CHECKOUT%"), (Path.home(), "%USERPROFILE%")]:
                text = text.replace(json.dumps(str(path), ensure_ascii=False)[1:-1], name)
                text = text.replace(str(path), name).replace(path.as_posix(), name)
            # Owner and delegate tokens use token_urlsafe(32). Tracebacks may
            # print argument values even when subprocess commands omit tokens.
            return re.sub(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])", "[REDACTED]", text)

        (out / "pytest.log").write_text(redact(completed.stdout + "\n" + completed.stderr), encoding="utf-8")
        collected = []
        for path in (runtime / "pytest").rglob("*"):
            if path.is_file() and path.name in {"server.log", "b1-server.log", "b2-server.log", "restored.log", "after-import-restart.log",
                                                "b3-server.log", "upgrade-0.log", "upgrade-1.log",
                                                "race.log", "interrupted.log", "restarted.log", "benchmark.log", "after-object.json"}:
                target = out / "service" / path.relative_to(runtime / "pytest")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(redact(path.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
                collected.append(target.relative_to(out).as_posix())
        for artifact in (runtime / "pytest").rglob("*-evidence"):
            group = {"a10-evidence": "a10", "b1-evidence": "workbench", "b2-evidence": "stata",
                     "b3-evidence":"formats", "b4-evidence":"research","b5-evidence":"mixed","b6-evidence":"team"}.get(artifact.name)
            if group is None or not artifact.is_dir():
                continue
            for path in artifact.rglob("*"):
                if not path.is_file():
                    continue
                target = out / group / path.relative_to(artifact)
                target.parent.mkdir(parents=True, exist_ok=True)
                if path.suffix == ".png":
                    target.write_bytes(path.read_bytes())
                else:
                    target.write_text(redact(path.read_text(encoding="utf-8")), encoding="utf-8")
                collected.append(target.relative_to(out).as_posix())
    passed = re.findall(r"(?:^|, )([0-9]+) passed(?=, | in )", completed.stdout, flags=re.MULTILINE)
    passed_count = int(passed[-1]) if passed else 0
    counts = re.findall(r"(?m)^ARGOISM_RELEASE_COLLECTED=([0-9]+)$", completed.stdout)
    collected_count = int(counts[-1]) if counts else 0
    exact_passes = collected_count == passed_count == len(nodes)
    row = {"status": "passed" if completed.returncode == 0 and exact_passes else "failed", "commit": commit,
           "argv": ["%PRODUCT_CHECKOUT%/" + Path(sys.executable).relative_to(Path.cwd()).as_posix(), *command[1:]],
           "env_overrides": {"PYTHONUTF8": "1", "ARGOISM_RELEASE_EVIDENCE": "1",
                             "PYTEST_ADDOPTS": "-s --basetemp %TEST_TEMP%/pytest"},
           "cwd": "%PRODUCT_CHECKOUT%", "started_at": started, "ended_at": timestamp(),
           "elapsed_seconds": round(time.monotonic() - start_clock, 3), "exit_code": completed.returncode,
           "selected_count": len(nodes), "collected_count": collected_count, "passed_count": passed_count,
           "environment": environment, "artifacts": ["pytest.log", *sorted(set(collected))]}
    (out / "execution.json").write_text(json.dumps(row, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return row


def main(*, full=False, b1=False, b2=False, b3=False, b4=False):
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True, help="Evidence root containing the P0a directory")
    parser.add_argument("--npm-cli", type=Path, help="Run this npm-cli.js with Node instead of finding npm on PATH")
    args = parser.parse_args()
    checkout = Path.cwd()
    if Path(sys.prefix).resolve() != (checkout / ".venv").resolve():
        parser.error("Run with the project .venv from the product root")
    if git("status", "--porcelain"):
        parser.error("Use a clean product checkout")
    registry = json.loads(args.registry.read_text(encoding="utf-8"))
    nodes = []
    count = 10 if b4 else 9 if b3 else 6 if b2 else 4 if b1 else 10 if full else 5
    prefix = "B4" if b4 else "B3" if b3 else "B2" if b2 else "CA" if b1 else "A"
    selected = registry["tests"][:count]
    assert [row["id"] for row in selected] == [f"{prefix}-{i:02}" for i in range(1, count+1)]
    for row in selected:
        python, dash_m, pytest, quiet, node = shlex.split(row["command"])
        assert (python, dash_m, pytest, quiet) == ("python", "-m", "pytest", "-q")
        nodes.append(node)
    commit = git("rev-parse", "HEAD")
    git_version = git("--version")
    environment = {"platform": platform.platform(), "python": platform.python_version(), "python_venv": ".venv",
                   "architecture": platform.machine(), "sqlite": sqlite3.sqlite_version, "git": git_version,
                   "dependencies": {name: version(name) for name in ("dvc", "alembic", "sqlalchemy", "fastapi",
                                                                       "uvicorn", "pydantic", "pytest", "mcp", "typer")},
                   "lock_sha256": sha256(Path("uv.lock").read_bytes()).hexdigest()}
    if b3 or b4:
        environment["frontend_lock_sha256"] = sha256(Path("frontend/package-lock.json").read_bytes()).hexdigest()
        environment["dependencies"].update({name: version(name) for name in ("defusedxml","openpyxl","pyarrow")})
    if full or b1 or b2 or b3 or b4:
        try:
            environment["npm"] = npm_version(args.npm_cli)
        except ValueError as error:
            parser.error(str(error))
        for tool in ("node", "codex") if full else ("node",):
            environment[tool] = subprocess.check_output([tool, "--version"], text=True, encoding="utf-8").strip()
    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    results = []
    for registry_item, node in zip(selected, nodes, strict=True):
        assert git("rev-parse", "HEAD") == commit and not git("status", "--porcelain")
        relative_path = (Path(registry_item["evidence_path"]).relative_to("evidence") / run)
        row = execute([node], args.evidence / relative_path, environment=environment, commit=commit)
        row.update(id=registry_item["id"], registry_command=registry_item["command"],
                   evidence_path=(Path("evidence") / relative_path).as_posix())
        results.append(row)
        print(registry_item["id"], row["status"], row["exit_code"], row["elapsed_seconds"], flush=True)
    aggregate_path = Path("P0b/B4/Release" if b4 else "P0b/B3/Release" if b3 else "P0b/B2/Release" if b2 else
                          "P0b/B1/Release" if b1 else "P0a/Release" if full else "P0a/A1") / run
    assert git("rev-parse", "HEAD") == commit and not git("status", "--porcelain")
    aggregate = execute(nodes, args.evidence / aggregate_path, environment=environment, commit=commit)
    assert git("rev-parse", "HEAD") == commit and not git("status", "--porcelain")
    aggregate["evidence_path"] = (Path("evidence") / aggregate_path).as_posix()
    succeeded = aggregate["status"] == "passed" and all(row["status"] == "passed" for row in results)
    milestone = "P0b-B4" if b4 else "P0b-B3" if b3 else "P0b-B2" if b2 else "P0b-B1" if b1 else "P0a" if full else "P0a-A1"
    record = {"schema_version": 1, "milestone": milestone, "run_id": run, "commit": commit,
              "status": "passed" if succeeded else "failed", "tests": results, "combined_rerun": aggregate}
    target = args.evidence / aggregate_path / "results.json"
    target.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("combined", aggregate["status"], aggregate["exit_code"], aggregate["elapsed_seconds"], target, flush=True)
    return int(not succeeded)


if __name__ == "__main__":
    raise SystemExit(main())
