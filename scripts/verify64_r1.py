"""Run only against the packaged R6.4-R1 verifier and the two pinned synthetic artifacts."""
import csv
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from xml.etree import ElementTree
import zipfile

if not __debug__:
    raise SystemExit("Assertions must be enabled")
package, evidence = [Path(arg).resolve(strict=True) for arg in sys.argv[1:]]
sys.path.insert(0, str(package))
from argoism import r5_verify as verify
from argoism.core import digest, sha

build = json.loads((package/"build.json").read_bytes())
loaded = Path(verify.__file__).resolve()
assert loaded == package/"argoism/r5_verify.py" and build["version"] == "R6.4-R1"
assert sha(loaded.read_bytes()) == build["files"]["argoism/r5_verify.py"]
print("loaded", loaded, build["commit"], flush=True)
archive = evidence/"r5-9d9d8983.zip"
paper = evidence/"Argoism-1.zip"
assert sha(archive.read_bytes()) == "45f93b56e30cf2d80ce99ab3e713a4f9cb8e90e37a38a42fe427056031145aa2"
assert sha(paper.read_bytes()) == "0dd6eda78f08f65e1bd1d8fd81b9d489a1d5f9466b5783ab6530e79f0fc8f19c"
fields = ("files_ok", "numeric_ok", "identity_ok", "memo_ok", "ok")
control = verify.verify_evidence_bundle(archive)
print("archived control", {k:control[k] for k in fields}, flush=True)
assert all(control[k] is True for k in fields) and control["re_estimated"] is False, control
assert control["scope"] == "archived" and control["matrix_items"] == 50 and control["limitations"]
with zipfile.ZipFile(archive) as z:
    files = {k:z.read(k) for k in z.namelist() if k != "manifest.json"}
tw, plan, summary = [json.loads(files[n+".json"]) for n in ("three-way", "plan", "summary")]
pf = dict(plan["preflight_summary"], reference_key_sha256=plan["reference_key_sha256"])
assert verify.matrix_valid(tw, pf)
assert plan["r5_code_digest"] != verify.r5c.code_digest()
assert summary["batch_kind"] == "synthetic_practice" and summary["accepted"] is False
assert (pf["rows"], pf["missing_union"], pf["singleton_losses"], pf["N"], pf["G"], pf["df"]) == (217,1,[1],215,36,35)
metrics = ("b","se","p","lower","upper")
rows = {(r["variable"],r["metric"]):r for r in tw["matrix"]}
assert all(tw["core"][m] == rows["ln数字化转型",m]["stata"] for m in metrics)
for row in rows.values():
    for a,b in (("stata","python"),("stata","reference"),("python","reference")):
        assert abs(row[a]-row[b]) <= 1e-8 + 1e-6*max(abs(row[a]),abs(row[b]))
with zipfile.ZipFile(paper) as z:
    manifest = json.loads(z.read("manifest.json"))
    assert all(sha(z.read(k)) == h for k,h in manifest["files"].items())
    d = json.loads(z.read("evidence.json"))
    assert d["id"] == manifest["study"] == plan["pilot_run_id"] == summary["pilot_run_id"]
    assert d["spec"] == plan["frozen_spec_digest"] and d["snapshot"] == plan["identities"]["snapshot"]["snapshot_id"]
    assert d["statistics"] == tw and d["matrix"] == tw["matrix"] and digest(tw) == d["evidence"]
    for section in ("source","projection","snapshot"):
        assert all(d["identities"][section][k] == v for k,v in plan["identities"][section].items())
    table = d["tables"][0]
    assert len(table["rows"]) == 10 and {r[0] for r in table["rows"]} == set(plan["allowed_columns"][3:])
    csv_data = list(csv.reader(io.StringIO(z.read("table-1.csv").decode("utf-8-sig"))))[1:]
    assert len(csv_data) == 10
    for r, cell in zip(table["rows"],csv_data):
        assert r[1:] == [rows[r[0],m]["stata"] for m in metrics] == list(map(float,cell[2:]))
        assert cell[1] == r[0]
    points = [[r[0],r[1],r[4],r[5]] for r in table["rows"]]
    assert json.loads(z.read("plot-1.json"))["points"] == table["points"] == points
    with zipfile.ZipFile(io.BytesIO(z.read("report.docx"))) as word:
        xml = ElementTree.fromstring(word.read("word/document.xml"))
        assert len(xml.findall(".//{*}tbl")) >= 3 and d["snapshot"] in "".join(xml.itertext())
print("PASS historical archive, 150 comparisons and corresponding manuscript, no current-run attribution")


def reject(name, field, edit, *, member="three-way.json", direct=False):
    copy = files.copy()
    if edit is None:
        del copy[member]
    elif member.endswith(".jsonl"):
        items = [json.loads(line) for line in copy[member].splitlines()]
        edit(items)
        copy[member] = b"".join(json.dumps(item).encode()+b"\n" for item in items)
    elif member == "memo.md":
        old = copy[member]
        copy[member] = edit(old)
        assert old != copy[member]
    else:
        obj = json.loads(copy[member])
        edit(obj)
        copy[member] = json.dumps(obj,ensure_ascii=False).encode()
        if direct:
            assert verify.matrix_valid(obj,pf) is False, name
    with tempfile.TemporaryDirectory() as td:
        path = Path(td)/"modified.zip"
        with zipfile.ZipFile(path,"w") as z:
            for k,v in copy.items():
                z.writestr(k,v)
            z.writestr("manifest.json",json.dumps({k:hashlib.sha256(v).hexdigest() for k,v in copy.items()}))
        result = verify.verify_evidence_bundle(path)
    assert result["ok"] is False and result[field] is False and result["re_estimated"] is False,(name,result)
    assert result["files_ok"] is (edit is not None), (name,result)
    assert "error" not in result or edit is None, (name,result)
    print("REJECT",name,*[f"{k}={int(result[k])}" for k in fields],"shared=reject" if direct else "",flush=True)


num, frozen = "numeric_ok", "identity_ok"
reject("01 missing file","files_ok",None)
reject("02 missing matrix",num,lambda x:x.pop("matrix"))
reject("03 duplicate variable",num,lambda x:[r.update(variable=x["matrix"][5]["variable"]) for r in x["matrix"][:5]])
reject("04 duplicate metric",num,lambda x:x["matrix"][0].update(metric="p"))
reject("05 wrong N",num,lambda x:x["sample"].update(N=216))
reject("06 wrong keys",num,lambda x:x["sample"].update(ascii_lf_key_sha256="f"*64))
reject("07 relaxed tolerance",num,lambda x:x["tolerance"].update(atol=1))
reject("08 infinite",num,lambda x:x["matrix"][3].update(reference=float("inf")))
reject("09 changed Python value",num,lambda x:x["matrix"][0].update(python=-3))
reject("10 forged difference",num,lambda x:x["matrix"][1].update(diff_pr=12))
reject("11 pair sample mismatch",num,lambda x:x["pairs"]["stata_vs_ref"].update(sample_match=False))
reject("12 opposite coefficient",num,lambda x:x["core"].update(b=-x["core"]["b"]),direct=True)
reject("13 false p",num,lambda x:x["core"].update(p=.001),direct=True)
reject("14 spec vs approval",frozen,lambda x:x.update(frozen_spec_digest="1"*64),member="plan.json")
reject("15 reference input",frozen,lambda x:x["engines"]["reference"].update(input="2"*64))
reject("16 nonzero Stata exit",num,lambda x:x["engines"]["stata"].update(exit=1),direct=True)
reject("17 reference receipt",frozen,lambda x:x["engines"]["reference"].update(receipt="3"*64))
reject("18 dictionary",frozen,lambda x:x["asset_digests"].update(dictionary_hash="4"*64),member="plan.json")
print("PASS required 11 + 7 rejection assertions")
for k,v in dict(variable="size",engine="Python",se=0,lower=-100,upper=100).items():
    reject("core."+k,num,lambda x:x["core"].update({k:v}),direct=True)
for k,v in dict(direction="负向",significance="双侧显著",pre_specified_direction="-",direction_matches_prespecified=False).items():
    reject(k,num,lambda x:x.update({k:v}),direct=True)
for e in ("python","reference"):
    reject(e+" exit",num,lambda x:x["engines"][e].update(exit=1),direct=True)
reject("reference command",num,lambda x:x["engines"]["reference"].update(command=1),direct=True)
reject("approval record",frozen,lambda x:x[0]["payload"].update(frozen_spec_digest="5"*64),member="events.jsonl")
reject("attempt failed",frozen,lambda x:x[0].update(state="failed"),member="attempts.jsonl")
reject("attempt receipt",frozen,lambda x:x[0].update(receipt_hash="6"*64),member="attempts.jsonl")
reject("attempt input",frozen,lambda x:x[0].update(input_digest="7"*64),member="attempts.jsonl")
reject("program",frozen,lambda x:x["engines"]["reference"].update(program="8"*64))
reject("summary run",frozen,lambda x:x.update(pilot_run_id="unrelated"),member="summary.json")
reject("source",frozen,lambda x:x["asset_digests"].update(file_sha256="9"*64),member="plan.json")
reject("projection",frozen,lambda x:x["asset_digests"].update(view_hash="a"*64),member="plan.json")
reject("memo sign","memo_ok",lambda x:x.replace("β = ".encode(),"β = -".encode()),member="memo.md")
print("PASS supplemental consistency checks. No estimators or instance access.")
