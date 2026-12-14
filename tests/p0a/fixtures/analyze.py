import csv
import json
import sys

with open(sys.argv[1], encoding="utf-8", newline="") as source:
    rows = list(csv.DictReader(source))
    measure = "gdp" if "gdp" in rows[0] else "population"
    values = [int(row[measure]) for row in rows if row[measure]]
with open(sys.argv[2], "w", encoding="utf-8") as target:
    json.dump({"count": len(values), "sum": sum(values)}, target)
