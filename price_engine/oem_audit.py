"""Local audit of the Price Engine on accumulated Studio data: no network, no paid source, databases read-only.

    python -m price_engine.oem_audit --database DB --out DIR [--control control.json]

control.json: [{"oem": "...", "name": "...", "manufacturer": "Volvo", "model": "XC90", "year": 2016, "condition": "used",
                "side": "right", "position": "front"}]

Writes:
  control.json   every offer that concerns each control request: accepted or the reason it was rejected, for the
                 current engine and for the engine before Data Studio 1.0 (crawl data unread, exact OEM without a
                 recognised type rejected);
  coverage.json  for every OEM of every manufacturer: offers with this exact number and how many a used-part request
                 accepts, before and after.
"""
import argparse
import json
import sys
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from price_engine import contract, matching, pricing, sources
from price_engine.engine import Policy

UNTYPED = str(uuid.uuid5(uuid.NAMESPACE_URL, "carpot:point-search:untyped"))


def _legacy_function(parsed, wanted, name_phrase, exact):
    """matching.function of Price Engine 1.0 (d751b8d1), kept only to measure the change."""
    known = parsed["types"] | ({parsed["head"]} if parsed["head"] else set())
    if wanted in known:
        if parsed["head"] and parsed["head"] != wanted or len(parsed["types"]) > 1 and parsed["head"] != wanted:
            return None, "ambiguous_function"
        return "type", None
    if known:
        return None, "other_type" if exact else None
    words, own = parsed["phrase"].split(), name_phrase.split()
    if own and (words == own or len(own) > 1 and words[:len(own)] == own):
        return "name", None
    return None, "type_not_confirmed" if exact else None


@contextmanager
def legacy():
    function, tables = matching.function, sources.tables
    matching.function = _legacy_function
    sources.tables = lambda db: tables(db) - {"crawl_offers", "crawl_observations"}
    try:
        yield
    finally:
        matching.function, sources.tables = function, tables


def source_type(code, offers, parsed):
    votes = Counter()
    for article, offer in offers.by_article.items():
        if matching.oem_code(offer["oem"]) == code:
            p = parsed(article)
            votes.update({p["head"]} if p["head"] else p["types"])
    return votes.most_common(1)[0][0] if votes else UNTYPED


def evaluate(data, item, now, policy):
    """One control request: decisions for every offer that concerns it, and the price the engine would give."""
    offers = data.offers(item["manufacturer"])
    catalogues = data.catalogues(item["manufacturer"], item["model"], item.get("year"))
    code = matching.oem_code(item["oem"])
    cache = {}

    def parsed(article):
        if article not in cache:
            offer = offers.by_article[article]
            cache[article] = matching.parse(dict(offer, paths=tuple(sorted(offers.paths[article]))), item["manufacturer"], item["model"])
        return cache[article]

    request = contract.PriceRequest(
        canonical_type_id=item.get("type") or source_type(code, offers, parsed), name=item["name"], oem=[item["oem"]],
        manufacturer=item["manufacturer"], model=item["model"], generation=item.get("generation", ""), year=item.get("year"),
        modification=item.get("modification", ""), engine=item.get("engine", ""), condition=item.get("condition", "used"),
        placement=contract.Placement(side=item.get("side", "unknown"), position=item.get("position", "unknown")), currency="UAH")
    chosen, by_article, linked = [], {}, set()
    for article, offer in sorted(offers.by_article.items()):
        link = not offers.catalogues[article].isdisjoint(catalogues)
        if link or matching.oem_code(offer["oem"]) == code:
            chosen.append(offer)
            by_article[article] = parsed(article)
            if link:
                linked.add(article)
    trace = []
    accepted, rejected, found = matching.match(request, chosen, by_article, matching.exchange_rates(offers.by_article.values()), linked, trace)
    items, skipped, stale = pricing.choose(accepted, now, min_sample=policy.min_sample, fresh_days=policy.fresh_days, max_age_days=policy.max_age_days)
    used = {a["offer"]["article"] for a in items}
    reference = pricing.reference(items, found, "UAH", now, min_sample=policy.min_sample, stale=stale)
    rows = []
    for decision in trace:
        offer = offers.by_article[decision["article"]]
        state = "used_in_price" if decision["article"] in used else "accepted_not_used" if not decision["reason"] else "rejected"
        rows.append(dict(article=offer["article"], title=offer["title"], oem=offer["oem"], condition=offer["condition"],
                         uah=offer["uah"], usd=offer["usd"], observed_at=offer["observed_at"], url=offer["url"],
                         exact_oem=matching.oem_code(offer["oem"]) == code, basis=decision["basis"], tier=decision["tier"],
                         state=state, reason=decision["reason"], reason_uk=matching.REASONS.get(decision["reason"] or "", ""),
                         flags=decision["flags"]))
    rows.sort(key=lambda r: (not r["exact_oem"], r["state"] != "used_in_price", r["reason"] or "", r["article"]))
    return dict(request=request.model_dump(mode="json"), found=found, accepted=len(accepted), rejected=dict(rejected),
                skipped=dict(skipped), reference=reference, offers=rows)


def coverage(data, makers, policy, now):
    """Exact-number coverage for a used-part request on every accumulated OEM."""
    result = {}
    for maker in makers:
        offers = data.offers(maker)
        groups = defaultdict(list)
        for article, offer in offers.by_article.items():
            code = matching.oem_code(offer["oem"])
            if code:
                groups[code].append(article)
        rates = matching.exchange_rates(offers.by_article.values())
        parsed = {a: matching.parse(dict(offers.by_article[a], paths=tuple(sorted(offers.paths[a]))), maker, "") for a in offers.by_article}
        for code, articles in groups.items():
            if not contract.re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./()-]{2,39}", code) or contract._VIN.search(code):
                continue  # not a part number (a VIN or free text in the OEM field)
            kind = Counter(t for a in articles for t in ({parsed[a]["head"]} if parsed[a]["head"] else parsed[a]["types"])).most_common(1)
            request = contract.PriceRequest(canonical_type_id=kind[0][0] if kind else UNTYPED, name="деталь", oem=[code[:40]],
                                            manufacturer=maker[:60], model="any", condition="used", currency="UAH")
            accepted, rejected, _ = matching.match(request, [offers.by_article[a] for a in articles], {a: parsed[a] for a in articles}, rates, set())
            result[(maker, code)] = dict(offers=len(articles), accepted=len(accepted), rejected=dict(rejected))
    return result


def makers_of(databases):
    found = set()
    for path in databases:
        db = sources.read_only(path)
        try:
            found |= {r[0] for r in db.execute("SELECT DISTINCT manufacturer FROM jobs")}
        finally:
            db.close()
    return sorted(found)


def summary(table):
    s = Counter()
    reasons = Counter()
    for row in table.values():
        s["oem"] += 1
        s["offers"] += row["offers"]
        s["oem_with_price"] += row["accepted"] >= 1
        s["oem_with_3"] += row["accepted"] >= 3
        s["accepted_offers"] += row["accepted"]
        reasons.update(row["rejected"])
    return dict(s, rejections=dict(reasons.most_common()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database", type=Path, action="append", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--control", type=Path)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    args.out.mkdir(parents=True, exist_ok=True)
    now, policy = datetime.now(timezone.utc), Policy()
    dump = lambda name, value: (args.out / name).write_text(json.dumps(value, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    if args.control:
        control = json.loads(args.control.read_text(encoding="utf-8"))
        report = []
        for item in control:
            with legacy():
                before = evaluate(sources.StudioData(args.database), item, now, policy)
            after = evaluate(sources.StudioData(args.database), item, now, policy)
            report.append(dict(oem=item["oem"], name=item["name"], before={k: v for k, v in before.items() if k != "offers"}, after=after))
            m = after["reference"]
            print(f"{item['oem']} {item['name']}: before {before['accepted']}/{before['found']} -> {before['reference'].get('recommended')}; "
                  f"after {after['accepted']}/{after['found']} -> {m.get('recommended')} ({m.get('minimum')}..{m.get('maximum')}, {m.get('confidence')})")
        dump("control.json", report)
    makers = makers_of(args.database)
    with legacy():
        before = coverage(sources.StudioData(args.database), makers, policy, now)
    after = coverage(sources.StudioData(args.database), makers, policy, now)
    per_maker = defaultdict(lambda: dict(before=Counter(), after=Counter()))
    for (maker, _), row in before.items():
        per_maker[maker]["before"]["oem"] += 1
        per_maker[maker]["before"]["with_price"] += row["accepted"] >= 1
    for (maker, _), row in after.items():
        per_maker[maker]["after"]["oem"] += 1
        per_maker[maker]["after"]["with_price"] += row["accepted"] >= 1
    result = dict(generated=now.isoformat(), makers=makers, before=summary(before), after=summary(after),
                  per_maker={m: {k: dict(v) for k, v in d.items()} for m, d in sorted(per_maker.items())})
    dump("coverage.json", result)
    print("coverage before:", json.dumps({k: v for k, v in result["before"].items() if k != "rejections"}))
    print("coverage after: ", json.dumps({k: v for k, v in result["after"].items() if k != "rejections"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
