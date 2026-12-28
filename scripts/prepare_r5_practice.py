"""Prepare an isolated synthetic A0 practice instance for Argoism R5 (SPEC-01/TFP_LP-PILOT).

NEVER touches real data, NEVER reads expected answers, NEVER pre-runs estimation!
"""
import argparse
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import urllib.request
import uuid

import uvicorn

from argoism import r5_contracts as r5c
from argoism.api import create_app
from argoism.core import now
from tests.test_r2_stage2_twfe import STANDARD_UNITS

DEFAULT_FIXTURE = Path(__file__).resolve().parents[2] / "prep" / "R5" / "R5-SYNTHETIC-ONLY.csv"


def _http(base_url, method, path, body=None, token=None, key=None):
    hdr = {}
    if token:
        hdr["Authorization"] = f"Bearer {token}"
    if key or method == "POST":
        hdr["Idempotency-Key"] = key or str(uuid.uuid4())
    data = json.dumps(body).encode("utf-8") if body is not None else None
    if data is not None:
        hdr["Content-Type"] = "application/json"
    req = urllib.request.Request(base_url + path, data=data, headers=hdr, method=method)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _upload_csv(base_url, token, name, filename, raw_bytes, key_fields, units=None):
    boundary = "----ArgoR5PrepBoundary"
    mp = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        f"Content-Type: text/csv\r\n\r\n"
    ).encode("utf-8") + raw_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/uploads/stage?access_tier=A0&synthetic=true",
        data=mp,
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": str(uuid.uuid4()),
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        tok = json.loads(resp.read().decode("utf-8"))["file_token"]
    col_meta = {k: {"unit": v} for k, v in (units or {}).items()}
    return _http(base_url, "POST", "/datasets/import", {
        "file_token": tok, "name": name, "data_layer": "D1", "access_tier": "A0",
        "synthetic": True, "grain": "panel", "key_spec": {"key_fields": key_fields},
        "source_note": "R5 synthetic A0 full-scale practice fixture (NON-REAL)", "columns_meta": col_meta,
    }, token=token)


def prepare(instance_dir: Path, fixture_csv: Path, *, ttl_seconds: int = 7200):
    if not fixture_csv.is_file():
        raise FileNotFoundError(f"未找到虚构练习 CSV：{fixture_csv}")
    raw = fixture_csv.read_bytes()
    instance_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(instance_dir)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thr = threading.Thread(target=srv.run, daemon=True)
    thr.start()
    try:
        deadline = time.monotonic() + 15
        while not srv.started and time.monotonic() < deadline:
            time.sleep(0.05)
        base_url = f"http://127.0.0.1:{port}/api/v1"
        init = _http(base_url, "POST", "/spaces/init", {"space_name": "R5 虚构面板练习空间"})
        owner_id = init["owner_id"]
        owner_tok = (instance_dir / "owner.token").read_text("utf-8").strip()
        _http(base_url, "POST", "/research-v3", {"action": "install"}, token=owner_tok)

        ds = _upload_csv(
            base_url, owner_tok, "R5 虚构企业面板（同规模练习）", fixture_csv.name,
            raw, ["code", "year"], STANDARD_UNITS,
        )
        sess = _http(base_url, "POST", "/sessions", {
            "purpose": "R5 SPEC-01/TFP_LP-PILOT synthetic practice",
            "bindings": [{"dataset_id": ds["dataset_id"], "snapshot_id": ds["snapshot_id"]}],
        }, token=owner_tok)
        gr = _http(base_url, "POST", "/grants", {
            "principal_id": owner_id, "session_id": sess["session_id"], "snapshot_id": ds["snapshot_id"],
            "capability": "compute",
            "selector": {"columns": list(r5c.ALLOWED_13), "key_filters": [],
                         "purpose": "R5 SPEC-01/TFP_LP-PILOT synthetic practice", "destination": "local"},
            "purpose": "R5 SPEC-01/TFP_LP-PILOT synthetic practice",
            "destination": "local", "expires_at": now(ttl_seconds),
        }, token=owner_tok)

        proj = _http(base_url, "POST", "/r4/projects", {
            "title": "SPEC-01 · TFP_LP 面板研究试验（虚构 A0）",
            "question": "使用虚构同规模企业面板验证双向固定效应、三路核验与受限 Agent 执行链路；真实 D02 尚未授权。",
        }, token=owner_tok)
        pid = proj["id"]
        _http(base_url, "POST", f"/r4/projects/{pid}/sources/snapshot", {"snapshot_id": ds["snapshot_id"]}, token=owner_tok)
        _http(base_url, "POST", f"/r5/projects/{pid}/pilots", {"batch_kind": "synthetic_practice"}, token=owner_tok)

        return dict(
            instance_dir=str(instance_dir),
            owner_token_file=str(instance_dir / "owner.token"),
            project_id=pid,
            dataset_id=ds["dataset_id"],
            snapshot_id=ds["snapshot_id"],
            session_id=sess["session_id"],
            grant_id=gr["grant_id"],
            real_path_started=False,
            note="仅准备虚构 A0 练习环境，未预跑任何估计；启动后打开「研究项目 → 面板研究试验」。",
        )
    finally:
        srv.should_exit = True
        thr.join(5)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--instance-dir", default="")
    p.add_argument("--fixture", default=str(DEFAULT_FIXTURE))
    args = p.parse_args()
    inst = Path(args.instance_dir) if args.instance_dir else Path(tempfile.mkdtemp(prefix="argoism-r5-practice-"))
    print(json.dumps(prepare(inst, Path(args.fixture)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
