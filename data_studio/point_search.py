"""Point search of one or several OEM numbers through the existing Price Engine (no new matching logic).

    python point_search.py --database DB --data-dir DIR [--external] OEM:"name" [OEM:"name" ...]

The part type is the one the Price Engine itself gives to the name (matching.parse). Without --external only the
accumulated Studio data and the engine's own cache are read. With --external the engine's own limits apply:
at most 3 source pages per part, 3 s between requests, robots.txt, a stop on 401/403/429.
"""
import argparse
import json
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

from price_engine import contract, matching
from price_engine.sources import StudioData
from price_engine.worker import build_engine, load_config


def source_type(oem, offers, args):
    """The type the engine itself gives to the accumulated offers with this OEM (title and source category)."""
    votes = Counter()
    for article, offer in offers.by_article.items():
        if matching.oem_code(offer["oem"]) != matching.oem_code(oem):
            continue
        parsed = matching.parse(dict(offer, paths=tuple(sorted(offers.paths[article]))), args.manufacturer, args.model)
        votes.update({parsed["head"]} if parsed["head"] else parsed["types"])
    return votes.most_common(1)[0][0] if votes else None


def request_for(oem, name, args, offers):
    parsed = matching.parse(dict(title=name, oem=oem, article="", paths=()), args.manufacturer, args.model)
    kind = source_type(oem, offers, args) or parsed["head"] or (sorted(parsed["types"])[0] if parsed["types"] else None)
    if not kind:
        # No type in the Master list: the engine then accepts offers whose own name matches (matching.function).
        kind = str(uuid.uuid5(uuid.NAMESPACE_URL, "carpot:point-search:untyped"))
    return contract.PriceRequest(canonical_type_id=kind, name=name, oem=[oem], manufacturer=args.manufacturer,
                                 model=args.model, generation=args.generation, year=args.year,
                                 modification=args.modification, engine=args.engine,
                                 placement=contract.Placement(side=parsed["side"] if parsed["side"] in ("left", "right") else "unknown",
                                                              position=parsed["position"] if parsed["position"] in ("front", "rear") else "unknown"),
                                 condition="used", currency=args.currency)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database", type=Path, action="append", required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--external", action="store_true")
    parser.add_argument("--manufacturer", default="Volvo")
    parser.add_argument("--model", default="XC90")
    parser.add_argument("--generation", default="II (256)")
    parser.add_argument("--year", type=int, default=2016)
    parser.add_argument("--modification", default="T6 AWD")
    parser.add_argument("--engine", default="T6")
    parser.add_argument("--currency", default="UAH", choices=("UAH", "USD"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("parts", nargs="+", metavar='OEM:"name"')
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    args.data_dir.mkdir(parents=True, exist_ok=True)
    config_path = args.data_dir / "point-search.json"
    config_path.write_text(json.dumps(dict(server_url="https://127.0.0.1", worker_id="point-search", data_dir=str(args.data_dir),
                                           databases=[str(p.resolve()) for p in args.database],
                                           policy=dict(external_enabled=args.external))), encoding="utf-8")
    engine = build_engine(load_config(config_path))
    offers = StudioData([p.resolve() for p in args.database]).offers(args.manufacturer)
    report = []
    for item in args.parts:
        oem, _, name = item.partition(":")
        request = request_for(oem.strip(), name.strip(), args, offers)
        started = time.monotonic()
        answer = engine.run(request)
        seconds = round(time.monotonic() - started, 2)
        market = (answer.get("result") or answer).get("market_reference") or answer.get("market_reference") or {}
        search = (answer.get("result") or answer).get("search") or answer.get("search") or {}
        row = dict(oem=request.oem[0], name=request.name, type=str(request.canonical_type_id), state=answer.get("state"),
                   found=market.get("found"), accepted=market.get("accepted"), recommended=market.get("recommended"),
                   low=market.get("low"), high=market.get("high"), currency=market.get("currency"),
                   external=search.get("external"), external_pages=search.get("external_pages"), seconds=seconds)
        report.append(row)
        print(json.dumps(row, ensure_ascii=False, default=str))
    if args.out:
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
