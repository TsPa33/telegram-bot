"""CP-01 benchmark: the old Aleto path and Recognition Engine 2.0 on the same frozen reference set.

Reference: app/data/recognition/cp01_gold_labels_v1.tsv (+ inputs json). Labels were committed before the engine
existed; they come from the seller title and independent catalogue evidence (PartsBond EPC / Oracle PRD) only.

Scoring (type dimension), per usable reference item:
  accepted      the system names one type automatically (old: any single type; new: VERIFIED / HIGH_CONFIDENCE)
  correct       accepted type is one of the acceptable names
  false_accept  accepted, but the reference names another type or says "no Master type"
  right_abstain no automatic type and the reference says "no Master type"
  missed        no automatic type although the reference names one
Rates: precision = correct / accepted; recall = correct / items with a Master type; coverage = accepted / items;
identified = (correct + right_abstain) / items (unresolved items count against it); FAR = false_accept / items;
abstention = not accepted / items. Side is scored only where the independent source states it (L/R).
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data" / "recognition"
SIDE = {"left": "L", "right": "R", "unknown": "?", None: "?", "center": "C"}
POS = {"front": "F", "rear": "R", "unknown": "?", None: "?"}


def load_gold(inputs=DATA / "cp01_gold_inputs_v1.json", labels=DATA / "cp01_gold_labels_v1.tsv"):
    items = {i["gid"]: i for i in json.loads(Path(inputs).read_text(encoding="utf-8"))["items"]}
    for line in Path(labels).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        gid, types, side, pos, pillar, kind, status, note = line.split("|")
        names = types.split(";")
        items[gid]["ref"] = dict(types=[] if names[0].startswith("∅") else names, no_master_type=names[0].startswith("∅"),
                                 proposed=names[0][1:] if names[0].startswith("∅") else "", side=side, position=pos, pillar=pillar,
                                 kind=kind, usable=status == "ok", note=note)
    return [items[k] for k in sorted(items)]


def old_result(item):
    """The production path before CP-01: aleto_evidence.offer_types (shared rules, then the market title classifier)."""
    from app.services import aleto_evidence as ae
    from app.services.canonical_rules import TYPES, surface

    base = dict(title=item["title"], manufacturer=item["manufacturer"], model=ae.model_line(item["model"]), oem=item["oem"],
                article=item["article"])
    types, basis = ae.offer_types(dict(paths=item["paths"]), base)
    parsed = surface(base)
    side = "unknown" if parsed["conflicts"] else parsed["side"]
    position = "unknown" if parsed["conflicts"] else parsed["position"]
    name = TYPES[next(iter(types))]["name"] if len(types) == 1 else None
    return dict(accepted=name is not None, type_name=name, side=side, position=position, status=basis or "none",
                candidates=sorted(TYPES[t]["name"] for t in types))


def new_result(item, engine):
    r = engine.recognise_offer(item)
    t = r["type"]
    return dict(accepted=t["status"] in ("VERIFIED", "HIGH_CONFIDENCE"), type_name=t.get("name"), side=r["attributes"]["side"],
                position=r["attributes"]["position"], status=t["status"], candidates=[c["name"] for c in t.get("candidates", [])],
                result=r)


def _proposed_names():
    """Reference "∅<function>" (no Master type when labelled) == the CP-01.8 proposed type made for exactly that function."""
    from app.recognition import proposed_types
    fn, types, _ = proposed_types.load()
    return {f: types[tid]["name"] for f, tid in fn.items()}


def score(items, results):
    c = Counter()
    rows = []
    proposed = _proposed_names()
    for item, res in zip(items, results):
        ref = item["ref"]
        if not ref["usable"]:
            c["excluded"] += 1
            continue
        c["items"] += 1
        c["with_master_type"] += bool(ref["types"])
        accepted_types = list(ref["types"]) + ([proposed[ref["proposed"]]] if ref["proposed"] in proposed else [])
        outcome = ("correct" if res["type_name"] in accepted_types else "false_accept") if res["accepted"] else (
            "right_abstain" if ref["no_master_type"] and ref["proposed"] not in proposed else
            "missed" if not ref["no_master_type"] else "missed_proposed")
        c[outcome] += 1
        side_truth, side = ref["side"], SIDE.get(res["side"], "?")
        if side_truth in ("L", "R"):
            c["side_scored"] += 1
            if side == side_truth:
                c["side_correct"] += 1
            elif side in ("L", "R"):
                c["side_wrong"] += 1
                if res["accepted"]:
                    c["side_wrong_accepted"] += 1
            else:
                c["side_unknown"] += 1
        pos_truth, pos = ref["position"], POS.get(res["position"], "?")
        if pos_truth in ("F", "R"):
            c["pos_scored"] += 1
            c["pos_correct" if pos == pos_truth else "pos_wrong" if pos in ("F", "R") else "pos_unknown"] += 1
        rows.append(dict(gid=item["gid"], split=item["split"], outcome=outcome, ref=";".join(ref["types"]) or "∅" + ref["proposed"],
                         got=res["type_name"] or "", status=res["status"], side_truth=side_truth, side=side))
    n = c["items"] or 1
    acc = c["correct"] + c["false_accept"]
    m = dict(items=c["items"], excluded=c["excluded"], with_master_type=c["with_master_type"], accepted=acc,
             correct=c["correct"], false_accept=c["false_accept"], right_abstain=c["right_abstain"], missed=c["missed"], missed_proposed=c["missed_proposed"],
             precision=round(c["correct"] / acc, 4) if acc else None,
             recall=round(c["correct"] / c["with_master_type"], 4) if c["with_master_type"] else None,
             coverage=round(acc / n, 4), identified=round((c["correct"] + c["right_abstain"]) / n, 4),
             false_acceptance_rate=round(c["false_accept"] / n, 4), abstention_rate=round(1 - acc / n, 4),
             side_scored=c["side_scored"], side_correct=c["side_correct"], side_wrong=c["side_wrong"], side_unknown=c["side_unknown"],
             side_wrong_among_accepted=c["side_wrong_accepted"],
             position_scored=c["pos_scored"], position_correct=c["pos_correct"], position_wrong=c["pos_wrong"])
    return m, rows


def load_holdout():
    return load_gold(DATA / "cp01_holdout_inputs_v1.json", DATA / "cp01_holdout_labels_v1.tsv")


def load_holdout3():
    return load_gold(DATA / "cp01_holdout3_inputs_v1.json", DATA / "cp01_holdout3_labels_v1.tsv")


def load_holdout2():
    return load_gold(DATA / "cp01_holdout2_inputs_v1.json", DATA / "cp01_holdout2_labels_v1.tsv")


def collective_index(path=None):
    """The collective OEM index of the full corpus (title-only first pass), if it was built; else None."""
    import os
    from app.recognition.collective import CollectiveIndex
    path = path or os.getenv("CP01_COLLECTIVE_INDEX", "")
    return CollectiveIndex.load(path) if path and Path(path).is_file() else None


def run(split="all", which=("old", "new"), engine=None):
    if split.startswith("holdout3"):
        items = [i for i in load_holdout3() if split == "holdout3" or i["split"] == split]
    elif split.startswith("holdout2"):
        items = [i for i in load_holdout2() if split == "holdout2" or i["split"] == split]
    elif split.startswith("holdout"):
        items = [i for i in load_holdout() if split == "holdout" or i["split"] == split]
    else:
        items = [i for i in load_gold() if split == "all" or i["split"] == split]
    out = {}
    for name in which:
        started = time.perf_counter()
        if name == "old":
            results = [old_result(i) for i in items]
        else:
            if engine is None:
                from app.recognition.engine import RecognitionEngine
                engine = RecognitionEngine.for_benchmark(collective=collective_index())
            results = [new_result(i, engine) for i in items]
        metrics, rows = score(items, results)
        metrics["seconds"] = round(time.perf_counter() - started, 2)
        out[name] = dict(metrics=metrics, rows=rows, results=results)
    return items, out


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--split", default="all", choices=("all", "dev", "test", "holdout", "holdout_A", "holdout_B", "holdout2", "holdout2_A", "holdout2_B", "holdout3", "holdout3_A", "holdout3_B"))
    p.add_argument("--which", default="old,new")
    p.add_argument("--errors", action="store_true")
    p.add_argument("--json", default="")
    a = p.parse_args(argv)
    items, out = run(a.split, tuple(a.which.split(",")))
    for name, r in out.items():
        print(name, json.dumps(r["metrics"], ensure_ascii=False))
        if a.errors:
            for row in r["rows"]:
                if row["outcome"] in ("false_accept", "missed") or (row["side_truth"] in "LR" and row["side"] in "LR" and row["side"] != row["side_truth"]):
                    print("  ", row)
    if a.json:
        Path(a.json).write_text(json.dumps({k: dict(metrics=v["metrics"], rows=v["rows"]) for k, v in out.items()}, ensure_ascii=False, indent=1),
                                encoding="utf-8")


if __name__ == "__main__":
    main()
