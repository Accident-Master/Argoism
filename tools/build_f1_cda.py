"""Generate the two deterministic F1 CDA CSV files and their import metadata."""
import argparse
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path


def column(definition, unit, *aliases):
    return {"definition": definition, "unit": unit, "aliases": list(aliases), "review_status": "confirmed"}


GDP = "名义地区生产总值，按当年价格计"
POPULATION = "年末常住人口"
POLICY = column("政策实施年份", "年", "政策年份")
AUTHORITY = {
    "city_id": column("虚构城市稳定 ID", None, "城市代码"),
    "year": column("观测年份", "年", "面板年份"),
    "gdp": column(GDP, "亿元", "地区生产总值", "GDP"),
    "population": column(POPULATION, "万人", "人口"),
    "policy_year": POLICY,
}
EXTERNAL = {
    "city_code": column("虚构城市稳定 ID", None, "城市代码"),
    "period": column("观测年份", "年", "面板年份"),
    "gdp_wan": column(GDP, "万元", "地区生产总值", "GDP"),
    "gdp_real_wan": column("实际地区生产总值，按不变价格计", "万元", "地区生产总值", "GDP"),
    "resident_pop": column(POPULATION, "万人", "人口"),
    "registered_pop": column("年末户籍人口", "万人", "人口"),
    "policy_year": POLICY,
    "digit_index": column("虚构数字指数", "指数"),
    "gdp_per_capita": column("外部预计算人均 GDP，用于验证正式重跑的依赖隔离", "元/人"),
}


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def csv_bytes(columns, rows):
    stream = StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def generate():
    central, external = [], []
    for i in range(1, 6):
        city = f"C{i:02}"
        for t in range(6):
            year = 2020 + t
            gdp, population = 100 * i + 10 * t, 10 * i + t
            missing = (i, t) == (2, 2)
            central.append((city, year, None if missing else gdp, population, 2014))
            wan = {(1, 0): 1001000, (3, 3): 3630000}.get((i, t), gdp * 10000)
            external.append((city, year, wan, wan * 4 // 5, population, population + 3,
                             2015 if (i, t) == (2, 0) else 2014, i + t, 999999))
    external.append(("C01", 2026, 1600000, 1280000, 16, 19, 2014, 7, 999999))
    files = {}
    for kind, columns, rows, name in (("authority", AUTHORITY, central, "F1 权威城市面板"),
                                      ("external", EXTERNAL, external, "F1 外部城市面板")):
        files[f"{kind}.csv"] = csv_bytes(columns, rows)
        files[f"{kind}.json"] = json_bytes({
            "name": name, "data_layer": "D1", "access_tier": "A0", "synthetic": True, "grain": "panel",
            "key_spec": {"key_fields": list(columns)[:2]}, "columns_meta": columns,
            "source_note": f"规范 fixtures_spec.md 的确定性 F1 {kind} 虚构样本。",
        })
    files["SHA256.json"] = json_bytes({
        "sha256": {name: sha256(body).hexdigest() for name, body in files.items()},
        "tests": ["CA-01", "CA-02", "CA-03", "CA-04"], "seed": None, "generator": "tools/build_f1_cda.py",
    })
    return files


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    destination = Path(__file__).resolve().parents[1] / "examples" / "cda"
    destination.mkdir(parents=True, exist_ok=True)
    for name, body in generate().items():
        path = destination / name
        if args.check:
            if path.read_bytes() != body:
                raise SystemExit(f"F1 bytes differ: {name}")
        else:
            path.write_bytes(body)
