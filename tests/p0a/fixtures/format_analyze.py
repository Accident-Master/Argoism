import csv
import json
import sys

with open(sys.argv[1], encoding='utf-8', newline='') as source:
    values = [int(row['gdp']) for row in csv.DictReader(source) if row['gdp'] and row['gdp'][0] != '.']
with open(sys.argv[2], 'w', encoding='utf-8') as target:
    json.dump({'count':len(values), 'sum':sum(values)}, target)
