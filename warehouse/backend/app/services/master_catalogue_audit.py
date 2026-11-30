"""Read-only CLI: python -m app.services.master_catalogue_audit master.csv report.json."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from app.services.canonical_rules import TYPES
from app.services.master_catalogue_bridge import crosswalk


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("master", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.master.resolve() == args.output.resolve():
        parser.error("output must not overwrite input")
    with args.master.open(encoding="utf-8-sig", newline="") as f:
        master = list(csv.DictReader(f))
    warehouse = [{k: row[k] for k in ("id", "category", "subcategory", "name")}
                 for row in TYPES.values()]
    rows = crosswalk(master, warehouse)
    result = {"schema": "carpot.master.crosswalk.v1", "apply_allowed": False,
              "master_count": len(master), "warehouse_count": len(warehouse),
              "counts": dict(Counter(row["status"] for row in rows)), "rows": rows}
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result["counts"], ensure_ascii=False))


if __name__ == "__main__":
    main()
