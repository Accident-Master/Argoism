import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, "tests/p0a")
from a2_support import grant, setup_delegate
from conftest import start
from support import dataset
from tools.real_codex import invoke

output = Path(sys.argv[1]).resolve()
with TemporaryDirectory(prefix="argoism-c01-") as temp:
    root = Path(temp)
    with start(root / "instance", root / "server.log") as client:
        client.init()
        imported = dataset(client)
        active, delegate, body = setup_delegate(client, imported, "C01")
        body["grant_id"] = grant(client, active, imported, delegate["principal_id"], body["selector"], "download")
        prompt = ("Call ONLY mcp argoism dataset_prepare_input with these exact JSON arguments: "
                  + json.dumps({**body, "idempotency_key": "narrow-c01"}, ensure_ascii=False)
                  + ". Report the CSV rows and sum of the gdp field. Do not use shell.")
        messages = invoke(client.base, delegate["delegate_token"], prompt, output)
        assert any(m.get("protocol") for m in messages)
        assert all(not m.get("invalid_jsonrpc") for m in messages)
        result = next(m for m in messages if m.get("csv"))
        assert result["csv"] == "city_id,year,gdp\nC01,2020,100\nC01,2021,110\n"
        assert result["row_count"] == 2
        (output / "result.json").write_text(json.dumps({"rows": 2, "gdp_sum": 210, "csv": result["csv"],
                                                     "view_hash": result["view_hash"]}, indent=2) + "\n")
        print("Actual Codex C01 view verified: 2 rows, GDP sum 210")
