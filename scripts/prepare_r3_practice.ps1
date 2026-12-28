<#
.SYNOPSIS
  Prepare a fresh isolated synthetic A0 practice workspace for Argoism R3.
  Never touches existing/personal instances and never pre-runs research.
#>
param(
  [string]$InstanceDir = "",
  [int]$Port = 8765,
  [switch]$NoStartServer
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProductRoot = Split-Path -Parent $ScriptDir
$EnvScript = Join-Path (Split-Path -Parent $ProductRoot) "Env.ps1"
if (Test-Path $EnvScript) {
  . $EnvScript
}

if (-not $env:ARGOISM_LOCAL_MODEL) {
  $defaultModel = Join-Path $HOME "Documents\ChatGPT\Argoism\.v2\r1-model"
  if (Test-Path $defaultModel) { $env:ARGOISM_LOCAL_MODEL = $defaultModel }
}

if (-not $InstanceDir) {
  $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
  $InstanceDir = Join-Path $env:TEMP "argoism-r3-practice-$stamp"
}
if ((Test-Path $InstanceDir) -and (Get-ChildItem -Path $InstanceDir -Force | Measure-Object).Count -gt 0) {
  throw "Target instance directory is not empty: $InstanceDir. Choose a fresh directory."
}
New-Item -ItemType Directory -Force -Path $InstanceDir | Out-Null

$env:ARGOISM_HOME = $InstanceDir
$env:ARGOISM_R3_MCP = "1"
$env:PYTHONPATH = $ProductRoot

Write-Host "Preparing fresh isolated A0 practice instance at: $InstanceDir" -ForegroundColor Cyan

# Run pure Python bootstrap using the app's own public helpers (zero pre-run research!)
$bootstrap = @'
import json
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

product_root = Path(os.environ["PYTHONPATH"])
home = Path(os.environ["ARGOISM_HOME"])
sys.path.insert(0, str(product_root))

from argoism.api import create_app
from argoism.core import now
from argoism.mixed_records import Records
from argoism.study_service import actor_for
from argoism import research_assets as r_assets, research_panel

app = create_app(home)
ledger = app.state.ledger

# 1) Initialize fresh space via public HTTP API
with TestClient(app) as client:
    r = client.post("/api/v1/spaces/init", json={"space_name": "Argoism R3 Practice"},
                    headers={"Idempotency-Key": "r3-practice-init"})
    assert r.status_code == 200, r.text
    owner_id = r.json()["owner_id"]
    tok = (home / "owner.token").read_text("utf-8").strip()
    hdr = {"Authorization": f"Bearer {tok}"}

    # 2) Import synthetic A0 D1 TWFE panel & small Sen panel via public dataset API
    twfe_csv = research_panel.synthetic().encode("utf-8")
    sen_csv = (
        "firm,period,invest,output_idx,note\n"
        + "\n".join(
            f"F{(i % 7) + 1},{2019 + (i // 7)},{i + 1},{2.375 * (i + 1) + ((i % 3) - 1) * 0.125},demo"
            for i in range(21)
        )
        + "\n"
    ).encode("utf-8")

    def import_panel(name, filename, raw_bytes, key_fields, units=None):
        st = client.post(
            "/api/v1/uploads/stage?access_tier=A0&synthetic=true",
            files={"file": (filename, raw_bytes, "text/csv")},
            headers={**hdr, "Idempotency-Key": f"up-{name}"},
        )
        assert st.status_code == 200, st.text
        ftok = st.json()["file_token"]
        imp = client.post(
            "/api/v1/datasets/import",
            json={
                "file_token": ftok,
                "name": name,
                "data_layer": "D1",
                "access_tier": "A0",
                "synthetic": True,
                "grain": "panel",
                "key_spec": {"key_fields": key_fields},
                "source_note": "R3 practice synthetic A0 fixture",
                "columns_meta": {k: {"unit": v} for k, v in (units or {}).items()},
            },
            headers={**hdr, "Idempotency-Key": f"imp-{name}"},
        )
        assert imp.status_code == 200, imp.text
        return imp.json()

    twfe_asset = import_panel(
        "SYNTH_TWFE_PANEL",
        "synth_twfe_panel.csv",
        twfe_csv,
        ["code", "year"],
        units={
            "TFP_LP": "index", "ln\u6570\u5b57\u5316\u8f6c\u578b": "log_index",
            "size": "log_asset", "lage": "log_age", "cflow": "ratio",
            "qycs": "ratio", "dual": "binary", "employ": "log_count",
            "bods": "log_count", "idr": "ratio", "MARKET": "score",
        },
    )
    sen_asset = import_panel(
        "SYNTH_SEN_PANEL",
        "synth_sen_panel.csv",
        sen_csv,
        ["firm", "period"],
        units={"invest": "unit", "output_idx": "index"},
    )

    # 3) Grant compute sessions for both synthetic panels
    for label, asset, cols in (
        ("twfe-compute", twfe_asset, list(research_panel.FIELDS)),
        ("sen-compute", sen_asset, ["firm", "period", "invest", "output_idx"]),
    ):
        sess = client.post(
            "/api/v1/sessions",
            json={
                "purpose": f"R3 practice {label}",
                "bindings": [{"dataset_id": asset["dataset_id"], "snapshot_id": asset["snapshot_id"]}],
            },
            headers={**hdr, "Idempotency-Key": f"sess-{label}"},
        )
        assert sess.status_code == 200, sess.text
        sid = sess.json()["session_id"]
        gr = client.post(
            "/api/v1/grants",
            json={
                "principal_id": owner_id,
                "session_id": sid,
                "snapshot_id": asset["snapshot_id"],
                "capability": "compute",
                "selector": {
                    "columns": cols,
                    "key_filters": [],
                    "purpose": f"R3 practice {label}",
                    "destination": "local",
                },
                "purpose": f"R3 practice {label}",
                "destination": "local",
                "expires_at": now(86400 * 7),
            },
            headers={**hdr, "Idempotency-Key": f"grant-{label}"},
        )
        assert gr.status_code == 200, gr.text

    # 4) Install pinned Stata for Economists skill + built-in TWFE method
    inst = client.post(
        "/api/v1/research-v3",
        json={"action": "install"},
        headers={**hdr, "Idempotency-Key": "r3-practice-install"},
    )
    assert inst.status_code == 200, inst.text

    info = {
        "instance_dir": str(home),
        "owner_token_file": str(home / "owner.token") if (home / "owner.token").exists() else None,
        "twfe_snapshot_id": twfe_asset["snapshot_id"],
        "sen_snapshot_id": sen_asset["snapshot_id"],
        "research_pre_run": False,
    }
    (home / "r3_practice_info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), "utf-8")
    print(json.dumps(info, indent=2, ensure_ascii=False))
'@

$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$bootstrap | python -B -X utf8 -
if ($LASTEXITCODE -ne 0) {
  throw "Bootstrap failed."
}

Write-Host ""
Write-Host "Practice instance ready (zero research pre-run)." -ForegroundColor Green
Write-Host "Instance dir : $InstanceDir"
Write-Host "Token file   : $(Join-Path $InstanceDir 'owner.token')"
Write-Host ""
if (-not $NoStartServer) {
  Write-Host "Starting Argoism loopback server on http://127.0.0.1:$Port ..." -ForegroundColor Cyan
  Write-Host "Press Ctrl+C to stop. To reopen later, set ARGOISM_HOME='$InstanceDir' and run:"
  Write-Host "  python -m uvicorn argoism.api:create_app --factory --host 127.0.0.1 --port $Port"
  $env:ARGOISM_HOME = $InstanceDir
  python -B -m uvicorn argoism.api:create_app --factory --host 127.0.0.1 --port $Port
}
