"""Actual (not forecast) evaluation of the engine on a private VIN list.

Input CSV columns: VIN, declared reference (e.g. "AUDI Q7 2018"); the reference is
used ONLY to score results, never as decoder input. Per-VIN output (contains
client VINs) must stay private; the report prints aggregates and masked VINs.

    python evaluate.py --vins vpic_results_120.csv --vin-col VIN --ref-col Заявлено --group-col Набір \
        --out D:/private/results  [--snapshot oracle_snapshot.sqlite3 --vpic DSN --astra DSN]
"""
import argparse
import csv
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services.vin_intelligence import normalize as nz  # noqa: E402
from app.services.vin_intelligence.catalogue import SnapshotCatalogue, maker_key  # noqa: E402
from app.services.vin_intelligence.engine import Engine  # noqa: E402
from app.services.vin_intelligence.providers.astra import Astra  # noqa: E402
from app.services.vin_intelligence.providers.nhtsa_local import NhtsaLocal  # noqa: E402
from app.services.vin_intelligence.providers.rules import Rules, vpic_wmi_lookup  # noqa: E402
from app.services.vin_intelligence.questions import apply_answer  # noqa: E402

MAKES = {"VW": "VOLKSWAGEN", "VOLKSWAGEN": "VOLKSWAGEN", "AUDI": "AUDI", "SKODA": "SKODA", "PORSCHE": "PORSCHE",
         "VOLVO": "VOLVO", "DAF": "DAF"}


def mask(vin):
    return vin[:8] + "*" * 6 + vin[14:] if len(vin) == 17 else vin


def parse_reference(text):
    words = str(text or "").replace(",", " ").split()
    if not words:
        return None, None, None
    make = MAKES.get(words[0].upper(), words[0].upper())
    year = next((int(w) for w in words[1:] if w.isdigit() and len(w) == 4), None)
    model = " ".join(w for w in words[1:] if not (w.isdigit() and len(w) == 4)) or None
    return make, model, year


def model_ok(declared, row):
    """Declared model (e.g. 'Q7', 'Golf', 'XC60') vs engine facts and candidate models."""
    if not declared:
        return None
    words = {nz.key(w) for w in declared.split() if nz.key(w)} | {nz.key(declared)}
    names = [row.get("fact_model") or "", row.get("fact_model_family") or ""] + row["candidate_models"]
    found = [n for n in names if n]
    if not found:
        return None
    return any(any(nz.key(n).startswith(w) or nz.model_family(n) == w for w in words) for n in found)


def one_answer_resolves(result, candidates_by_id):
    q = result.get("question")
    if not q or not result["candidates"]:
        return False
    pool = [candidates_by_id[c["source_modification_id"]] for c in result["candidates"] if c["source_modification_id"] in candidates_by_id]
    return all(len(apply_answer(q["field"], o["value"], pool)) <= 1 for o in q["options"] if o["value"] is not None)


def simulate(pool, facts, depth):
    """Remaining candidate counts after up to ``depth`` smart questions, assuming in turn that
    each candidate is the true one (uniform prior) and the user answers its value."""
    from app.services.vin_intelligence.questions import _values, next_question
    out = []
    for truth in pool:
        remaining, answered = list(pool), set()
        for _ in range(depth):
            q = next_question(remaining, facts, answered)
            if not q:
                break
            value = next((v for v in _values(q["field"], truth) if v is not None), None)
            if value is None:
                break                                    # the true car does not state it: «Не знаю»
            remaining = apply_answer(q["field"], value, remaining)
            answered.add(q["field"])
        out.append(len(remaining))
    return out


BINS = (("0", 0, 0), ("1", 1, 1), ("2-3", 2, 3), ("4-9", 4, 9), ("10-20", 10, 20), (">20", 21, 10 ** 9))


def bin_of(n):
    return next(name for name, lo, hi in BINS if lo <= n <= hi)


def run(args):
    engine = Engine([NhtsaLocal(args.vpic), Astra(args.astra), Rules(wmi_lookup=vpic_wmi_lookup(args.vpic))],
                    SnapshotCatalogue(args.snapshot), timeout=args.timeout)
    rows = list(csv.DictReader(open(args.vins, encoding="utf-8-sig")))
    out_rows = []
    for item in rows:
        vin = item[args.vin_col].strip().upper()
        declared = item.get(args.ref_col, "")
        group = item.get(args.group_col, "")
        t = time.perf_counter()
        result = engine.identify(vin)
        elapsed = (time.perf_counter() - t) * 1000
        facts = result["facts"]
        f = lambda k: facts[k]["value"] if k in facts else None
        # candidate dicts with attributes (for the one-answer simulation)
        cands = {}
        if result["candidates"] or result["other_candidates"]:
            from app.services.vin_intelligence import catalogue as cat
            for c in result["candidates"] + result["other_candidates"]:
                cands[c["source_modification_id"]] = {**c, "attributes": engine.catalogue.attributes(c["kind"], c["source_modification_id"]),
                                                      "model_interval": None}
        facts_obj = engine.decode(vin)["facts"]
        primary_pool = [cands[c["source_modification_id"]] for c in result["candidates"]]
        sim1 = simulate(primary_pool, facts_obj, 1) if len(primary_pool) > 1 else [len(primary_pool)]
        sim2 = simulate(primary_pool, facts_obj, 2) if len(primary_pool) > 1 else sim1
        ref_make, ref_model, ref_year = parse_reference(declared)
        models = sorted({c["model"] for c in result["candidates"]}) or sorted({c["model"] for c in result["other_candidates"]})
        row = {
            "vin": vin, "group": group, "declared": declared, "status": result["status"],
            "fact_make": f("manufacturer"), "fact_model": f("model"), "fact_model_family": f("model_family"),
            "fact_year": f("year"), "fact_engine_code": f("engine_code"), "fact_power_kw": f("power_kw"),
            "fact_fuel": f("fuel"), "fact_drive": f("drive"), "fact_displacement_cc": f("displacement_cc"),
            "fact_electrification": f("electrification"),
            "scanned_modifications": result["catalogue"]["modifications_scanned"],
            "candidates": len(result["candidates"]), "other_candidates": len(result["other_candidates"]),
            "excluded": result["excluded_count"], "candidate_models": models,
            "generation_identified": len(models) == 1,
            "question": result["question"]["field"] if result["question"] else None,
            "one_answer_resolves": one_answer_resolves(result, cands),
            "oracle_id": result["candidates"][0]["source_modification_id"] if result["status"] == "resolved" else None,
            "automatic": result["automatic"], "conflicts": [c["field"] for c in result["conflicts"]],
            "sources": sorted({s for k in facts.values() for s in k["sources"]}),
            "providers": {k: v["status"] for k, v in result["providers"].items()},
            "astra_configurations": result["pattern_configurations"],
            "elapsed_ms": round(elapsed, 1), "paid_requests": result["paid_requests"],
            "after1_expected": round(statistics.mean(sim1), 2) if result["candidates"] else 0,
            "after1_worst": max(sim1) if result["candidates"] else 0,
            "after2_expected": round(statistics.mean(sim2), 2) if result["candidates"] else 0,
            "after2_worst": max(sim2) if result["candidates"] else 0,
            "reduction_pct": round(100 * (1 - len(result["candidates"]) / result["catalogue"]["modifications_scanned"]), 1)
            if result["catalogue"]["modifications_scanned"] and result["candidates"] else None,
            "oracle_ids": [c["source_modification_id"] for c in result["candidates"]][:200],
        }
        row["make_ok"] = (maker_key(row["fact_make"]) == maker_key(ref_make)) if row["fact_make"] and ref_make else None
        row["model_ok"] = model_ok(ref_model, row)
        row["wrong_identification"] = row["make_ok"] is False or row["model_ok"] is False
        out_rows.append(row)
        print(f'{mask(vin)} {group:8} {declared[:22]:22} {row["status"]:14} make={row["fact_make"]} '
              f'model={row["fact_model_family"]} cands={row["candidates"]}+{row["other_candidates"]} '
              f'q={row["question"]} {row["elapsed_ms"]}ms', flush=True)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "vin_eval_rows.json", "w", encoding="utf-8") as fh:
        json.dump(out_rows, fh, ensure_ascii=False, indent=1)
    with open(out / "vin_eval_rows.csv", "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(out_rows[0]))
        w.writeheader()
        w.writerows(out_rows)
    summary = summarize(out_rows)
    with open(out / "vin_eval_summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=1)
    print(json.dumps(summary, ensure_ascii=False, indent=1))


def reconciled(rows):
    """Every VIN in exactly one category; totals add up to the denominator."""
    def category(r):
        if r["status"] == "not_found":
            return "no_data"
        if r["status"] == "unavailable":
            return "unavailable"
        if r["status"] == "partial":
            return "make_only"
        if r["status"] == "catalogue_gap":
            return "catalogue_gap"
        if not r["candidates"] and r["other_candidates"]:
            return "only_unsupported_candidates"
        return "candidates"
    cats = Counter(category(r) for r in rows)
    with_c = [r for r in rows if r["candidates"]]

    def bins(key):
        return {name: sum(1 for r in with_c if bin_of(int(r[key] + 0.5)) == name) for name, _, _ in BINS if name != "0"}
    reductions = [r["reduction_pct"] for r in with_c if r["reduction_pct"] is not None]
    med = lambda k: statistics.median(r[k] for r in with_c) if with_c else None
    return {
        "denominator": len(rows), "categories": dict(cats), "categories_sum": sum(cats.values()),
        "vins_with_candidates": len(with_c),
        "bins_before": bins("candidates"), "bins_after1_worst": bins("after1_worst"),
        "bins_after1_expected": bins("after1_expected"), "bins_after2_worst": bins("after2_worst"),
        "bins_after2_expected": bins("after2_expected"),
        "median_initial_pool": statistics.median(r["scanned_modifications"] for r in with_c) if with_c else None,
        "median_before": med("candidates"), "median_after1_expected": med("after1_expected"),
        "median_after1_worst": med("after1_worst"), "median_after2_expected": med("after2_expected"),
        "median_after2_worst": med("after2_worst"),
        "median_reduction_pct": statistics.median(reductions) if reductions else None,
        "mean_reduction_pct": round(statistics.mean(reductions), 1) if reductions else None,
        "reduction_ge_75pct": sum(1 for x in reductions if x >= 75), "reduction_ge_90pct": sum(1 for x in reductions if x >= 90),
        "le9_before": sum(1 for r in with_c if r["candidates"] <= 9),
        "le9_after1_worst": sum(1 for r in with_c if r["after1_worst"] <= 9),
        "le9_after2_worst": sum(1 for r in with_c if r["after2_worst"] <= 9),
    }


def summarize(rows):
    def share(pred, subset):
        n = len(subset)
        k = sum(1 for r in subset if pred(r))
        return {"count": k, "of": n, "pct": round(100 * k / n, 1) if n else None}

    def block(subset):
        with_cands = [r for r in subset if r["candidates"]]
        counts = [r["candidates"] for r in with_cands]
        return {
            "vins": len(subset),
            "make_identified": share(lambda r: r["fact_make"], subset),
            "make_correct": share(lambda r: r["make_ok"] is True, subset),
            "model_identified": share(lambda r: r["fact_model_family"] or r["candidate_models"], subset),
            "model_correct_vs_declared": share(lambda r: r["model_ok"] is True, subset),
            "generation_identified": share(lambda r: r["generation_identified"], subset),
            "single_modification": share(lambda r: r["status"] == "resolved", subset),
            "automatic_preselect": share(lambda r: r["automatic"], subset),
            "candidates_2_3": share(lambda r: 2 <= r["candidates"] <= 3, subset),
            "candidates_le_3": share(lambda r: 1 <= r["candidates"] <= 3, subset),
            "candidates_4_10": share(lambda r: 4 <= r["candidates"] <= 10, subset),
            "candidates_gt_10": share(lambda r: r["candidates"] > 10, subset),
            "no_candidates": share(lambda r: not r["candidates"] and not r["other_candidates"], subset),
            "only_other_candidates": share(lambda r: not r["candidates"] and r["other_candidates"], subset),
            "one_answer_resolves": share(lambda r: r["one_answer_resolves"], subset),
            "wrong_identification": share(lambda r: r["wrong_identification"], subset),
            "catalogue_gap": share(lambda r: r["status"] == "catalogue_gap", subset),
            "statuses": dict(Counter(r["status"] for r in subset)),
            "candidates_median": statistics.median(counts) if counts else None,
            "candidates_p90": sorted(counts)[int(0.9 * (len(counts) - 1))] if counts else None,
            "elapsed_ms_p50": statistics.median(r["elapsed_ms"] for r in subset) if subset else None,
            "elapsed_ms_max": max((r["elapsed_ms"] for r in subset), default=None),
            "paid_requests": sum(r["paid_requests"] for r in subset),
            "modification_accuracy": "not measurable: no independent modification-level reference",
        }
    by_make = defaultdict(list)
    for r in rows:
        by_make[parse_reference(r["declared"])[0] or "?"].append(r)
    return {"reconciled": reconciled(rows), "reconciled_by_make": {k: reconciled(v) for k, v in sorted(by_make.items())},
            "all": block(rows), "by_declared_make": {k: block(v) for k, v in sorted(by_make.items())},
            "by_group": {g: block([r for r in rows if r["group"] == g]) for g in sorted({r["group"] for r in rows})}}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--vins", required=True)
    p.add_argument("--vin-col", default="VIN")
    p.add_argument("--ref-col", default="Заявлено")
    p.add_argument("--group-col", default="Набір")
    p.add_argument("--out", required=True)
    p.add_argument("--snapshot", default="D:/CarPot/VIN_INTELLIGENCE_DATA/oracle_snapshot.sqlite3")
    p.add_argument("--vpic", default="postgresql://postgres@127.0.0.1:55442/vpic")
    p.add_argument("--astra", default="postgresql://postgres@127.0.0.1:55442/vin_intelligence")
    p.add_argument("--timeout", type=float, default=6.0)
    run(p.parse_args())
