"""OEM First pipeline over already stored data: offers -> unique manufacturer-scoped OEMs -> catalogue facts -> OEM Registry.

Order of evidence per number (each source kept apart, none merged into another):
  1. make + OEM normalisation (oem.parse; the make of the listing scopes the number; formats only flag);
  2. OEM Registry already confirmed (database rows, human decisions)                 - knowledge.load_registry
  3. Oracle TecDoc: stored article-graph exports (PRD -> canonical type via PRD_TYPES); the live adapter is a separate,
     owner-approved source (it runs on the Oracle VM; its load must be checked first);
  4. PartsBond EPC already bought (existence of the number for one VIN; machine-translated labels are not types);
  5. Aleto cards already saved (catalogue name EN -> catalogue_names table; replacements; applications as listed);
  6. external shop catalogues: manual reference only (their terms forbid automated access);
  7-9. canonical type from the catalogue name, Master mapping, comparison with the seller's title (engine._oem_first);
  10. text Recognition Engine when no catalogue fact decides.
A number is looked up once; the registry is reused by every listing and every client.
"""
from __future__ import annotations

import gzip
import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from app.recognition import aleto_card, oem as oemlib
from app.recognition.catalogue_names import CatalogueNames
from app.recognition.registry import Evidence, OemRegistry, RegistryEntry, decide


def unique_numbers(offers):
    """SCOPE:CODE -> {raw spellings, listings, articles}. Aftermarket-format and non-numbers are kept apart (not usable)."""
    out = defaultdict(lambda: dict(raw=set(), listings=0, articles=set(), usable=True))
    for o in offers:
        for e in oemlib.parse(o.get("oem") or "", o.get("manufacturer") or ""):
            d = out[e.key]
            d["raw"].add(e.raw)
            d["listings"] += 1
            d["articles"].add(str(o.get("article")))
            d["usable"] = d["usable"] and oemlib.usable(e)
    return out


def build(offers, *, cards_dir=None, catalogue=None, names=None, retrieved_at=None, oracle=None):
    """Registry entries for every number of `offers` from stored sources only (no network)."""
    names = names or CatalogueNames()
    from app.services.canonical_rules import PRD_TYPES, TYPES

    nums = unique_numbers(offers)
    entries = []
    for key, d in nums.items():
        scope, code = key.split(":", 1)
        e = RegistryEntry(key=key, scope=scope, code=code, raw=sorted(d["raw"]))
        if not d["usable"]:
            e.status, e.reason = "REJECTED", "not a part number of this make (aftermarket article format or not a number)"
            entries.append(e)
            continue
        if catalogue is not None:
            o = catalogue.oracle.get(key)
            if o:
                types = {TYPES[PRD_TYPES[p]]["name"] for p in o["prds"] if p in PRD_TYPES}
                e.evidence.append(Evidence(source="oracle_exports", ref=",".join(map(str, sorted(o["cars"]))),
                                           name="PRD " + ",".join(map(str, sorted(o["prds"]))),
                                           type_name=next(iter(types)) if len(types) == 1 else None, mapping="PRD_TYPES"))
                e.applications.append(dict(source="oracle_exports", level="catalogue_modification", modifications=sorted(o["cars"]),
                                           note="article graph of these modifications; not a VIN fitment"))
            if catalogue.epc.get(key):
                tag, group, node, side = catalogue.epc[key][0]
                e.evidence.append(Evidence(source="partsbond_epc", ref=tag, name=node, lang="en-mt", type_name=None,
                                           mapping="exists for the VIN of the EPC; label machine-translated, not a type"))
        if oracle is not None:
            fn = oracle.function(scope, code)
            if fn:
                f = fn["function"]
                e.evidence.append(Evidence(
                    source="oracle_tecdoc", ref=f"{fn['suppliers']} suppliers / {fn['articles']} articles" + (f" (base {fn['code_used']})" if fn["base_number"] else ""),
                    name="; ".join(sorted({n for v in fn["prd_names"].values() for n in v}))[:300] or None, lang="ru",
                    type_name=f if f and not f.startswith("∅") else None,
                    # a TecDoc PRD without a CarPot type is kept as a name only: Russian PRD wording is not comparable with
                    # the Ukrainian functions of titles, so it never contradicts a title
                    function=f if f and not f.startswith("∅") else None,
                    mapping=("PRD consensus" + (", base number without revision letters" if fn["base_number"] else "")) if f else
                            f"no reliable function (top share {fn.get('share')})", support=fn["suppliers"],
                    source_version=oracle.fingerprint()))
                if not f:
                    e.evidence[-1].name = e.evidence[-1].name or "articles without PRD"
        if cards_dir:
            for art in sorted(d["articles"]):
                p = Path(cards_dir) / f"{art}.html.gz"
                if p.exists():
                    page = gzip.open(p).read().decode("utf-8", "replace")
                    card = aleto_card.parse(page)
                    ev, repl, apps = aleto_card.evidence(art, card, code, names=names, retrieved_at=retrieved_at)
                    if ev:
                        e.evidence.append(ev)
                        e.catalog_name = e.catalog_name or ev.name
                        e.replacements += [r for r in repl if r not in e.replacements]
                        e.applications += apps
                        break          # one card per number: the number is the identity, not the listing
        entries.append(decide(e))
    return entries, nums


def dump(entries, path, *, source_versions=None):
    Path(path).write_text(json.dumps(dict(version="carpot.oem.registry.v1", source_versions=source_versions or {},
                                          entries=[e.to_dict() for e in entries]), ensure_ascii=False), encoding="utf-8")


def load(path) -> OemRegistry:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = []
    for d in data["entries"]:
        d = dict(d)
        d["evidence"] = [Evidence(**x) for x in d.get("evidence", [])]
        entries.append(RegistryEntry(**d))
    return OemRegistry(entries, source_versions=data.get("source_versions"))


def coverage(entries, nums):
    by = defaultdict(lambda: dict(numbers=0, listings=0))
    for e in entries:
        s = by[e.status]
        s["numbers"] += 1
        s["listings"] += nums[e.key]["listings"]
    return dict(by)
