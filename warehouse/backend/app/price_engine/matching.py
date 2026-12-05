"""Which offers answer the request, and why every other relevant offer does not.

Functions, placement and engine labels come from the shared CarPot classifier; nothing is normalised a second way.
"""
import re
from collections import Counter, defaultdict
from statistics import median

from app.services import aleto_evidence as evidence
from app.services.canonical_rules import CATALOGUE_TYPES, PRD_TYPES, norm, surface
from app.services.data_engine import normalize_oem
from app.services.live_market_reference import condition_for
from app.services.plan_parts_catalogue import CURATED

TIERS = ("exact_oem", "name_model", "compatible_link")
REASONS = {
    "other_type": "той самий номер, але інша деталь",
    "type_not_confirmed": "тип деталі не підтверджено назвою",
    "ambiguous_function": "назва відповідає кільком типам деталей",
    "new_analogue": "новий аналог",
    "other_condition": "інший стан деталі",
    "unknown_condition": "стан деталі не вказано",
    "sold_for_parts": "продається на запчастини або неробоча",
    "incomplete": "неповна деталь",
    "kit": "комплект, ціна не за одну деталь",
    "other_place": "інше місце встановлення",
    "place_not_stated": "місце встановлення не вказано",
    "other_assembly": "інша комплектність (у зборі / гола)",
    "other_engine": "інший двигун",
    "other_powertrain": "інша силова установка",
    "other_fuel": "інше паливо",
    "other_drive": "інший привід",
    "other_years": "роки випуску не охоплюють рік авто",
    "other_model": "інша модель без підтвердженого зв'язку",
    "no_price": "немає надійної ціни у валюті запиту",
    "unreliable_price": "ціни у гривні та доларах суперечать одна одній",
    "too_old": "застаріле спостереження",
    "lower_priority": "достатньо точніших збігів",
    "other_number": "інший номер деталі, а точні збіги номера є",
}
KIT = re.compile(r"(?<!\w)(?:комплект\w*|набір|набор|пара|[2-9]\s*шт)(?!\w)", re.I)
FOR_PARTS = re.compile(r"(?<!\w)(?:на\s+з\s*/\s*ч|на\s+запчаст\w*|не\s*працю\w*|не\s*робоч\w*|неробоч\w*|не\s*рабоч\w*|під\s+відновлення|под\s+восстановление)", re.I)
INCOMPLETE = re.compile(
    r"(?<!\w)без\s+(?:(?:внутр|зовн|наруж)\w*\s+)?(?:гранат|шрус|мотор|корпус|каркас|блок|муфт|шків|шкив|скла|стекла|механізм|механизм)\w*", re.I)
BARE = re.compile(r"(?<!\w)гол(?:ий|а|е|і|ая|ое|ые|ый)(?!\w)", re.I)
GENERATION = re.compile(r"\s+(?:i{1,3}|iv|v|vi{0,3})$")


def type_of(source_id):
    """Canonical type of a source id, looked up exactly as the Data Engine does."""
    return PRD_TYPES.get(source_id) or CATALOGUE_TYPES.get(source_id)


KIT_TYPES = {type_of(sid) for sid, entry in CURATED.items() if entry["kind"] == "kit"}
KNOWN_TYPES = {t for t in (*PRD_TYPES.values(), *CATALOGUE_TYPES.values()) if t}


def oem_code(raw):
    return normalize_oem(raw)["code"] if raw else ""


def model_key(value):
    """"XC90 II (256)" and "XC90" name one model line; the generation is checked through years."""
    text = GENERATION.sub("", norm(re.sub(r"\([^)]*\)", " ", value or "")))
    return text.replace(" ", "")


def names_model(title, manufacturer, model):
    text, maker = norm(title), norm(manufacturer)
    wanted = GENERATION.sub("", norm(re.sub(r"\([^)]*\)", " ", model)))
    return bool(re.search(r"(?<!\w)" + re.escape(wanted) + r"(?!\w)", text) and (not maker or maker in text))


def title_year_range(labels):
    years = []
    for label in labels:
        pair = re.findall(r"\d{4}|\d{2}", label)
        years += [int(y) if len(y) == 4 else (1900 if int(y) > 60 else 2000) + int(y) for y in pair]
    return (min(years), max(years)) if years else None


def parse(offer, manufacturer, model):
    """Classifier output for one offer. Independent of the request, therefore cacheable."""
    base = dict(title=offer["title"], manufacturer=manufacturer, model=model, oem=offer["oem"], article=offer["article"])
    surfaced = surface(base)
    same = lambda t: type_of(evidence.OUTSIDE[t]["source_id"]) if evidence.OUTSIDE.get(t, {}).get("action") == "same_as" else t
    features = surfaced["features"]
    title = offer["title"]
    assembly = "bare" if BARE.search(title) else "complete" if "complete" in features.get("assembly", ()) else "unspecified"
    types, head = {same(t) for t in evidence.shared_types(offer, base)}, type_of(evidence.head_source_id(surfaced["phrase"]))
    if not types and not head and (market := evidence.market_type(offer, base)):
        types = {market}       # the universal market title classifier, only where the shared rules found nothing
    return dict(
        types=types, head=head,
        phrase=surfaced["phrase"], features=features, side="unknown" if surfaced["conflicts"] else surfaced["side"],
        position="unknown" if surfaced["conflicts"] else surfaced["position"], mount=set(surfaced["mount"]), assembly=assembly,
        years=title_year_range(features.get("title_year_labels", ())), code=oem_code(offer["oem"]),
        names_model=names_model(title, manufacturer, model))


def profile(request):
    """Engine, fuel and drive the request itself names."""
    f = surface(dict(title=" ".join((request.engine, request.modification)), manufacturer=request.manufacturer, model=request.model))["features"]
    fuels, drives = list(f.get("fuel_labels", ())), {("AWD" if d == "4WD" else d) for d in f.get("drive_labels", ())}
    return dict(engine_labels=list(f.get("engine_labels", ())), fuel=fuels[0] if len(fuels) == 1 else None,
                drive=drives.pop() if len(drives) == 1 else None)


def function(parsed, wanted, name_phrase, exact):
    """(basis, rejection). (None, None) = the offer is about another part and does not concern the request.

    The exact OEM number is the strongest evidence. A title the classifier cannot read (another language, a synonym,
    a word order it does not know) does not reject it; only a recognised type that contradicts the request does.
    """
    known = parsed["types"] | ({parsed["head"]} if parsed["head"] else set())
    if wanted in known:
        if parsed["head"] and parsed["head"] != wanted or len(parsed["types"]) > 1 and parsed["head"] != wanted:
            return ("oem", None) if exact and parsed["head"] in (wanted, None) else (None, "ambiguous_function")
        return "type", None
    if exact and (not known or wanted not in KNOWN_TYPES):
        return "oem", None
    if known:
        return None, "other_type" if exact else None
    words, own = parsed["phrase"].split(), name_phrase.split()
    if own and (words == own or len(own) > 1 and words[:len(own)] == own):
        return "name", None
    return None, "type_not_confirmed" if exact else None


def condition_problem(offer, wanted):
    label = offer["condition"]
    if "аналог" in norm(label) or "аналог" in norm(offer["title"]):
        return "new_analogue"
    actual = condition_for(label)
    if actual == "unknown":
        return "unknown_condition"
    if {"new": "new_original"}.get(actual, actual) != wanted:
        return "other_condition"
    return "sold_for_parts" if wanted == "used" and FOR_PARTS.search(offer["title"]) else None


def place_problem(parsed, place, exact, oem_places):
    stated = {"side": place.side, "position": place.position}
    for key, wanted in stated.items():
        if wanted != "unknown" and parsed[key] not in ("unknown", wanted):
            # One number seen on both sides is one interchangeable part.
            return None if exact and (place.side, place.position) in oem_places[parsed["code"]] else "other_place"
    opposite = {"upper": "lower", "lower": "upper", "inner": "outer", "outer": "inner"}
    if any(opposite[m] in parsed["mount"] and m not in parsed["mount"] for m in place.mount):
        return "other_place"
    if not exact and any(w != "unknown" and parsed[k] == "unknown" for k, w in stated.items()):
        return "place_not_stated"
    return None


def exchange_rates(offers):
    """Median UAH/USD ratio per observation day: a card far from it has a broken price."""
    ratios = defaultdict(list)
    for o in offers:
        if o["uah"] and o["usd"]:
            ratios[o["observed_at"][:10]].append(o["uah"] / o["usd"])
    return {day: median(v) for day, v in ratios.items() if len(v) >= 20}


def match(request, offers, parsed_by_article, rates, model_link, trace=None):
    """Returns (candidates with tier, rejection counter, offers that concern the request).

    model_link: articles the source itself lists in the catalogue of the requested model and generation.
    trace: an optional list that receives one decision per offer that concerns the request (for audits).
    """
    wanted = str(request.canonical_type_id)
    codes = {c for c in map(oem_code, request.oem) if c}
    own_profile = profile(request)
    name_phrase = surface(dict(title=request.name, manufacturer=request.manufacturer, model=request.model))["phrase"]
    oem_places = defaultdict(set)
    for p in parsed_by_article.values():
        if p["code"]:
            oem_places[p["code"]].add((p["side"], p["position"]))
    engines_of_code = defaultdict(set)
    for p in parsed_by_article.values():
        engines_of_code[p["code"]].update(p["features"].get("engine_labels", ()))
    accepted, rejected, found = [], Counter(), 0
    for offer in offers:
        p = parsed_by_article[offer["article"]]
        exact = p["code"] in codes
        basis, reason = function(p, wanted, name_phrase, exact)
        if not basis and not reason:
            continue
        found += 1
        flags = {"name": ["name_only"], "oem": ["oem_only"]}.get(basis, [])
        tier = "exact_oem" if exact else "name_model" if p["names_model"] else "compatible_link"
        reason = reason or condition_problem(offer, request.condition)
        if not reason and wanted not in KIT_TYPES and KIT.search(offer["title"]) and not KIT.search(request.name):
            reason = "kit"
        if not reason and INCOMPLETE.search(offer["title"]) and not INCOMPLETE.search(request.name):
            reason = "incomplete"
        reason = reason or place_problem(p, request.placement, exact, oem_places)
        if not reason and request.assembly and p["assembly"] not in (request.assembly, "unspecified"):
            reason = "other_assembly"
        if not reason and not request.assembly and p["assembly"] == "bare" and not BARE.search(request.name):
            # A bare unit is a different, cheaper product than the assembly a plain request asks for.
            reason = "other_assembly"
        if not reason and not exact:
            reason, weak = evidence.powertrain_problem(p["features"], own_profile)
            if weak:
                flags.append(weak)
            # A silent title inherits the engines that other offers of the same number name.
            named = engines_of_code[p["code"]] if p["code"] else set()
            if not reason and named and own_profile["engine_labels"] and not named & set(own_profile["engine_labels"]):
                reason = "other_engine"
            if not reason and tier == "compatible_link" and offer["article"] not in model_link:
                reason = "other_model"
            if not reason and tier == "name_model":
                if request.year and p["years"] and not p["years"][0] <= request.year <= p["years"][1]:
                    reason = "other_years"
                elif request.year and not p["years"] and offer["article"] not in model_link:
                    reason = "other_years"
                elif not request.year:
                    flags.append("year_not_given")
        amount = offer["uah"] if request.currency == "UAH" else offer["usd"]
        rate = rates.get(offer["observed_at"][:10])
        if not reason and not amount:
            reason = "no_price"
        if not reason and rate and offer["uah"] and offer["usd"] and abs(offer["uah"] / offer["usd"] / rate - 1) > 0.15:
            reason = "unreliable_price"
        if trace is not None:
            trace.append(dict(article=offer["article"], basis=basis, tier=tier, reason=reason, flags=list(flags), amount=amount))
        if reason:
            rejected[reason] += 1
        else:
            accepted.append(dict(offer=offer, parsed=p, tier=tier, flags=flags, amount=amount))
    if any(a["tier"] == "exact_oem" for a in accepted):
        # The exact number answers the request. Another number named by an offer is another variant of the part:
        # it may not fill the sample. Offers without a number keep their place.
        other = [a for a in accepted if a["tier"] != "exact_oem" and a["parsed"]["code"] and a["parsed"]["code"] not in codes]
        if other:
            accepted = [a for a in accepted if a not in other]
            rejected["other_number"] += len(other)
            if trace is not None:
                ids = {a["offer"]["article"] for a in other}
                for decision in trace:
                    if decision["article"] in ids and not decision["reason"]:
                        decision["reason"] = "other_number"
    return accepted, rejected, found
