"""CP-01 report artefacts from a mass run directory and the reference sets.

  python -m app.recognition.report --run <cli run dir> --out <docs/cp01> [--collective <index.json>]

Writes CP01_RECOGNITION_RESULTS.xlsx (reference-set rows with old and new decisions, summary, per-catalogue comparison,
proposals, conflict sample) and CP01_CONFLICTS_REPORT.csv. openpyxl is needed only here (report tooling).
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from app.recognition import benchmark as bm
from app.recognition.cli import CSV_FIELDS, row as result_row
from app.recognition.engine import RecognitionEngine, Sources


def reference_rows(collective=None):
    eng = RecognitionEngine.for_benchmark(collective=collective)
    out = []
    for name, items in (("gold", bm.load_gold()), ("holdout1", bm.load_holdout()), ("holdout2", bm.load_holdout2()), ("holdout3", bm.load_holdout3())):
        for i in items:
            old = bm.old_result(i)
            r = eng.recognise_offer(i)
            line = result_row(dict(i, paths=i["paths"]), r, (old["type_name"] or "; ".join(old["candidates"]), old["status"]))
            ref = i["ref"]
            new_name = r["type"].get("name")
            new_auto = r["type"]["status"] in ("VERIFIED", "HIGH_CONFIDENCE")
            line.update(set=name, item=i["gid"], split=i["split"], reference_types=";".join(ref["types"]) or "∅" + ref["proposed"],
                        reference_side=ref["side"], reference_position=ref["position"], reference_status=ref["usable"] and "usable" or "excluded",
                        old_outcome=_outcome(ref, old["accepted"], old["type_name"]), new_outcome=_outcome(ref, new_auto, new_name))
            out.append(line)
    return out


def _outcome(ref, accepted, name):
    if not ref["usable"]:
        return "excluded"
    if accepted:
        return "correct" if name in ref["types"] else "false_accept"
    return "right_abstain" if ref["no_master_type"] else "missed"


def write_xlsx(path, ref_rows, summary, conflicts):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Reference_sets"
    cols = ["set", "item", "split", *CSV_FIELDS, "reference_types", "reference_side", "reference_position", "reference_status", "old_outcome", "new_outcome"]
    ws.append(cols)
    for r in ref_rows:
        ws.append([r.get(c, "") for c in cols])
    ws2 = wb.create_sheet("Mass_summary")
    ws2.append(["metric", "definition", "numerator", "denominator", "value", "sample", "version_key"])
    for m in summary["analytics"]["metrics"]:
        ws2.append([m["metric"], m["definition"], m["numerator"], m["denominator"], m["value"], m["sample"], m["version_key"]])
    ws3 = wb.create_sheet("Catalogues")
    keys = ["offers", "priced", "old_typed", "old_distinct_types", "new_automatic", "new_distinct_types", "types_only_new", "oem_keys",
            "oem_keys_with_automatic_type", "conflicts", "unresolved", "top_proposals"]
    ws3.append(["catalogue", *keys])
    for cat, v in summary["catalogues"].items():
        ws3.append([cat, *[json.dumps(v[k], ensure_ascii=False) if isinstance(v[k], list) else v[k] for k in keys]])
    ws4 = wb.create_sheet("Proposed_types")
    ws4.append(["proposed type (no Master type)", "offers"])
    for name, n in summary["analytics"]["proposed_types"]:
        ws4.append([name, n])
    ws5 = wb.create_sheet("Conflicts_sample")
    ws5.append(CSV_FIELDS)
    for r in conflicts[:3000]:
        ws5.append([r.get(c, "") for c in CSV_FIELDS])
    for sheet in wb.worksheets:
        for c in sheet[1]:
            c.font = Font(bold=True)
        sheet.freeze_panes = "A2"
    wb.save(path)


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--run", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--collective")
    a = p.parse_args(argv)
    run, out = Path(a.run), Path(a.out)
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    with open(run / "CP01_CONFLICTS_REPORT.csv", encoding="utf-8-sig") as f:
        conflicts = list(csv.DictReader(f))
    coll = None
    if a.collective:
        from app.recognition.collective import CollectiveIndex
        coll = CollectiveIndex.load(a.collective)
    ref = reference_rows(coll)
    out.mkdir(parents=True, exist_ok=True)
    write_xlsx(out / "CP01_RECOGNITION_RESULTS.xlsx", ref, summary, conflicts)
    with open(out / "CP01_CONFLICTS_REPORT.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, CSV_FIELDS)
        w.writeheader()
        w.writerows(conflicts)
    with open(out / "CP01_REFERENCE_RESULTS.csv", "w", encoding="utf-8-sig", newline="") as f:
        cols = ["set", "item", "split", *CSV_FIELDS, "reference_types", "reference_side", "reference_position", "reference_status", "old_outcome", "new_outcome"]
        w = csv.DictWriter(f, cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(ref)
    print(dict(reference_rows=len(ref), conflicts=len(conflicts)))


if __name__ == "__main__":
    main()
