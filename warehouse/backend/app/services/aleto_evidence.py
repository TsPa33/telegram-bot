"""Aleto offers -> OEM and placement evidence for existing catalogue types (Data Engine layer 2).

Pure: no database, network or prices. An offer names one physical used or original part. It can add an OEM
number and an observed installation place to a type the catalogue already has; it never creates a type and
never proves fitment to a modification, only presence on the model generation its source page describes.

Function: the shared classifier first, then a reviewed table of title beginnings (aleto_head_aliases_v1.tsv).
Every offer that is not used gets one explicit reason, so the result can be audited offer by offer.
"""
import json
import re
from collections import defaultdict
from pathlib import Path

from app.services import market_classifier
from app.services.canonical_rules import CATALOGUE_TYPES, PRD_TYPES, TYPES, classify, surface

VERSION = "carpot.aleto-evidence.v2"
ALIASES_FILE = Path(__file__).resolve().parents[1] / "data" / "aleto_head_aliases_v1.tsv"
OUTSIDE_FILE = ALIASES_FILE.with_name("aleto_outside_types_v1.tsv")
MIN_OFFERS = 2  # independent offers that prove one function on the vehicle generation
# Flags that keep an OEM at "needs_review" unless better evidence for the same number exists.
WEAK_FLAGS = ("title_names_other_model", "engine_code_unproven")

ENGINE_CATEGORIES = {"Двигун та його системи", "Силовий агрегат"}  # functions that depend on the engine: the title must name it
EXTRA_ROW = re.compile(r"\b3\s*-?\s*(?:й|го)?\s*ряд", re.I)  # a second unit serving the third seat row
GENERATION = re.compile(r"\s+(?:i{1,3}|iv|v|vi{0,3})$")


def model_line(model):
    """The model as titles write it: 'XC60 II (246)' -> 'xc60', 'A6 (C7)' -> 'a6'. Years tell generations apart."""
    value = " ".join(re.sub(r"\([^)]*\)", " ", (model or "").casefold()).split())
    return GENERATION.sub("", value)


def load_aliases(path=ALIASES_FILE):
    out = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        sid, aliases, stop = line.split("|")
        for alias in aliases.split(";"):
            key = tuple(alias.split())
            if not key or key in out:
                raise ValueError("empty or repeated Aleto alias: " + alias)
            out[key] = (int(sid), frozenset(w for w in stop.split(";") if w))
    return out


def load_outside(path=OUTSIDE_FILE):
    out = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            tid, action, sid, section, subcategory, engine, name, note = line.split("|")
            if tid in out or tid not in TYPES or TYPES[tid]["name"] != name or action not in ("add", "same_as", "hold"):
                raise ValueError("invalid outside type: " + line)
            out[tid] = dict(action=action, source_id=int(sid) if sid else None, section=section, subcategory=subcategory,
                            needs_engine=engine == "engine", note=note)
    return out


ALIASES = load_aliases()
OUTSIDE = load_outside()


def _type_sections():
    """Canonical type -> (CarPot section, subcategory) of its lowest curated Plan.parts id, the place a market
    candidate takes in the dismantling catalogue. A type no curated id names gets no place and is not added."""
    from app.services.plan_parts_catalogue import CURATED

    out = {}
    for sid in sorted(CURATED):
        tid = PRD_TYPES.get(sid) or CATALOGUE_TYPES.get(sid)
        if tid and tid not in out and CURATED[sid]["kind"] == "part":
            out[tid] = (CURATED[sid]["section"], CURATED[sid]["subcategory"])
    return out


TYPE_SECTIONS = _type_sections()


def head_source_id(phrase):
    """Longest reviewed beginning of the normalised title; a stop word anywhere after it cancels the match."""
    tokens = tuple(phrase.split())
    for size in range(min(len(tokens), max(map(len, ALIASES))), 0, -1):
        found = ALIASES.get(tokens[:size])
        if found:
            return None if found[1] & set(tokens[size:]) else found[0]
    return None


def powertrain_problem(features, profile):
    """(rejection, weak flag) from labels the title states. Without a label nothing is assumed."""
    known = set(profile.get("engine_labels") or ())
    engines = set(features.get("engine_labels") or ())
    if known and engines and not known & engines:
        return "other_engine", None
    if features.get("powertrain_labels") and not (known & engines):
        return "other_powertrain", None
    if profile.get("fuel") and features.get("fuel_labels") and profile["fuel"] not in features["fuel_labels"]:
        return "other_fuel", None
    drive = {"4WD": "AWD"}
    if profile.get("drive") and features.get("drive_labels") and profile["drive"].upper() not in {
            drive.get(d, d) for d in features["drive_labels"]}:
        return "other_drive", None
    return None, "engine_code_unproven" if features.get("engine_codes") and not engines else None


def rows_for_place(rows, place):
    """Catalogue rows of one type an offer may support. A row whose name states a place never takes an offer that
    states another one; with several named rows ("front"/"rear") the offer must state its place itself."""
    place = place or dict(position="unknown", side="unknown")
    silent = ("unknown",) if len(rows) == 1 else ()
    return [r for r in rows if r["placement_status"] != "stated_in_name" or all(
        r[k] == "unknown" or place[k] in (r[k], *silent) for k in ("position", "side"))]


def contradicts_construction(rows, place):
    """The Master scheme of this type is complete and has no such axle ("rear wing" is a quarter panel, not a wing)."""
    return place["position"] != "unknown" and all(
        r.get("quantity") is not None and r["positions"] and all(p["position"] not in ("unknown", place["position"]) for p in r["positions"])
        for r in rows)


def title_years(title):
    found = re.search(r"\b(\d\d)\s*[-–]\s*(\d\d)\b", title)
    return (int(found[1]), int(found[2])) if found else None


def shared_types(offer, base):
    return {r["type_id"] for c, s in offer["paths"] for r in [classify(dict(base, category=c, subcategory=s))] if r.get("type_id")}


def market_type(offer, base):
    """Type from the universal market title classifier (functional prefix or reviewed alias), checked in every
    listing section of the offer: one answer or none. Used only where the shared rules found nothing."""
    found = set()
    for c, s in offer["paths"] or [("", "")]:
        r = market_classifier.classify_offer(base["title"], manufacturer=base.get("manufacturer", ""), model=base.get("model", ""),
                                             category=c, subcategory=s, oem=base.get("oem", ""))
        if r["basis"] in ("functional_prefix", "reviewed_market_alias"):
            found.add(r["type_id"])
        else:
            return None
    return found.pop() if len(found) == 1 else None


def offer_types(offer, base):
    """(types, basis): the shared rules first, the market title classifier when they find nothing."""
    shared = shared_types(offer, base)
    if shared:
        return shared, "shared_rules"
    found = market_type(offer, base)
    return ({found}, "market_title") if found else (set(), None)


def select_additions(offers, types_by_source_id, profile, *, manufacturer, model, include_candidates=False):
    """Existing Master types outside the catalogue that independent offers prove for this vehicle's generation.

    An offer counts when its title names the model, its years cover the vehicle year, nothing contradicts the
    powertrain, the part is original with an OEM and, for engine-dependent functions, the engine is named.
    Returns (catalogue additions, one report row per outside type).
    """
    model = model_line(model)
    known = set(types_by_source_id.values())
    year = (profile.get("year") or 0) % 100
    counted, seen, market_types = defaultdict(set), defaultdict(int), set()
    for offer in offers:
        oem = (offer.get("oem") or "").strip()
        base = dict(title=offer["title"], manufacturer=manufacturer, model=model, oem=oem, article=offer["article"])
        (shared, how), parsed = offer_types(offer, base), surface(base)
        if shared & known or types_by_source_id.get(head_source_id(parsed["phrase"])):
            continue  # the catalogue already has this function
        if how == "market_title":
            market_types |= shared
        for tid in shared:
            seen[tid] += 1
            f, years = parsed["features"], title_years(offer["title"])
            needs_engine = OUTSIDE[tid]["needs_engine"] if tid in OUTSIDE else TYPES[tid]["category"] in ENGINE_CATEGORIES
            if ((tid in OUTSIDE or how == "market_title") and oem and year and years and years[0] <= year <= years[1]
                    and "аналог" not in (offer.get("condition") or "").casefold()
                    and model.casefold() in f["title_models"] and powertrain_problem(f, profile) == (None, None)
                    and (f.get("engine_labels") or not needs_engine)):
                counted[tid].add(offer["article"])
    additions, report = [], []
    for tid in sorted(seen, key=lambda t: (TYPES[t]["name"], t)):
        rule = OUTSIDE.get(tid) or dict(action="hold", source_id=None, section="", subcategory="", note="not reviewed")
        if tid not in OUTSIDE and tid in market_types and tid in TYPE_SECTIONS:
            # Recognised only from market titles: a candidate for the dismantling catalogue, never a confirmed position.
            rule = dict(action="candidate", source_id=None, section=TYPE_SECTIONS[tid][0], subcategory=TYPE_SECTIONS[tid][1],
                        note="market title classifier")
        decision = rule["action"]
        if decision in ("add", "candidate") and len(counted[tid]) < MIN_OFFERS:
            decision = "insufficient_evidence"
        if decision in ("add", "candidate") and (include_candidates or decision == "add"):
            additions.append(dict(canonical_type_id=tid, source_id=rule["source_id"], name_uk=TYPES[tid]["name"],
                                  section=rule["section"], subcategory=rule["subcategory"],
                                  evidence="reviewed_outside_type" if decision == "add" else "market_candidate"))
        report.append(dict(canonical_type_id=tid, name_uk=TYPES[tid]["name"], offers=seen[tid], proving_offers=len(counted[tid]),
                           decision=decision, source_id=rule["source_id"], note=rule["note"]))
    return additions, report


def collect(offers, types_by_source_id, profile, *, manufacturer, model, rows=()):
    """offers: {article, title, oem, condition, paths: [(category, subcategory)]}.

    rows: primary catalogue rows, so an offer for another place than the type names is rejected with a reason.
    Returns (evidence rows for the Data Engine, decisions: one row per offer).
    """
    model = model_line(model)
    in_catalogue = {*types_by_source_id.values(), *(r["canonical_type_id"] for r in rows)}
    evidence, decisions = [], []
    rows_of_type = defaultdict(list)
    for r in rows:
        rows_of_type[r["canonical_type_id"]].append(r)
    for offer in sorted(offers, key=lambda o: o["article"]):
        title, oem = offer["title"], (offer.get("oem") or "").strip()
        base = dict(title=title, manufacturer=manufacturer, model=model, oem=oem, article=offer["article"])
        shared, found_by = offer_types(offer, base)
        parsed = surface(base)
        usable = shared & in_catalogue
        head = types_by_source_id.get(head_source_id(parsed["phrase"]))
        type_id, basis, reason, flags = None, None, None, []
        if len(usable) == 1 and (head is None or head in usable):
            type_id, basis = next(iter(usable)), "shared_rules_exact_type" if found_by == "shared_rules" else "market_title_classifier"
        elif usable:
            reason = "ambiguous_function"
        elif head:
            type_id, basis = head, "reviewed_title_beginning"
        else:
            same = {types_by_source_id.get(OUTSIDE[t]["source_id"]) for t in shared if t in OUTSIDE and OUTSIDE[t]["action"] == "same_as"}
            if len(same) == len(shared) == 1 and None not in same:
                type_id, basis = next(iter(same)), "reviewed_same_function"
            else:
                reason = "function_outside_catalogue" if shared else "function_not_recognised"
        # Contradictory words ("left/right") leave the place unknown instead of picking one.
        place = dict(position="unknown", side="unknown", mount=[]) if parsed["conflicts"] else dict(
            position=parsed["position"], side=parsed["side"], mount=parsed["mount"])
        place["extra_row"] = bool(EXTRA_ROW.search(title))
        if type_id:
            reason, weak = powertrain_problem(parsed["features"], profile)
            if "аналог" in (offer.get("condition") or "").casefold():
                reason = "aftermarket_analogue"
            elif not oem and not reason:
                reason = "no_oem"
            elif not reason and rows_of_type[type_id] and (len(rows_for_place(rows_of_type[type_id], place)) != 1
                                                           or contradicts_construction(rows_of_type[type_id], place)):
                reason = "other_place_than_type"
            if weak:
                flags.append(weak)
            if model.casefold() not in parsed["features"]["title_models"]:
                flags.append("title_names_other_model")
        decisions.append(dict(article=offer["article"], title=title, oem=oem, type_id=type_id, basis=basis,
                              outcome="used" if type_id and not reason else reason, flags=flags,
                              outside_type=TYPES[min(shared)]["name"] if reason == "function_outside_catalogue" else ""))
        if type_id and not reason:
            years = title_years(title)
            evidence.append(dict(
                type_id=type_id, oem=oem, article=offer["article"], basis=basis, flags=flags,
                placement=place,
                years=["%02d-%02d" % years] if years else []))
    return evidence, decisions


def package_offers(package, model):
    """Offers of one model from the validated package (aleto_import.load_package)."""
    paths = defaultdict(list)
    for p in package["paths"]:
        if p["model"] == model:
            paths[p["article"]].append((p["category"], p["subcategory"]))
    return [dict(article=o["article"], title=o["title"], oem=o["oem"], condition=o["condition"], paths=sorted(set(paths[o["article"]])))
            for o in package["offers"] if o["article"] in paths]


def write_decisions(path, decisions):
    Path(path).write_text(json.dumps(decisions, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
