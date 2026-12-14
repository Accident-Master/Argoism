import csv
import io
import json
from decimal import Decimal
from hashlib import sha256
import os
from pathlib import Path
import subprocess

import pytest

from a10_cases import cli
from a2_cases import completed, confirm_formal
from a2_support import delegation
from argoism.cda import comparison, number, tolerances
from argoism.cda_contracts import Tolerance
from argoism.core import Problem, now
from conftest import start
from support import call, ok, stage_file
from test_release import confirm_payload, draft, preview

F1 = Path(__file__).resolve().parents[2] / "examples" / "cda"
SUBJECT = {"numerator": "gdp", "denominator": "population", "city": "C01", "from_year": 2020, "to_year": 2021}


def record(event, **data):
    print(json.dumps({"event": event, **data}, ensure_ascii=False))


def fields(proposed):
    return {key: proposed[key] for key in ("authority_field", "external_field")}


def access_only(body):
    return {field: body[field] for field in ("session_id", "authority_grant_id", "external_grant_id")}


def report(service, identifier, access, **options):
    return service.request("GET", f"/cda/alignments/{identifier}/report", params=access_only(access), **options)


@pytest.fixture
def f1(service):
    return prepare_f1(service)


def prepare_f1(service, negative_zero=False):
    owner = service.init()["owner_id"]
    hashes = json.loads((F1 / "SHA256.json").read_text("utf-8"))["sha256"]
    for name, expected in hashes.items():
        assert sha256((F1 / name).read_bytes()).hexdigest() == expected
    snapshots = {}
    for role in ("authority", "external"):
        data = (F1 / f"{role}.csv").read_bytes()
        if negative_zero:
            year = b"-0" if role == "authority" else b"0"
            data = data.replace(b"C02,2022,", b"C02," + year + b",")
        staged = ok(stage_file(service, data, f"{role}.csv"))
        spec = json.loads((F1 / f"{role}.json").read_text("utf-8"))
        snapshots[f"{role}_snapshot_id"] = call(service, "/datasets/import", {**spec, "file_token": staged["file_token"]})["snapshot_id"]
    access = call(service, "/cda/access", snapshots, key="cda-pair")
    assert call(service, "/cda/access", snapshots, key="cda-pair") == access
    proposed = call(service, "/cda/suggest", access)
    body = {**access, "keys": [fields(pair) for pair in proposed["keys"]], "measures": [
        {**fields(pair), "policy": pair["policy"]} for pair in proposed["measures"] if pair["eligible"]
    ], "reason": "Confirm matched regional accounting bases", "analysis": SUBJECT}
    alignment = call(service, "/cda/alignments", body, key="confirm-map")
    assert call(service, "/cda/alignments", body, key="confirm-map") == alignment
    return owner, access, proposed, body, alignment


def test_ca01_mapping(service, f1, tmp_path):
    _, access, proposed, body, alignment = f1
    assert (proposed["authority"]["visible_rows"], proposed["external"]["visible_rows"]) == (30, 31)
    assert proposed["authority"]["version"] == proposed["external"]["version"] == 1
    assert [fields(pair) for pair in proposed["keys"]] == [
        {"authority_field": "city_id", "external_field": "city_code"}, {"authority_field": "year", "external_field": "period"}]
    by_external = {pair["external_field"]: pair for pair in proposed["measures"]}
    assert by_external["gdp_wan"]["eligible"] and by_external["gdp_wan"]["factor"] == "0.0001"
    assert by_external["gdp_real_wan"]["reason"] == "nominal_vs_real"
    assert by_external["registered_pop"]["reason"] == "resident_vs_registered"
    assert by_external["policy_year"]["policy"] == "integer_exact"
    request_file = tmp_path / "request.json"
    snapshots = {name: access[name] for name in ("authority_snapshot_id", "external_snapshot_id")}
    request_file.write_text(json.dumps(snapshots), encoding="utf-8")
    assert cli(service, "cda", "access", "--body", str(request_file), "--key", "cda-pair") == access
    request_file.write_text(json.dumps(access), encoding="utf-8")
    assert cli(service, "cda", "suggest", "--body", str(request_file)) == proposed
    request_file.write_text(json.dumps(body), encoding="utf-8")
    assert cli(service, "cda", "confirm", "--body", str(request_file), "--key", "confirm-map") == alignment
    for bad in ("gdp_real_wan", "registered_pop"):
        altered = {**body, "measures": [{**pair, "external_field": bad}
                   if pair["authority_field"] == by_external[bad]["authority_field"] else pair for pair in body["measures"]]}
        assert service.request("POST", "/cda/alignments", json=altered).status_code == 422
    data = (F1 / "authority.csv").read_bytes()
    staged = ok(stage_file(service, data + data.splitlines(keepends=True)[1]))
    meta = json.loads((F1 / "authority.json").read_text("utf-8"))
    rejected = service.request("POST", "/datasets/import", json={**meta, "file_token": staged["file_token"]})
    assert rejected.status_code == 422 and "unique" in rejected.json()["message"]
    record("ca01_mapping", alignment_id=alignment["alignment_id"], mapping=alignment,
           rejected_basis={key: by_external[key]["reason"] for key in ("gdp_real_wan", "registered_pop")},
           duplicate_status=rejected.status_code)


def sub_grant(service, access, side, principal, *, city, capability="download", columns=None):
    profile = side["selector"]
    details = {**profile, "columns": columns or profile["columns"], "key_filters": [
        {"field": profile["columns"][0], "operator": "eq", "value": city}]}
    return call(service, "/grants", {"session_id": access["session_id"], "principal_id": principal,
                "snapshot_id": side["snapshot_id"], "capability": capability, "selector": details,
                "purpose": details["purpose"], "destination": "local", "expires_at": now(600)})["grant_id"]


def test_ca02_differences(service, f1, tmp_path):
    owner, access, proposed, _, alignment = f1
    identifier = alignment["alignment_id"]
    result = ok(report(service, identifier, access))
    gdp = result["summary"]["gdp"]
    assert {key: gdp[key] for key in ("authority_rows", "external_rows", "authority_valid", "joint_valid", "exact",
            "within_tolerance", "outside_tolerance", "authority_missing", "external_only", "max_relative_difference")} == {
                "authority_rows":30, "external_rows":31, "authority_valid":29, "joint_valid":29, "exact":27,
                "within_tolerance":1, "outside_tolerance":1, "authority_missing":1, "external_only":1,
                "max_relative_difference":"0.1"}
    assert result["summary"]["policy_year"]["outside_tolerance"] == 1
    assert next(row for row in result["rows"] if row["key"] == {"city_id":"C01","year":"2020"}
                and row["measure"] == "gdp")["converted_external"] == "100.1"
    tolerance = tolerances(Tolerance(absolute="0.000001"))
    identify = lambda c, x, policy="numeric": comparison(c, x, number("1"), tolerance, policy)
    assert identify("0", "0")["relative_difference"] is None
    assert identify("0", "0.000001")["state"] == "within_tolerance"
    assert identify("0.0000001", "0.000000101")["relative_difference"] is None
    assert identify("100", "100.500001")["state"] == "within_tolerance"
    assert identify("100", "100.50000100000000000000001")["state"] == "outside_tolerance"
    assert identify("100", "100.00000000000000000000001")["state"] == "within_tolerance"
    assert identify("2014", "2015", "integer_exact")["state"] == "outside_tolerance"
    assert identify("", None)["state"] == "both_missing" and identify("0", "")["state"] == "external_missing"
    with pytest.raises(Problem):
        tolerances(Tolerance(relative="-0.001"))
    with pytest.raises(Problem):
        tolerances(Tolerance(absolute="NaN"))
    disjoint = {**access, "authority_grant_id": sub_grant(service, access, proposed["authority"], owner, city="C01"),
                "external_grant_id": sub_grant(service, access, proposed["external"], owner, city="C03")}
    empty = ok(report(service, identifier, disjoint))["summary"]["gdp"]
    assert empty["joint_valid"] == 0 and empty["max_relative_difference"] is None
    assert empty["authority_only"] == 6 and empty["external_only"] == 6 and empty["authority_valid_coverage"] == "0"
    agent = delegation(service, access["session_id"], ["data"])
    token = agent["delegate_token"]
    limited = {"session_id": access["session_id"]}
    for role in ("authority", "external"):
        limited[f"{role}_grant_id"] = sub_grant(service, access, proposed[role], agent["principal_id"], city="C01")
    downloaded = ok(report(service, identifier, limited, token=token))
    assert {cell["key"]["city_id"] for cell in downloaded["rows"]} == {"C01"}
    assert not downloaded["authority"]["source_refs"] and not downloaded["external"]["source_refs"]
    compute = sub_grant(service, access, proposed["external"], agent["principal_id"], city="C01", capability="compute")
    assert report(service, identifier, {**limited, "external_grant_id": compute}, token=token).status_code == 403
    for role in ("authority", "external"):
        call(service, f"/grants/{limited[f'{role}_grant_id']}/revoke", {})
        assert report(service, identifier, limited, token=token).status_code == 403
    scope_file = tmp_path / "scope.json"
    scope_file.write_text(json.dumps(access_only(access)), encoding="utf-8")
    exported = tmp_path / "cda-report.json"
    # Use the product export command. Its file output intentionally leaves stdout empty.
    cli(service, "cda", "report", identifier, "--body", str(scope_file), "--output", str(exported), expect_json=False)
    assert json.loads(exported.read_text("utf-8")) == result
    record("ca02_differences", report=result, disjoint=empty, delegate_city="C01", revoked_report_status=403)


def test_ca03_formal(service, f1, tmp_path):
    _, access, _, _, alignment = f1
    identifier = alignment["alignment_id"]
    difference = ok(report(service, identifier, access))
    body = {**access_only(access), "expected_report_hash": difference["report_hash"]}
    endpoint = f"/cda/alignments/{identifier}/runs"
    explore_request = {**body, "mode":"exploration", "expected_snapshot_id":access["external_snapshot_id"]}
    exploration = call(service, endpoint, explore_request, key="cda-explore")
    assert call(service, endpoint, explore_request, key="cda-explore")["run_id"] == exploration["run_id"]
    explored = completed(service, exploration)
    assert explored["result"]["observations"] == 28 and explored["result"]["max_year"] == 2025
    assert Decimal(explored["result"]["effect_yuan_per_person"]) == -100
    assert explored["input_locks"][0]["snapshot_id"] == access["external_snapshot_id"]
    assert "gdp_per_capita" not in explored["input_locks"][0]["selector"]["columns"]
    assert explored["analysis_lock"]["field_lineage"]["gdp_per_capita"]["source_fields"] == ["gdp_wan","resident_pop"]
    assert service.request("POST", endpoint, json={**explore_request, "mode":"formal"}).status_code == 409
    formal_request = {**body, "mode":"formal", "expected_snapshot_id":access["authority_snapshot_id"]}
    request_path = tmp_path / "formal.json"
    request_path.write_text(json.dumps(formal_request), encoding="utf-8")
    formal = cli(service, "cda", "run", identifier, "--body", str(request_path))
    assert formal["state"] == "awaiting_owner_confirmation" and formal["started_at"] is None
    assert exploration["run_id"] != formal["run_id"] and exploration["code_hash"] == formal["code_hash"]
    assert exploration["analysis_lock"]["definition_hash"] == formal["analysis_lock"]["definition_hash"]
    actual = completed(service, confirm_formal(service, formal))
    assert actual["result"]["observations"] == 29 and actual["result"]["max_year"] == 2025
    assert Decimal(actual["result"]["effect_yuan_per_person"]) == 0
    assert actual["input_locks"][0]["snapshot_id"] == access["authority_snapshot_id"]
    assert actual["analysis_lock"]["field_lineage"]["gdp_per_capita"]["source_fields"] == ["gdp","population"]
    assert explored["input_manifest_hash"] != actual["input_manifest_hash"]
    assert explored["receipt_hash"] != actual["receipt_hash"]
    decision = service.request("POST", f"/runs/{actual['run_id']}/accept", json={
        "expected_receipt_hash": actual["receipt_hash"], "decision":"accepted", "reason":"Synthetic evidence test"})
    assert decision.status_code == 403 and decision.json()["error_code"] == "SYNTHETIC_EVIDENCE"
    record("ca03_runs", exploration=explored, formal=actual, formal_external_status=409, acceptance_status=403)
    original = {"dataset_id": alignment["authority"]["dataset_id"], "snapshot_id": access["authority_snapshot_id"]}
    patch = draft(service, original, "patch", patch_or_file_token=[
        {"key":{"city_id":"C02","year":2022}, "column":"gdp", "value":220}])
    v2 = publish(service, original, patch)
    old_manifest = ok(service.request("GET", f"/snapshots/{original['snapshot_id']}"))
    data_manifest = ok(service.request("GET", f"/snapshots/{v2}"))
    assert old_manifest["dictionary_hash"] == data_manifest["dictionary_hash"]
    assert old_manifest["files"] != data_manifest["files"]
    response = service.request("POST", endpoint, json={**formal_request,"expected_snapshot_id":v2})
    submitted = ok(response)
    rerun = completed(service, confirm_formal(service, submitted))
    assert rerun["input_locks"][0]["snapshot_id"] == v2
    assert rerun["result"]["observations"] == 30 and Decimal(rerun["result"]["effect_yuan_per_person"]) == 0
    meta = draft(service, {**original,"snapshot_id":v2}, "metadata_only", columns_meta={
        "year":{"definition":"Fiscal year ending the following June", "unit":"年", "aliases":["面板年份"]}})
    revised = publish(service, {**original,"snapshot_id":v2}, meta)
    revised_manifest = ok(service.request("GET", f"/snapshots/{revised}"))
    assert revised_manifest["files"] == data_manifest["files"]
    assert revised_manifest["dictionary_hash"] != data_manifest["dictionary_hash"]
    rejected = service.request("POST", endpoint, json={**formal_request,"expected_snapshot_id":revised})
    assert rejected.status_code == 409 and rejected.json()["error_code"] == "CDA_MAPPING_CHANGED"
    assert rejected.json()["message"] == "Authority key semantics changed: year"
    record("ca03_key_semantics", data_only_v2={"status":response.status_code,"submission":submitted,"run":rerun},
           revised_key={"snapshot_id":revised,"status":rejected.status_code,"response":rejected.json(),
                        "version":revised_manifest["version"], "file_sha256":revised_manifest["files"][0]["sha256"],
                        "year_definition":next(col["definition"] for col in revised_manifest["columns"]
                                               if col["physical_name"] == "year")})


def publish(service, original, candidate):
    approved = confirm_payload(original, preview(service, candidate))
    return call(service, f"/changes/{candidate}/confirm", approved)["snapshot_id"]


def test_ca04_reverse_pr(service, f1, tmp_path):
    _, access, _, _, alignment = f1
    identifier = alignment["alignment_id"]
    difference = ok(report(service, identifier, access))
    base_id = access["authority_snapshot_id"]
    dataset_id = alignment["authority"]["dataset_id"]
    request = {**access_only(access), "expected_report_hash": difference["report_hash"],
               "fill": [{"key":{"city_id":"C02","year":"2022"}, "measure":"gdp"}], "add": [{"city_id":"C01","year":"2026"}],
               "reason":"Approve selected missing value and new observation"}
    endpoint = f"/cda/alignments/{identifier}/changes"
    denied = service.request("POST", endpoint, json={**request, "fill":[{"key":{"city_id":"C03","year":"2023"}, "measure":"gdp"}]})
    assert denied.status_code == 422
    assert service.request("POST", endpoint, json={**request,"fill":[request["fill"][0]["key"]]}).status_code == 422
    body_path = tmp_path / "adopt.json"
    body_path.write_text(json.dumps(request), encoding="utf-8")
    chosen = cli(service, "cda", "adopt", identifier, "--body", str(body_path), "--key", "reverse-f1")
    assert call(service, endpoint, request, key="reverse-f1") == chosen
    assert service.request("POST", endpoint, key="reverse-f1", json={**request, "reason":"changed"}).status_code == 409
    stale = call(service, endpoint, request, key="reverse-f1-stale")
    diff = preview(service, chosen["candidate_id"])
    assert any(row["key"] == {"city_id":"C02","year":2022} and row["old"] is None and row["new"] == 220
               for row in diff["diff"]["cells"])
    assert any(row["key"] == {"city_id":"C01","year":2026} and row["new"] == 160 and row["column"] == "gdp"
               and row["operation"] == "insert" for row in diff["diff"]["cells"])
    old_head = ok(service.request("GET", f"/datasets/{dataset_id}/versions"))["head_snapshot_id"]
    assert old_head == base_id
    stale_diff = preview(service, stale["candidate_id"])
    result = call(service, f"/changes/{chosen['candidate_id']}/confirm", confirm_payload({"snapshot_id":base_id}, diff))
    after = ok(service.request("GET", f"/snapshots/{result['snapshot_id']}"))
    assert after["version"] == 2 and after["parent_id"] == base_id
    assert {item["snapshot_id"] for item in after["input_snapshot_refs"]} == {base_id, access["external_snapshot_id"]}
    origin = next(source for source in after["source_refs"] if source["locator"] == "cda:sha256:"+difference["report_hash"])
    assert json.loads(origin["rights_note"]) == {"filled":request["fill"],"added":request["add"]}
    assert service.request("GET", f"/snapshots/{base_id}").ok
    collision = service.request("POST", f"/changes/{stale['candidate_id']}/confirm",
                                json=confirm_payload({"snapshot_id":base_id}, stale_diff))
    assert collision.status_code == 409 and collision.json()["error_code"] == "NEEDS_REBASE"
    run_request = {**access_only(access), "expected_report_hash": difference["report_hash"], "mode":"formal",
                   "expected_snapshot_id":result["snapshot_id"]}
    version2 = completed(service, confirm_formal(service, call(service, f"/cda/alignments/{identifier}/runs", run_request)))
    assert version2["result"]["observations"] == 31 and version2["result"]["max_year"] == 2026
    assert version2["input_locks"][0]["snapshot_id"] == after["snapshot_id"]
    record("ca04_reverse_pr", candidate=chosen, before_head=old_head, preview=diff, published=after,
           stale_confirm_status=collision.status_code, formal_v2=version2)
    with start(tmp_path / "integer-keys", tmp_path / "integer-keys.log") as keys:
        exercise_zero_key(keys)
    exercise_workbench(tmp_path)


def exercise_zero_key(service):
    _, access, _, _, alignment = prepare_f1(service, negative_zero=True)
    identifier = alignment["alignment_id"]
    diff = ok(report(service, identifier, access))
    match = next(cell for cell in diff["rows"] if cell["key"] == {"city_id":"C02","year":"0"}
                 and cell["measure"] == "gdp")
    assert match["state"] == "authority_missing" and match["converted_external"] == "220"
    request = {**access_only(access),"expected_report_hash":diff["report_hash"],
               "fill":[{"key":match["key"],"measure":"gdp"}],"reason":"Fill the original integer key"}
    response = service.request("POST", f"/cda/alignments/{identifier}/changes", json=request)
    candidate = ok(response)["candidate_id"]
    cells = preview(service, candidate)["diff"]["cells"]
    assert cells == [{"operation":"update","key":{"city_id":"C02","year":0},"column":"gdp","old":None,"new":220}]
    v2 = publish(service, {"snapshot_id":access["authority_snapshot_id"]}, candidate)
    new_access = call(service, "/cda/access", {"authority_snapshot_id":v2,"external_snapshot_id":access["external_snapshot_id"]})
    selector = call(service, "/cda/suggest", new_access)["authority"]["selector"]
    prepared = call(service, "/inputs/prepare", {"session_id":new_access["session_id"],"snapshot_id":v2,
                    "grant_id":new_access["authority_grant_id"], "selector":selector,"mode":"exploration"})
    payload = service.request("GET", f"/inputs/{prepared['view_ref']}/download")
    assert payload.ok
    rows = [row for row in csv.DictReader(io.StringIO(payload.text)) if row["city_id"] == "C02" and row["year"] in ("-0","0")]
    assert len(rows) == 1 and rows[0]["year"] == "-0" and rows[0]["gdp"] == "220"
    record("ca04_integer_key", difference=match, status=response.status_code,
           candidate=response.json(), preview=cells, published_snapshot=v2, published_row=rows[0])


def exercise_workbench(tmp_path):
    path = tmp_path / "b1-evidence"
    with start(tmp_path / "workbench", tmp_path / "workbench.log") as client:
        result = subprocess.run(["node", "frontend/cda-e2e.mjs"], capture_output=True, text=True,
            encoding="utf-8", timeout=150, env={**os.environ, "ARGOISM_URL": client.base,
            "ARGOISM_OWNER_TOKEN": client.token, "ARGOISM_CDA_EVIDENCE": str(path)})
        assert result.returncode == 0, result.stderr.replace(client.token, "[REDACTED]")
    gui = json.loads((path / "gui-result.json").read_text("utf-8"))
    assert gui["exploration"]["run_id"] != gui["formal"]["run_id"]
    record("b1_workbench", **gui)
