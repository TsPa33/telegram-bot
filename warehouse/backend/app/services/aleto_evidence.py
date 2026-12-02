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

from app.services.canonical_rules import TYPES, classify, surface

VERSION = "carpot.aleto-evidence.v1"
ALIASES_FILE = Path(__file__).resolve().parents[1] / "data" / "aleto_head_aliases_v1.tsv"
# Flags that keep an OEM at "needs_review" unless better evidence for the same number exists.
WEAK_FLAGS = ("title_names_other_model", "engine_code_unproven")

EXTRA_ROW = re.compile(r"\b3\s*-?\s*(?:й|го)?\s*ряд", re.I)  # a second unit serving the third seat row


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


ALIASES = load_aliases()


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


def collect(offers, types_by_source_id, profile, *, manufacturer, model, rows=()):
    """offers: {article, title, oem, condition, paths: [(category, subcategory)]}.

    rows: primary catalogue rows, so an offer for another place than the type names is rejected with a reason.
    Returns (evidence rows for the Data Engine, decisions: one row per offer).
    """
    in_catalogue = set(types_by_source_id.values())
    evidence, decisions = [], []
    rows_of_type = defaultdict(list)
    for r in rows:
        rows_of_type[r["canonical_type_id"]].append(r)
    for offer in sorted(offers, key=lambda o: o["article"]):
        title, oem = offer["title"], (offer.get("oem") or "").strip()
        base = dict(title=title, manufacturer=manufacturer, model=model, oem=oem, article=offer["article"])
        shared = {r["type_id"] for c, s in offer["paths"] for r in [classify(dict(base, category=c, subcategory=s))]
                  if r.get("type_id")}
        parsed = surface(base)
        usable = shared & in_catalogue
        head = types_by_source_id.get(head_source_id(parsed["phrase"]))
        type_id, basis, reason, flags = None, None, None, []
        if len(usable) == 1 and (head is None or head in usable):
            type_id, basis = next(iter(usable)), "shared_rules_exact_type"
        elif usable:
            reason = "ambiguous_function"
        elif head:
            type_id, basis = head, "reviewed_title_beginning"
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
            years = re.search(r"\b(\d\d)\s*[-–]\s*(\d\d)\b", title)
            evidence.append(dict(
                type_id=type_id, oem=oem, article=offer["article"], basis=basis, flags=flags,
                placement=place,
                years=[years.group(0).replace(" ", "")] if years else []))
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
