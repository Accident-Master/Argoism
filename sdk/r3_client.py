"""Versioned R3 local SDK client. Uses a task-scoped R3 delegate token only (never Owner secret)."""
from urllib.parse import urlsplit
import uuid

import requests


class R3Client:
    def __init__(self, base_url, delegate_token, task_id):
        u = urlsplit(base_url)
        if u.scheme != "http" or u.hostname != "127.0.0.1" or u.path.rstrip("/") != "/api/v1" or u.username or u.query or u.fragment:
            raise ValueError("Expected loopback Argoism API URL (http://127.0.0.1:<port>/api/v1)")
        if not delegate_token:
            raise ValueError("R3 delegate token required")
        self.base = base_url.rstrip("/") + "/r3/delegate/tasks/" + str(uuid.UUID(task_id))
        self.task_id = str(uuid.UUID(task_id))
        self.http = requests.Session()
        self.http.trust_env = False
        self.http.headers.update(Authorization="Bearer " + delegate_token)

    def status(self, after=0):
        res = self.http.get(f"{self.base}?after={int(after)}", timeout=15, allow_redirects=False)
        res.raise_for_status()
        return res.json()

    def claim(self, node, idempotency_key=None):
        res = self.http.post(
            f"{self.base}/claim",
            json={"node": node},
            headers={"Idempotency-Key": idempotency_key or str(uuid.uuid4())},
            timeout=15, allow_redirects=False,
        )
        res.raise_for_status()
        return res.json()

    def submit_choice(self, node, tool, reason="", idempotency_key=None):
        res = self.http.post(
            f"{self.base}/submit",
            json={"node": node, "tool": tool, "reason": reason},
            headers={"Idempotency-Key": idempotency_key or str(uuid.uuid4())},
            timeout=15, allow_redirects=False,
        )
        res.raise_for_status()
        return res.json()

    def report(self):
        res = self.http.get(f"{self.base}/report", timeout=15, allow_redirects=False)
        res.raise_for_status()
        return res.json()

    def cancel(self, idempotency_key=None):
        res = self.http.post(
            f"{self.base}/cancel",
            json={},
            headers={"Idempotency-Key": idempotency_key or str(uuid.uuid4())},
            timeout=15, allow_redirects=False,
        )
        res.raise_for_status()
        return res.json()
