"""Isolated batch processing (dry-run by construction): reads a read-only source copy, writes only files in --out.

  python -m app.recognition.cli run --snapshot <aleto.sqlite3> --out <dir> [--oracle-dir D] [--partsbond ZIP] [--limit N]
  python -m app.recognition.cli perf --snapshot <aleto.sqlite3> --sizes 100,1000,10000,all --out <dir>
  python -m app.recognition.cli registry --snapshot <aleto.sqlite3> --out <dir> [--cards DIR] [--oracle-dir D] [--partsbond ZIP]
      OEM First: unique manufacturer-scoped OEMs -> OEM Registry from stored sources only (no network); writes
      oem_registry.json + coverage.json. `run --registry <oem_registry.json>` then decides offers number-first.

Two passes: (1) title-only decisions build the collective OEM index, (2) every offer is decided with the collective and
catalogue evidence (each offer excluded from its own vote). The old production path is run on the same rows for the
"old result" column. Nothing touches a database, the catalogue, stock or prices.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import time
from collections import Counter, defaultdict
from pathlib import Path

from app.recognition import adapters, analytics, collective as coll
from app.recognition.engine import RecognitionEngine, Sources

CSV_FIELDS = ["source_id", "catalogue", "source_title", "source_oem", "normalized_oem", "oem_scope", "manufacturer", "vehicle",
              "source_category", "price_uah", "condition", "old_result", "old_basis", "new_result", "canonical_type_id", "type_status",
              "attributes", "oem_status", "attribute_status", "compatibility_level", "compatibility_status", "master_status",
              "evidence", "contradictions", "decision_reason", "algorithm_version"]


def _resources():
    try:
        import psutil
        p = psutil.Process(os.getpid())
        return dict(rss_mb=round(p.memory_info().rss / 2 ** 20, 1), cpu_seconds=round(sum(p.cpu_times()[:2]), 1))
    except Exception:
        return {}


def old_decision(o):
    from app.services import aleto_evidence as ae
    from app.services.canonical_rules import TYPES

    base = dict(title=o["title"], manufacturer=o["manufacturer"], model=ae.model_line(o["model"]), oem=o["oem"], article=o["article"])
    types, basis = ae.offer_types(dict(paths=o["paths"]), base)
    return (TYPES[next(iter(types))]["name"] if len(types) == 1 else "; ".join(sorted(TYPES[t]["name"] for t in types)) if types else ""), basis or ""


def row(o, r, old):
    t, a = r["type"], r["attributes"]
    attrs = {k: a[k] for k in ("side", "position", "vertical", "depth", "pillar", "door", "role", "unit", "kit", "seat_row") if a[k] not in ("unknown", False)}
    ev = [f"{c['source']}:{c['rule']}" + (" [blocked:" + ",".join(c["blocked"]) + "]" if c.get("blocked") else "") for c in r["evidence"]["candidates"]]
    coll_s = r["evidence"]["collective"]
    if coll_s:
        ev.append(f"collective:{coll_s.get('independent_listings')} listings votes={coll_s.get('votes')}")
    if r["evidence"]["catalogue"]:
        ev.append(f"catalogue:prd={r['evidence']['catalogue'].get('prds')} cars={r['evidence']['catalogue'].get('modifications')}")
    contra = [n["candidate"] + ":" + ",".join(n["reasons"]) for n in r["evidence"]["negative"]] + a["conflicts"]
    e = r["oem"]["entries"]
    return dict(source_id=o["article"], catalogue=o["catalogue"], source_title=o["title"], source_oem=o["oem"],
                normalized_oem=";".join(x["code"] for x in e), oem_scope=";".join(x["scope"] for x in e), manufacturer=o["manufacturer"],
                vehicle=f"{o['model']} {o.get('year_from') or ''}-{o.get('year_to') or ''}".strip(),
                source_category=" | ".join("/".join(p) for p in o["paths"][:3]), price_uah=o.get("price_uah") or "", condition=o.get("condition") or "",
                old_result=old[0], old_basis=old[1], new_result=t.get("name") or ("∅" + t["proposed_type"] if t.get("proposed_type") else ""),
                canonical_type_id=t.get("type_id") or "", type_status=t["status"], attributes=json.dumps(attrs, ensure_ascii=False),
                oem_status=r["oem"]["status"], attribute_status=a["status"], compatibility_level=r["compatibility"]["level"],
                compatibility_status=r["compatibility"]["status"], master_status=r["master"]["status"], evidence=" | ".join(ev),
                contradictions=" | ".join(contra), decision_reason=t["reason"], algorithm_version=r["versions"]["engine"])


def run(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    offers = adapters.aleto_sqlite_offers(args.snapshot)
    if args.stride:
        offers = offers[:: args.stride]
    if args.limit:
        offers = offers[: args.limit]
    t_load = time.perf_counter() - t0
    first = RecognitionEngine(Sources())
    t1 = time.perf_counter()
    index = coll.build(offers, first)
    t_pass1 = time.perf_counter() - t1
    catalogue = None
    if args.oracle_dir or args.partsbond:
        from app.recognition.catalogue_index import CatalogueIndex
        catalogue = CatalogueIndex()
        if args.oracle_dir:
            catalogue.load_oracle_graphs(args.oracle_dir)
        if args.partsbond:
            catalogue.load_partsbond_epc(args.partsbond)
    reg = None
    if getattr(args, "registry", None):
        from app.recognition import oem_first
        reg = oem_first.load(args.registry)
    eng = RecognitionEngine(Sources(collective=index, catalogue=catalogue, registry=reg))
    t2 = time.perf_counter()
    lights, statuses = [], Counter()
    per_catalogue = defaultdict(lambda: dict(offers=0, old_typed=0, new_auto=0, new_types=set(), old_types=set(), oem_keys=set(),
                                             new_oem_auto=set(), conflicts=0, unresolved=0, priced=0, proposals=Counter()))
    with open(out / "CP01_RECOGNITION_RESULTS.csv", "w", encoding="utf-8-sig", newline="") as fr, \
            open(out / "CP01_CONFLICTS_REPORT.csv", "w", encoding="utf-8-sig", newline="") as fc, \
            open(out / "results.jsonl", "w", encoding="utf-8") as fj:
        wr, wc = csv.DictWriter(fr, CSV_FIELDS), csv.DictWriter(fc, CSV_FIELDS)
        wr.writeheader(), wc.writeheader()
        for o in offers:
            r = eng.recognise_offer(o)
            old = old_decision(o) if not args.skip_old else ("", "")
            line = row(o, r, old)
            wr.writerow(line)
            if r["type"]["status"] in ("CONFLICT", "AMBIGUOUS") or r["oem"]["status"] == "CONFLICT" or r["attributes"]["status"] == "CONFLICT":
                wc.writerow(line)
            fj.write(json.dumps(dict(catalogue=o["catalogue"], article=o["article"], type=r["type"], oem=r["oem"],
                                     attributes={k: v for k, v in r["attributes"].items() if k != "version"}, compatibility=r["compatibility"],
                                     master=r["master"], collective=r["evidence"]["collective"], version_key=r["version_key"]),
                                ensure_ascii=False, default=str) + "\n")
            lights.append(analytics.light(r, o))
            st = r["type"]["status"]
            statuses[st] += 1
            pc = per_catalogue[o["catalogue"]]
            pc["offers"] += 1
            pc["priced"] += bool(o.get("price_uah"))
            if old[0] and ";" not in old[0]:
                pc["old_typed"] += 1
                pc["old_types"].add(old[0])
            if st in ("VERIFIED", "HIGH_CONFIDENCE"):
                pc["new_auto"] += 1
                pc["new_types"].add(r["type"]["name"])
                if r["oem"]["status"] in ("VERIFIED", "HIGH_CONFIDENCE"):
                    pc["new_oem_auto"].update(e["key"] for e in r["oem"]["entries"])
            pc["conflicts"] += st in ("CONFLICT", "AMBIGUOUS")
            pc["unresolved"] += st in ("UNRESOLVED", "CANDIDATE")
            pc["oem_keys"].update(e["key"] for e in r["oem"]["entries"])
            if r["type"].get("proposed_type") and r["type"].get("kind") != "consumable":
                pc["proposals"][r["type"]["proposed_type"]] += 1
    t_pass2 = time.perf_counter() - t2
    summary = analytics.summarise(lights, sample=f"{args.snapshot} ({len(offers)} offer rows)", version_key=eng.version_key)
    cats = {k: dict(offers=v["offers"], priced=v["priced"], old_typed=v["old_typed"], old_distinct_types=len(v["old_types"]), new_automatic=v["new_auto"],
                    new_distinct_types=len(v["new_types"]), types_only_new=len(v["new_types"] - v["old_types"]), oem_keys=len(v["oem_keys"]),
                    oem_keys_with_automatic_type=len(v["new_oem_auto"]), conflicts=v["conflicts"], unresolved=v["unresolved"],
                    top_proposals=v["proposals"].most_common(5)) for k, v in sorted(per_catalogue.items())}
    perf = dict(rows=len(offers), load_seconds=round(t_load, 1), pass1_seconds=round(t_pass1, 1), pass2_seconds=round(t_pass2, 1),
                rows_per_second_pass2=round(len(offers) / t_pass2, 1) if t_pass2 else None, resources=_resources(),
                collective_keys=len(index.by_key), workers=1)
    (out / "summary.json").write_text(json.dumps(dict(statuses=statuses, perf=perf, analytics=summary, catalogues=cats,
                                                      versions=eng.versions), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(dict(statuses=statuses, perf=perf), ensure_ascii=False, default=str))


def perf(args):
    offers = adapters.aleto_sqlite_offers(args.snapshot)
    out = []
    for size in args.sizes.split(","):
        rows = offers if size == "all" else offers[: int(size)]
        eng = RecognitionEngine(Sources())
        t = time.perf_counter()
        idx = coll.build(rows, eng)
        p1 = time.perf_counter() - t
        eng2 = RecognitionEngine(Sources(collective=idx))
        t = time.perf_counter()
        for o in rows:
            eng2.recognise_offer(o)
        p2 = time.perf_counter() - t
        out.append(dict(rows=len(rows), pass1_seconds=round(p1, 2), pass2_seconds=round(p2, 2),
                        rows_per_second=round(len(rows) / p2, 1) if p2 else None, **_resources()))
        print(out[-1], flush=True)
    Path(args.out).mkdir(parents=True, exist_ok=True)
    (Path(args.out) / "perf.json").write_text(json.dumps(out, indent=1), encoding="utf-8")


def registry(args):
    from app.recognition import oem_first
    from app.recognition.catalogue_index import CatalogueIndex
    from app.recognition.catalogue_names import CatalogueNames
    offers = adapters.aleto_sqlite_offers(args.snapshot)
    cat = CatalogueIndex()
    if args.oracle_dir:
        cat.load_oracle_graphs(args.oracle_dir)
    if args.partsbond:
        cat.load_partsbond_epc(args.partsbond)
    names = CatalogueNames()
    oracle = None
    if args.oracle_index:
        from app.recognition.oracle_index import OracleFunctions, OracleIndex
        oracle = OracleFunctions(OracleIndex(args.oracle_index), args.article_prd)
    t = time.perf_counter()
    entries, nums = oem_first.build(offers, cards_dir=args.cards, catalogue=cat, names=names, oracle=oracle)
    seconds = round(time.perf_counter() - t, 2)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    versions = dict(catalogue_names=names.fingerprint(), catalogue=cat.fingerprint(), cards=str(args.cards or ""),
                    oracle=oracle.fingerprint() if oracle else None)
    oem_first.dump(entries, out / "oem_registry.json", source_versions=versions)
    cov = dict(offers=len(offers), numbers=len(entries), by_status=oem_first.coverage(entries, nums), seconds=seconds,
               sources=versions, note="stored sources only; no network request was made")
    (out / "coverage.json").write_text(json.dumps(cov, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(cov, ensure_ascii=False))


def main(argv=None):
    p = argparse.ArgumentParser(prog="carpot-recognition")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--snapshot", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--oracle-dir")
    r.add_argument("--partsbond")
    r.add_argument("--limit", type=int)
    r.add_argument("--stride", type=int, help="every n-th offer (a spread sample across catalogues)")
    r.add_argument("--skip-old", action="store_true")
    q = sub.add_parser("perf")
    q.add_argument("--snapshot", required=True)
    q.add_argument("--sizes", default="100,1000,10000,all")
    q.add_argument("--out", required=True)
    g = sub.add_parser("registry")
    g.add_argument("--snapshot", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("--cards", help="folder of already saved Aleto cards <article>.html.gz (never fetched here)")
    g.add_argument("--oracle-dir")
    g.add_argument("--partsbond")
    g.add_argument("--oracle-index", help="oracle_oem_index_v1.sqlite3 built by oracle_index.build from the owner's full export")
    g.add_argument("--article-prd", help="supplier article -> PRD rows fetched read-only for the matched articles")
    r.add_argument("--registry", help="oem_registry.json from the registry command (OEM First)")
    a = p.parse_args(argv)
    {"run": run, "perf": perf, "registry": registry}[a.cmd](a)


if __name__ == "__main__":
    main()
