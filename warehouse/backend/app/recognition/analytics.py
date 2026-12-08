"""Analytics Engine: every figure carries its definition, numerator, denominator, sample and algorithm version.

Status shares are shares of decisions, not accuracy: accuracy exists only against a reference set (benchmark.py).
"""
from __future__ import annotations

from collections import Counter, defaultdict

AUTO = ("VERIFIED", "HIGH_CONFIDENCE")


def _m(metric, definition, num, den, sample, version_key, scope=None):
    return dict(metric=metric, definition=definition, numerator=int(num), denominator=int(den),
                value=round(num / den, 4) if den else None, sample=sample, version_key=version_key, scope=scope or {})


def summarise(rows, *, sample, version_key):
    """rows: iterable of light dicts (type_status, type_name, oem_key, oem_status, attribute_status, compatibility_status,
    master_status, manufacturer, model, catalogue, article, price_uah, category, proposed_type, kind)."""
    rows = list(rows)
    n = len(rows)
    c = Counter(r["type_status"] for r in rows)
    out = [
        _m("offers", "offer rows processed (one row per source catalogue and article)", n, n, sample, version_key),
        _m("type_automatic_share", "offers whose type status is VERIFIED or HIGH_CONFIDENCE / all offers", c["VERIFIED"] + c["HIGH_CONFIDENCE"], n, sample, version_key),
    ]
    for st in ("VERIFIED", "HIGH_CONFIDENCE", "CANDIDATE", "AMBIGUOUS", "CONFLICT", "UNRESOLVED", "REJECTED"):
        out.append(_m(f"type_status_{st.lower()}", f"offers with type status {st} / all offers", c[st], n, sample, version_key))
    for dim in ("oem_status", "attribute_status", "compatibility_status", "master_status"):
        cc = Counter(r[dim] for r in rows)
        for st, v in sorted(cc.items()):
            out.append(_m(f"{dim}_{st.lower()}", f"offers with {dim} {st} / all offers", v, n, sample, version_key))
    oem_keys = {r["oem_key"] for r in rows if r["oem_key"]}
    articles = {(r["catalogue"], r["article"]) for r in rows}
    types = {r["type_name"] for r in rows if r["type_status"] in AUTO and r["type_name"]}
    out += [
        _m("unique_oem_keys", "distinct manufacturer-scoped OEM keys (count; denominator = offers with an OEM)", len(oem_keys),
           sum(1 for r in rows if r["oem_key"]), sample, version_key),
        _m("unique_articles", "distinct (catalogue, article) source rows", len(articles), n, sample, version_key),
        _m("distinct_types_automatic", "distinct canonical types among automatic decisions (count)", len(types), len(types), sample, version_key),
        _m("price_coverage", "offers with a price / all offers", sum(1 for r in rows if r.get("price_uah")), n, sample, version_key),
        _m("oem_coverage", "offers with at least one OEM / all offers", sum(1 for r in rows if r["oem_key"]), n, sample, version_key),
        _m("compatibility_modification_level", "offers whose compatibility is proven for a modification / all offers",
           sum(1 for r in rows if r["compatibility_status"] == "VERIFIED"), n, sample, version_key),
    ]
    by_make = defaultdict(Counter)
    for r in rows:
        by_make[(r["manufacturer"], r["model"])][r["type_status"]] += 1
    coverage = []
    for (make, model), cc in sorted(by_make.items()):
        tot = sum(cc.values())
        coverage.append(dict(manufacturer=make, model=model, offers=tot, automatic=cc["VERIFIED"] + cc["HIGH_CONFIDENCE"],
                             conflict=cc["CONFLICT"] + cc["AMBIGUOUS"], unresolved=cc["UNRESOLVED"] + cc["CANDIDATE"], rejected=cc["REJECTED"]))
    proposals = Counter(r["proposed_type"] for r in rows if r.get("proposed_type") and r.get("kind") != "consumable")
    return dict(metrics=out, coverage=coverage, proposed_types=proposals.most_common(50), sample=sample, version_key=version_key)


def light(result, offer=None):
    o = offer or {}
    t = result["type"]
    return dict(type_status=t["status"], type_name=t.get("name"), oem_key=(result["oem"]["entries"][0]["key"] if result["oem"]["entries"] else ""),
                oem_status=result["oem"]["status"], attribute_status=result["attributes"]["status"],
                compatibility_status=result["compatibility"]["status"], master_status=result["master"]["status"],
                manufacturer=o.get("manufacturer", ""), model=o.get("model", ""), catalogue=o.get("catalogue", result["source"].get("catalogue") or ""),
                article=result["source"]["source_id"], price_uah=result["source"].get("price_uah"), proposed_type=t.get("proposed_type"),
                kind=t.get("kind"))
