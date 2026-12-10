"""Stage F: Oracle modification resolver.

* A candidate is EXCLUDED only by a reliable (hard) fact that contradicts a value the
  catalogue actually states. Missing values never exclude.
* ASTRA configurations are a JOINT constraint (power + engine + volume + ... of one
  approval together). A candidate no configuration supports is not excluded: it is
  moved to ``other`` (shown on request), because ASTRA is not exhaustive.
* Electrified powertrains: decoder power is often the combustion engine, catalogue
  power the system — no power exclusion against hybrids. A hybrid VIN is never
  matched to a non-hybrid modification (B5 MHEV is not a T5).
"""
import re

from app.services import vin_resolution_policy as policy
from app.services.vin_intelligence import evidence as ev
from app.services.vin_intelligence import normalize as nz

_ELECTRIC = re.compile(r"hybrid|гибрид|гібрид|электр|електр|electric|phev|\bhev\b|plug-?in|e-?tron|\bgte\b|twin engine|recharge|\bt8\b", re.I)
# Oracle commercial PlatformType values (complete list of the 1Q2018 snapshot), by stems after nz.key().
_PLATFORM_STEMS = (("седельн", "tractor"), ("сідельн", "tractor"), ("tractor", "tractor"), ("шасси", "chassis"),
                   ("шасі", "chassis"), ("chassis", "chassis"), ("самосвал", "tipper"), ("автобус", "bus"),
                   ("бетономеш", "mixer"), ("коммунальн", "municipal"))


def platform(raw):
    k = nz.key(raw)
    return next((v for stem, v in _PLATFORM_STEMS if nz.key(stem) in k), None)


_PLUGIN = re.compile(r"plug-?in|phev|\bt8\b|twin engine|recharge|e-?hybrid|\bgte\b|e-?tron", re.I)
_MILD = re.compile(r"mild|mhev|\b48\s?v\b|\bb[3-6]\b", re.I)


def hybrid_level(spec, candidate):
    """'phev', 'mhev', 'hybrid' (level not stated) or None for a non-electrified modification."""
    if not spec["electrified"]:
        return None
    text = " ".join([candidate.get("modification") or ""]
                    + [str(r.get("display_value") or "") for r in candidate.get("attributes") or []])
    if _PLUGIN.search(text):
        return "phev"
    if _MILD.search(text):
        return "mhev"
    return "hybrid"


def parse(candidate):
    """Specs stated by the catalogue for one modification."""
    s = {"power_kw": set(), "engine_codes": set(), "fuel": None, "electrified": False, "drive": None,
         "displacement": None, "body": None, "axle_configuration": None, "cylinders": None}
    texts = []
    for row in candidate.get("attributes") or []:
        kind = nz.key(row.get("attribute_type"))
        raw = str(row.get("display_value") or "")
        if kind == "power":
            p = nz.power_kw(raw)
            if p:
                s["power_kw"].add(p)
        elif kind in ("capacitytechnical",) or (kind in ("capacity", "capacitycc") and s["displacement"] is None):
            cc = nz.displacement_cc(raw)
            unit_l = bool(re.search(r"\d\s*(l|л)\b", raw, re.I))
            if cc and (kind == "capacitytechnical" or s["displacement"] is None):
                s["displacement"] = (cc, nz.cc_precision(cc, raw if unit_l else None))
        elif kind == "enginecode":
            code = nz.engine_code(raw, designated=True)
            if code:
                s["engine_codes"].add(code)
        elif kind in ("enginetype", "fueltype"):
            texts.append(raw)
            f = nz.fuel(raw)
            if f and f != "electric" and not s["fuel"]:
                s["fuel"] = f
        elif kind == "drivetype":
            s["drive"] = nz.drive(raw)
        elif kind == "axleconfiguration":
            s["axle_configuration"] = nz.axle_configuration(raw)
        elif kind in ("platformtype", "bodytype"):
            s["body"] = platform(raw) or s["body"]
        elif kind == "numberofcylinders" and raw.strip().isdigit():
            s["cylinders"] = int(raw)
    # Power stated twice (kW and PS): collapse rounding duplicates.
    collapsed = []
    for p in sorted(s["power_kw"]):
        if not any(nz.power_compatible(p, q, 2.0) for q in collapsed):
            collapsed.append(p)
    s["power_kw"] = collapsed
    s["electrified"] = any(_ELECTRIC.search(t) for t in texts) or bool(_ELECTRIC.search(candidate.get("modification") or ""))
    if s["fuel"] is None and texts and all(nz.fuel(t) == "electric" for t in texts):
        s["fuel"] = "electric"
    s["period"] = policy.interval(candidate.get("construction_interval"))
    s["model_period"] = policy.interval(candidate.get("model_interval"))
    return s


def _axles(cfg):
    m = re.match(r"(\d+)x", cfg or "")
    return int(m[1]) // 2 if m else None


def compare(facts, candidate, spec=None):
    """{field: compatible|mismatch|unknown} for hard facts; soft facts only rank."""
    spec = spec or parse(candidate)
    out = {}

    def fact(name):
        f = facts.get(name)
        return (f.value, f.hard) if f and f.status != "conflict" else (None, False)

    v, hard = fact("vehicle_kind")
    if v:
        out["vehicle_kind"] = ("compatible" if v == candidate["kind"] else "mismatch", hard)
    v, hard = fact("year")
    if v:
        periods = [p for p in (spec["period"], spec["model_period"]) if any(p)]
        rel = [policy.year_relation(v, p) for p in periods]
        out["year"] = ("mismatch" if rel and "mismatch" in rel[:1] else "compatible" if "compatible" in rel else "unknown", hard)
    v, hard = fact("engine_code")
    if v and spec["engine_codes"]:
        rels = [nz.engine_relation(v, c) for c in spec["engine_codes"]]
        out["engine_code"] = ("compatible" if {"exact", "family"} & set(rels) else "mismatch", hard)
        if "exact" in rels:
            out["engine_code_exact"] = ("compatible", hard)
    v, hard = fact("fuel")
    if v and spec["fuel"]:
        out["fuel"] = ("compatible" if v == spec["fuel"] else "mismatch", hard)
    v, hard = fact("electrification")
    level = hybrid_level(spec, candidate)
    if v:
        hybrid_vin = v in ("mhev", "hev", "hev_or_mhev", "phev", "electrified")
        if hybrid_vin and not spec["electrified"]:
            out["electrification"] = ("mismatch", hard)
        elif v == "none" and spec["electrified"]:
            out["electrification"] = ("mismatch", hard)
        elif (v in ("mhev", "hev", "hev_or_mhev") and level == "phev") or (v == "phev" and level == "mhev"):
            out["electrification"] = ("mismatch", hard)          # a B5 mild hybrid is not a T8 plug-in
        elif hybrid_vin and spec["electrified"]:
            out["electrification"] = ("compatible", hard)
    f = facts.get("displacement_cc")
    if f and f.status != "conflict" and spec["displacement"]:
        cc, precision = spec["displacement"]
        stated = max((o.precision or nz.cc_precision(o.value)) for o in f.observations if o.value is not None
                     and ev.same("displacement_cc", o.value, f.value, o.precision))
        out["displacement_cc"] = ("compatible" if nz.displacement_compatible(f.value, cc, stated, precision) else "mismatch", f.hard)
    v, hard = fact("power_kw")
    if v and spec["power_kw"]:
        # A full/plug-in hybrid row may state system power while a decoder states the combustion
        # engine: not comparable. A mild hybrid's power is its engine power: compared as usual.
        vin_level = facts["electrification"].value if facts.get("electrification") else None
        not_comparable = level in ("phev", "hybrid") and vin_level not in ("none", "mhev")
        ok = any(nz.power_compatible(v, p) for p in spec["power_kw"])
        out["power_kw"] = ("compatible" if ok else ("unknown" if not_comparable else "mismatch"), hard)
    v, hard = fact("drive")
    if v and spec["drive"]:
        out["drive"] = ("compatible" if nz.drive_compatible(v, spec["drive"]) else "mismatch", hard)
    v, hard = fact("axle_configuration")
    if v and spec["axle_configuration"]:
        out["axle_configuration"] = ("compatible" if v == spec["axle_configuration"] else "mismatch", hard)
    v, hard = fact("axles")
    if v and spec["axle_configuration"]:
        out["axles"] = ("compatible" if v == _axles(spec["axle_configuration"]) else "mismatch", hard)
    v, hard = fact("body")
    if v == "tractor" and spec["body"]:
        out["body"] = ("compatible" if spec["body"] == "tractor" else "mismatch", hard)
    v, hard = fact("cylinders")
    if v and spec["cylinders"]:
        out["cylinders"] = ("compatible" if v == spec["cylinders"] else "mismatch", hard)
    return out


def supported_by(configuration, candidate, spec):
    """Does one ASTRA configuration describe this catalogue modification? (joint check)"""
    checks = []
    if configuration.get("vehicle_kind"):
        checks.append(configuration["vehicle_kind"] == candidate["kind"])
    if configuration.get("fuel") and spec["fuel"]:
        checks.append(configuration["fuel"] == spec["fuel"])
    cfg_electric = configuration.get("electrification") not in (None, "none")
    if configuration.get("electrification"):
        checks.append(cfg_electric == spec["electrified"])
    if configuration.get("displacement_cc") and spec["displacement"]:
        cc, precision = spec["displacement"]
        checks.append(bool(nz.displacement_compatible(configuration["displacement_cc"], cc, 1, precision)))
    if configuration.get("power_kw") and spec["power_kw"] and not (cfg_electric or spec["electrified"]):
        checks.append(any(nz.power_compatible(configuration["power_kw"], p) for p in spec["power_kw"]))
    if configuration.get("engine_codes") and spec["engine_codes"]:
        checks.append(any(nz.engine_relation(a, b) in ("exact", "family")
                          for a in configuration["engine_codes"] for b in spec["engine_codes"]))
    if configuration.get("drive") and spec["drive"]:
        checks.append(nz.drive_compatible(configuration["drive"], spec["drive"]))
    if configuration.get("axle_configuration") and spec["axle_configuration"]:
        checks.append(configuration["axle_configuration"] == spec["axle_configuration"])
    return bool(checks) and all(checks)


TECHNICAL = ("engine_code", "fuel", "displacement_cc", "power_kw", "drive", "axle_configuration", "electrification")


def resolve(facts, candidates, configurations=()):
    """Split candidates into primary / other / excluded with reasons (no truncation)."""
    primary, other, excluded = [], [], []
    for c in candidates:
        spec = parse(c)
        relations = compare(facts, c, spec)
        hard_mismatch = sorted(k for k, (r, hard) in relations.items() if r == "mismatch" and hard)
        item = {**{k: c[k] for k in ("kind", "manufacturer_id", "manufacturer", "model_id", "model",
                                     "source_modification_id", "modification", "construction_interval")},
                "model_interval": c.get("model_interval"),
                "relations": {k: r for k, (r, _) in relations.items()},
                "soft_mismatches": sorted(k for k, (r, hard) in relations.items() if r == "mismatch" and not hard),
                "spec": {"power_kw": spec["power_kw"], "engine_codes": sorted(spec["engine_codes"]),
                         "fuel": spec["fuel"], "electrified": spec["electrified"], "drive": spec["drive"],
                         "displacement_cc": spec["displacement"][0] if spec["displacement"] else None,
                         "axle_configuration": spec["axle_configuration"], "body": spec["body"]}}
        if hard_mismatch:
            excluded.append({**item, "excluded_by": hard_mismatch})
            continue
        if configurations:
            support = [cfg["approval"] for cfg in configurations if supported_by(cfg, c, spec)]
            item["pattern_support"] = support[:20]
            (primary if support else other).append(item)
        else:
            primary.append(item)

    def rank(item):
        r = item["relations"]
        return (-sum(v == "compatible" for k, v in r.items() if k in TECHNICAL + ("engine_code_exact",)),
                len(item["soft_mismatches"]), -len(item.get("pattern_support", [])), item["source_modification_id"])
    primary.sort(key=rank)
    other.sort(key=rank)
    return primary, other, excluded


def automatic(facts, primary, other, complete):
    """The single candidate may be pre-selected only on strong, consistent evidence."""
    if len(primary) != 1 or other or not complete:
        return False
    critical = ("manufacturer", "model_family", "engine_code", "fuel", "drive", "power_kw", "electrification")
    if any(facts.get(k) and facts[k].status == "conflict" for k in critical):
        return False
    r = primary[0]["relations"]
    strong = {k for k in TECHNICAL if r.get(k) == "compatible" and facts.get(k) and facts[k].hard}
    return len(strong) >= 2 and (r.get("engine_code_exact") == "compatible" or r.get("year") == "compatible"
                                 or bool(primary[0].get("pattern_support")))
