from contextlib import contextmanager
from pathlib import Path
import os
import re
import subprocess
import sys
import time
from uuid import uuid4

import pytest
import requests


def pytest_collection_finish(session):
    if os.environ.get("ARGOISM_RELEASE_EVIDENCE") == "1":
        print(f"ARGOISM_RELEASE_COLLECTED={len(session.items)}", flush=True)


class Client:
    def __init__(self, base, root, process):
        self.base = base
        self.root = root
        self.process = process
        self.token = (root / "owner.token").read_text(encoding="ascii")
        self.http = requests.Session()
        self.http.trust_env = False

    def request(self, method, path, *, token=True, key=None, **kw):
        auth = self.token if token is True else token
        headers = {"Authorization": f"Bearer {auth}"} if auth else {}
        if method == "POST":
            if key is None and path == "/runs":
                key = kw.get("json", {}).get("idempotency_key")
            headers["Idempotency-Key"] = key or str(uuid4())
        return self.http.request(method, self.base + path, timeout=120, headers=headers, **kw)

    def init(self, key="first-space"):
        response = self.request("POST", "/spaces/init", token=(self.root / "team.schema").is_file(), key=key,
                                json={"space_name": "虚构研究空间"})
        assert response.status_code == 200, response.text
        return response.json()


@contextmanager
def start(root, log, *, command=None, cwd=None, environment=None):
    root.mkdir(exist_ok=True)
    env = os.environ.copy()
    for name in ["OPENAI_API_KEY", "CODEX_API_KEY", "DATABASE_URL", "PGHOST"]:
        env.pop(name, None)
    env.update(environment or {})
    if command is None:
        command = [sys.executable, "-m", "argoism", "serve", "--instance", str(root), "--port", "0"]
    with log.open("wb") as output:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and process.poll() is None:
            match = re.search(r"Uvicorn running on http://127\.0\.0\.1:(\d+)",
                              log.read_text(encoding="utf-8", errors="replace"))
            if match:
                break
            time.sleep(0.05)
        else:
            pytest.fail(f"Service did not start: {log.read_text(encoding='utf-8', errors='replace')}")
        yield Client(f"http://127.0.0.1:{match[1]}/api/v1", root, process)
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)


@pytest.fixture
def service(tmp_path):
    with start(tmp_path / "empty-instance", tmp_path / "server.log") as client:
        yield client

