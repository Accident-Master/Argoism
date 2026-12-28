"""Prepare a fresh isolated synthetic A0 practice instance for Argoism R4 (never pre-runs research or reads test answers)."""
import argparse
import base64
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import urllib.request
import uuid

import uvicorn

from argoism import r4_pdf, research_panel as panel
from argoism.api import create_app
from argoism.core import now
from tests.test_r2_stage2_twfe import STANDARD_UNITS

FIX_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "r4"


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
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _upload_csv(base_url, token, name, filename, raw_bytes, key_fields, units=None):
    boundary = "----ArgoR4PrepBoundary"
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
    with urllib.request.urlopen(req, timeout=20) as resp:
        tok = json.loads(resp.read().decode("utf-8"))["file_token"]
    col_meta = {k: {"unit": v} for k, v in (units or {}).items()}
    return _http(base_url, "POST", "/datasets/import", {
        "file_token": tok, "name": name, "data_layer": "D1", "access_tier": "A0",
        "synthetic": True, "grain": "panel", "key_spec": {"key_fields": key_fields},
        "source_note": "R4 synthetic A0 practice fixture", "columns_meta": col_meta,
    }, token=token)


def prepare(instance_dir: Path, *, with_twfe: bool = True, ttl_seconds: int = 7200):
    instance_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(instance_dir)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thr = threading.Thread(target=srv.run, daemon=True)
    thr.start()
    try:
        deadline = time.monotonic() + 10
        while not srv.started and time.monotonic() < deadline:
            time.sleep(0.05)
        base_url = f"http://127.0.0.1:{port}/api/v1"
        init = _http(base_url, "POST", "/spaces/init", {"space_name": "R4 虚构练习空间"})
        owner_id = init["owner_id"]
        owner_tok = (instance_dir / "owner.token").read_text("utf-8").strip()
        _http(base_url, "POST", "/research-v3", {"action": "install"}, token=owner_tok)

        # 1) Upload Sen V1 with explicit units and grant compute
        sen_v1 = (FIX_DIR / "sen-v1.csv").read_bytes()
        ds_sen = _upload_csv(base_url, owner_tok, "投资产出面板", "sen-v1.csv", sen_v1,
                             ["firm", "period"], {"invest": "index", "output_idx": "index"})
        sess_sen = _http(base_url, "POST", "/sessions", {
            "purpose": "R4 Sen V1", "bindings": [{"dataset_id": ds_sen["dataset_id"], "snapshot_id": ds_sen["snapshot_id"]}],
        }, token=owner_tok)
        _http(base_url, "POST", "/grants", {
            "principal_id": owner_id, "session_id": sess_sen["session_id"], "snapshot_id": ds_sen["snapshot_id"],
            "capability": "compute",
            "selector": {"columns": ["firm", "period", "invest", "output_idx"], "key_filters": [],
                         "purpose": "R4 Sen V1", "destination": "local"},
            "purpose": "R4 Sen V1", "destination": "local", "expires_at": now(ttl_seconds),
        }, token=owner_tok)

        # 2) Optional standard synthetic TWFE panel
        if with_twfe:
            ds_tw = _upload_csv(base_url, owner_tok, "A面板", "a_panel.csv",
                                panel.synthetic().encode("utf-8"), ["code", "year"], STANDARD_UNITS)
            sess_tw = _http(base_url, "POST", "/sessions", {
                "purpose": "R4 TWFE", "bindings": [{"dataset_id": ds_tw["dataset_id"], "snapshot_id": ds_tw["snapshot_id"]}],
            }, token=owner_tok)
            _http(base_url, "POST", "/grants", {
                "principal_id": owner_id, "session_id": sess_tw["session_id"], "snapshot_id": ds_tw["snapshot_id"],
                "capability": "compute",
                "selector": {"columns": list(panel.FIELDS), "key_filters": [], "purpose": "R4 TWFE", "destination": "local"},
                "purpose": "R4 TWFE", "destination": "local", "expires_at": now(ttl_seconds),
            }, token=owner_tok)

        # 3) Create R4 project and bind synthetic PDF paper + theory hypothesis + V1 snapshot
        proj = _http(base_url, "POST", "/r4/projects", {
            "title": "投资与产出描述性研究（虚构 A0）",
            "question": "描述虚构企业面板中 invest 与 output_idx 的关系，并在数据更新到 V2 后解释变化。",
        }, token=owner_tok)
        pid = proj["id"]
        paper_txt = (FIX_DIR / "fictional-paper.txt").read_text("utf-8")
        paper_pdf = r4_pdf.build_pdf_from_delimited_text(paper_txt, title="Fictional Training Note F-01")
        _http(base_url, "POST", f"/r4/projects/{pid}/sources", {
            "role": "literature", "title": "Fictional Training Note F-01",
            "mime": "application/pdf", "content_b64": base64.b64encode(paper_pdf).decode("ascii"),
            "origin": "synthetic_pdf_builder", "page": 2,
        }, token=owner_tok)
        theory_txt = (FIX_DIR / "theory.txt").read_text("utf-8")
        _http(base_url, "POST", f"/r4/projects/{pid}/sources", {
            "role": "theory", "title": "虚构假说 T1", "mime": "text/plain",
            "text": theory_txt, "origin": "synthetic_theory",
        }, token=owner_tok)
        _http(base_url, "POST", f"/r4/projects/{pid}/sources/snapshot", {
            "snapshot_id": ds_sen["snapshot_id"],
        }, token=owner_tok)

        return dict(
            instance_dir=str(instance_dir),
            owner_token_file=str(instance_dir / "owner.token"),
            project_id=pid,
            sen_dataset_id=ds_sen["dataset_id"],
            sen_v1_snapshot_id=ds_sen["snapshot_id"],
            note="未预跑任何研究；如需发布 V2 请用数据变更流程更新 sen-v2-expected.csv 并单独授予 compute 权限。",
        )
    finally:
        srv.should_exit = True
        thr.join(5)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--instance-dir", default="")
    p.add_argument("--no-twfe", action="store_true")
    args = p.parse_args()
    inst = Path(args.instance_dir) if args.instance_dir else Path(tempfile.mkdtemp(prefix="argoism-r4-practice-"))
    info = prepare(inst, with_twfe=(not args.no_twfe))
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
