from pathlib import Path
import subprocess
import sys

FIXTURES = Path(__file__).with_name("fixtures")
CSV = (FIXTURES / "cities.csv").read_bytes().replace(b"\r\n", b"\n")
KEYS = ["city_id", "year"]


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def call(service, path, payload, **options):
    return ok(service.request("POST", path, json=payload, **options))


def stage_file(service, body=CSV, name="cities.csv", tier="A0"):
    return service.request("POST", "/uploads/stage", params={"access_tier": tier, "synthetic": "true"},
                           files={"file": (name, body)})


def import_request(token, *, name="虚构城市", dta=False):
    result = {"file_token": token, "name": name, "data_layer": "D0" if dta else "D1",
              "access_tier": "A0", "synthetic": True, "grain": "opaque" if dta else "panel",
              "source_note": "确定性虚构样本"}
    if not dta:
        result["key_spec"] = {"key_fields": KEYS}
        result["columns_meta"] = {"gdp": {"aliases": ["地区生产总值"], "unit": "亿元"}}
    return result


def dataset(service, body=CSV, name="虚构城市"):
    staged = ok(stage_file(service, body))
    return call(service, "/datasets/import", import_request(staged["file_token"], name=name))


def delegate(service, snapshot_id):
    return subprocess.check_output(
        [sys.executable, "-m", "argoism", "delegate-catalog", "--instance", str(service.root),
         "--snapshot", snapshot_id], text=True, timeout=15,
    ).strip()


def fixture(name):
    return (FIXTURES / name).read_bytes()

