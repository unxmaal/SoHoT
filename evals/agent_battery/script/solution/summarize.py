import csv
import sys

with open(sys.argv[1], newline="", encoding="utf-8") as f:
    total = sum(float(row["amount"]) for row in csv.DictReader(f))
print(f"{total:.2f}")
