"""Independent pure-stdlib reference calculations for the synthetic A0 panel fixture.

Intentionally imports nothing from `argoism` so tests cross-verify host/runner outputs independently.
"""
import csv
import hashlib
import itertools
import json
import math
from pathlib import Path
import statistics

FIXTURE_CSV = Path(__file__).resolve().parent / "r2_a0_panel.csv"
SELECTOR_COLUMNS = ["firm_no", "period", "invest", "output_idx", "wage_idx"]
_MISSING = {"", ".", "na", "nan", "null", "none", "inf", "-inf"}


def load_panel_bytes() -> bytes:
    return FIXTURE_CSV.read_bytes()


def _parse_float(raw):
    if raw is None:
        return None
    s = str(raw).strip()
    if s.lower() in _MISSING:
        return None
    val = float(s)
    return val if math.isfinite(val) else None


def _canonical_json_sha256(obj) -> str:
    encoded = json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_authorized_case(outcome: str, min_period: int = 2019, max_period: int = 2022, exposure: str = "invest"):
    rows = list(csv.DictReader(FIXTURE_CSV.read_text("utf-8-sig").splitlines()))
    filtered = [r for r in rows if min_period <= int(r["period"]) <= max_period]
    per_missing = {outcome: 0, exposure: 0}
    dropped = 0
    valid_pts = []
    valid_keys = []
    for r in filtered:
        y = _parse_float(r.get(outcome))
        x = _parse_float(r.get(exposure))
        miss = False
        if y is None:
            per_missing[outcome] += 1
            miss = True
        if x is None:
            per_missing[exposure] += 1
            miss = True
        if miss:
            dropped += 1
            continue
        valid_keys.append([int(r["firm_no"]), int(r["period"])])
        valid_pts.append((x, y))
    paired = sorted(zip(valid_keys, valid_pts), key=lambda item: (item[0][0], item[0][1]))
    valid_keys = [k for k, _ in paired]
    valid_pts = [p for _, p in paired]
    slopes = [(y2 - y1) / (x2 - x1) for (x1, y1), (x2, y2) in itertools.combinations(valid_pts, 2) if x2 != x1]
    total_comb = len(valid_pts) * (len(valid_pts) - 1) // 2
    return {
        "filtered": len(filtered),
        "dropped": dropped,
        "valid": len(valid_pts),
        "missing": per_missing,
        "distinct": len({x for x, _ in valid_pts}),
        "pairs": len(slopes),
        "equal_x_pairs": total_comb - len(slopes),
        "slope": statistics.median(slopes),
        "keys": valid_keys,
        "sample_sha256": _canonical_json_sha256(valid_keys),
    }


def all_reference_cases():
    return {
        "csv_sha256": hashlib.sha256(load_panel_bytes()).hexdigest(),
        "selector_columns": list(SELECTOR_COLUMNS),
        "output_idx_2019": compute_authorized_case("output_idx", 2019, 2022),
        "output_idx_2020": compute_authorized_case("output_idx", 2020, 2022),
        "wage_idx_2019": compute_authorized_case("wage_idx", 2019, 2022),
        "wage_idx_2020": compute_authorized_case("wage_idx", 2020, 2022),
    }
