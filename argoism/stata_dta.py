"""Native DTA metadata derived from immutable original objects."""

import json
from pathlib import Path
import tempfile

from argoism.auth import identity, owner
from argoism.core import Problem, audit, journal, stable_id
from argoism.datasets import for_actor, load_snapshot, object_reference
from argoism.stata import batch, find_stata


WORKFLOW = "stata.dta.profile.v1"
DTA_SCRIPT = r'''
use source.dta, clear
mata:
string scalar hextext(string scalar value) {
    string scalar digits, encoded
    real scalar i, octet
    digits = "0123456789abcdef"
    encoded = ""
    for (i=1; i<=strlen(value); i++) {
        octet = ascii(substr(value, i, 1))
        encoded = encoded + substr(digits, floor(octet/16)+1, 1) + substr(digits, mod(octet,16)+1, 1)
    }
    return(encoded)
}
void extract(string scalar filename) {
    real scalar f, j, k, m
    string scalar typ, label, sep
    real colvector keys, numbers
    string colvector labels
    f = fopen(filename, "w")
    sep = char(9)
    fput(f, "N" + sep + strofreal(st_nobs()))
    fput(f, "S" + sep + st_local("ordering"))
    for (j=1; j<=st_nvar(); j++) {
        typ = st_vartype(j)
        label = st_varvaluelabel(j)
        fput(f, "V" + sep + st_varname(j) + sep + typ + sep + st_varformat(j) + sep + hextext(st_varlabel(j)) + sep + hextext(label))
        if (label != "") {
            st_vlload(label, keys, labels)
            for (k=1; k<=rows(keys); k++) {
                fput(f, "L" + sep + strtrim(strofreal(keys[k], "%24.16g")) + sep + hextext(labels[k]))
            }
        }
        if (substr(typ,1,3) == "str") {
            if (st_nobs()) fput(f, "T" + sep + strofreal(sum(st_sdata(.,j):=="")) + sep + strofreal(max(ustrlen(st_sdata(.,j)))))
            else fput(f, "T" + sep + "0" + sep + "0")
        }
        else {
            numbers = st_data(.,j)
            fput(f, "Z" + sep + strofreal(sum(numbers:==0)))
            m = sum(numbers:==.)
            fput(f, "M" + sep + "." + sep + strofreal(m))
            for (k=1; k<=26; k++) {
                m = sum(numbers:==strtoreal("."+char(96+k)))
                if (m) fput(f, "M" + sep + "." + char(96+k) + sep + strofreal(m))
            }
        }
    }
    fclose(f)
}
end
local ordering : sortedby
mata: extract("original.tsv")
quietly datasignature
local original_sig = r(datasignature)
save reopened.dta
use reopened.dta, clear
quietly cf _all using source.dta
quietly datasignature
assert r(datasignature) == "`original_sig'"
local ordering : sortedby
mata: extract("reopened.tsv")
file open signature using signature.txt, write text
file write signature "`original_sig'" _n
file close signature
'''


def unpack(path):
    def decode(value):
        return bytes.fromhex(value).decode("utf-8")

    result = {"variables": []}
    for line in path.read_text(encoding="utf-8").splitlines():
        kind, *fields = line.split("\t")
        if kind == "N":
            result["row_count"] = int(fields[0])
        elif kind == "S":
            result["sort_keys"] = fields[0].split()
        elif kind == "V":
            name, storage, fmt, label, label_set = fields
            variable = {"name": name, "storage_type": storage, "format": fmt, "label": decode(label),
                        "date_format": fmt[1:3] if fmt.startswith("%t") else None,
                        "value_label_set": decode(label_set), "value_labels": {}, "missing": {}}
            result["variables"].append(variable)
        elif kind == "L":
            variable["value_labels"][fields[0]] = decode(fields[1])
        elif kind == "M":
            variable["missing"][fields[0]] = int(fields[1])
        elif kind == "Z":
            variable["zero_count"] = int(fields[0])
        elif kind == "T":
            variable.update(empty_strings=int(fields[0]), maximum_characters=int(fields[1]))
    return result


def extract(ledger, original):
    executable, _ = find_stata(ledger)
    with tempfile.TemporaryDirectory(prefix="argoism DTA ") as directory:
        root = Path(directory)
        (root / "source.dta").write_bytes(original)
        result = batch(executable, root, DTA_SCRIPT, products=("original.tsv", "reopened.tsv", "signature.txt"))
        try:
            profile = unpack(root / "original.tsv")
            if profile != unpack(root / "reopened.tsv"):
                raise ValueError
            signature = (root / "signature.txt").read_text(encoding="ascii").strip()
        except (OSError, ValueError, IndexError, UnboundLocalError):
            raise Problem(409, "STATA_DTA_ROUNDTRIP", "Stata reopened the copy with different metadata") from None
    return {**profile, "native_verification": {**result, "datasignature": signature, "cf": "matched",
                                               "reopened_metadata": "matched"}}


def dictionary(ledger, header, snapshot_id, *, build=False, query=""):
    with ledger.connection() as sql:
        actor = owner(identity(sql, header))
        dataset, _, manifest = load_snapshot(sql, actor, snapshot_id)
        if dataset["asset_type"] != "dta" or manifest.data_layer != "D0":
            raise Problem(422, "STATA_REQUIRES_D0", "Select a registered DTA original")
        file = manifest.files[0]
        reference = object_reference(file)
        key = stable_id(WORKFLOW, snapshot_id, file.sha256)
        previous = sql.execute("""SELECT result_ref FROM operation_journal
                                  WHERE actor_id=? AND operation_type=? AND idempotency_key=?""",
                               (actor.id, WORKFLOW, key)).fetchone()
        backend = for_actor(ledger, sql, actor)
        if previous:
            backend.verify(reference)
            value = json.loads(previous[0])
        elif build:
            original = backend.materialize_readonly(reference)
        else:
            raise Problem(404, "STATA_DICTIONARY_PENDING", "Build the native dictionary for this original")
    if not previous:
        profile = extract(ledger, original)
        payload = {"snapshot_id": snapshot_id, "source_sha256": file.sha256, "extractor_version": 1}
        with ledger.connection(write=True) as sql:
            owner(identity(sql, header))
            load_snapshot(sql, actor, snapshot_id)

            def record(operation):
                audit(sql, actor, "stata_dta_profiled", snapshot_id, operation, payload)
                return {**payload, **profile}

            value = journal(sql, actor.id, WORKFLOW, key, payload, record)
    if query:
        term = query.casefold().strip()
        value["variables"] = [item for item in value["variables"] if any(
            term in text.casefold() for text in (item["name"], item["label"], *item["value_labels"].values()))]
    return value
