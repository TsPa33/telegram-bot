"""CarPot Data Engine: independent source adapters -> one Master Catalogue contract.

Layer 1 sources (Oracle, Plan.parts, Aleto) are read by independent adapters that only normalise
their own shape. Layer 3 (this module) merges them into one constructive entity per part function.
Nothing here touches the database, the network or prices. Warehouse consumes the result
(`build_catalogue` -> contract v1) and never re-normalises source names.

Identity: Plan.parts `pt_id` and Oracle PRD share one id space (verified on the control vehicle),
so one source id is one source type. The canonical type id is resolved, in order, from the Master
seed (PRD -> type), the shared canonical classifier, an existing type of the same name, and only
then proposed as a new deterministic type. No second identity space is created.
"""
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

from app.services import aleto_evidence, catalogue_positions
from app.services.canonical_applicability import POLICIES
from app.services.canonical_rules import CATALOGUE_TYPES, PRD_TYPES, TYPES, classify, norm, surface, type_record
from app.services.catalogue_carpot_sections import SECTIONS
from app.services.plan_parts_catalogue import CURATED, SUBS

VERSION = "carpot.data-engine.v1.1"
CONTRACT = "carpot.catalogue.contract.v1"
DATA = Path(__file__).resolve().parents[1] / "data"
EXCLUDED_KINDS = {
    "consumable": ("consumable_or_fluid", "Мастила, технічні рідини та витратні матеріали"),
    "tool": ("workshop_tool", "Інструмент"),
    "accessory": ("irrelevant_accessory", "Нерелевантний аксесуар або тюнінг"),
    "service": ("service", "Послуга"),
}
ORACLE_KIND = {"part": "part", "kit": "kit", "consumable": "consumable", "equipment": "tool",
               "tool": "tool", "service": "service", "accessory": "accessory"}
SOURCE_LABEL = {("oracle", "plan.parts"): "Підтверджено Oracle і Plan.parts",
                ("oracle",): "Підтверджено Oracle",
                ("plan.parts",): "Лише Plan.parts, потребує підтвердження"}
# Plan.parts answers `categories?ktype=`, so a type in that answer is linked to the modification itself. What stays
# open is the equipment of one VIN, and that is a separate question for every type, whatever its source.
KTYPE_LABEL = "Прив’язано до K-Type у Plan.parts"
MARKET_LABEL = "Лише ринок цього покоління, потребує підтвердження"
CANDIDATE_LABEL = "Кандидат із ринкових оголошень: позиція для плану розбору, сумісність з модифікацією не підтверджена"
KTYPE_MARKET_LABEL = "Прив’язано до K-Type у Plan.parts, деталь цього покоління є на ринку"

# A vehicle attribute that a source type clearly presupposes. Unknown vehicle attribute -> unconfirmed,
# contradicting attribute -> incompatible. Never used to confirm fitment.
REQUIRES = (
    ("fuel", "diesel", re.compile(r"glow plug|glow time|relay, glow|common rail|injection pump|diesel|soot|particulate|"
                                  r"injection nozzle|injector nozzle|nozzle and holder|nozzle holder", re.I)),
    ("drive", "awd", re.compile(r"transfer case|multi-plate clutch|all-wheel", re.I)),
    ("transmission", "manual", re.compile(r"manual transmission", re.I)),
    ("mixture", "carburettor", re.compile(r"carburett?or", re.I)),
    ("brakes", "drum", re.compile(r"^brake shoe set$", re.I)),
    ("steering", "hydraulic", re.compile(r"^hydraulic pump, steering|servo pump", re.I)),
)
# Same words in another system (air conditioning, parking heater) do not presuppose the attribute.
REQUIRES_EXCEPT = re.compile(r"expansion valve|parking heater|auxiliary heater|preheat", re.I)


# ---------------------------------------------------------------- OEM normalisation

_QTY = re.compile(r"\(\s*(\d+)\s*[xXхХ]\s*\)")
_TAG = re.compile(r"\(\s*([A-Za-z0-9]{1,3})\s*\)\s*$")
_SUFFIX = re.compile(r"^(.*\d)\s+([A-Za-z]{1,3}\d?)$")
_HYPHEN_DIGIT = re.compile(r"^(\d+)-(\d)$")


def normalize_oem(raw):
    """One source OEM string -> canonical code + what was stripped. The original string is always kept.

    Spaces and dots are separators; a quantity mark "(16X)" is a pack size, not part of the code; a trailing
    letter suffix ("S1", "SK", "(C)") or "-0" on an 8-digit number is a revision/variant marker; "-d" after a
    short base (<= 7 digits) is the last digit of the number; leading zero padding is dropped. Nothing is guessed:
    anything that does not fit stays as written with a flag.
    """
    original = "" if raw is None else str(raw)
    text = original.strip()
    out = dict(raw=original, code="", qty=None, suffix="", flags=[])
    if not text:
        out["flags"].append("empty")
        return out
    found = _QTY.search(text)
    if found:
        out["qty"] = int(found.group(1))
        text = _QTY.sub("", text).strip()
    tag = _TAG.search(text)
    if tag:
        out["suffix"] = tag.group(1).upper()
        text = _TAG.sub("", text).strip()
    suffix = _SUFFIX.match(text)
    if suffix:
        text, out["suffix"] = suffix.group(1), suffix.group(2).upper()
    body = re.sub(r"[\s.]+", "", text)
    joined = _HYPHEN_DIGIT.match(body)
    if joined:
        base, digit = joined.groups()
        if len(base) >= 8:
            body, out["suffix"] = base, out["suffix"] or "-" + digit
        else:
            body = base + digit
    if body.isdigit():
        stripped = body.lstrip("0")
        if stripped != body and len(stripped) >= 6:
            out["flags"].append("zero_padding_removed")
            body = stripped
        if len(body) < 6:
            out["flags"].append("short_code")
    else:
        body = body.replace("-", "").upper() if re.fullmatch(r"[A-Za-z0-9-]+", body) else body.upper()
        out["flags"].append("non_numeric")
    if not body:
        out["flags"].append("empty")
    out["code"] = body
    if out["qty"]:
        out["flags"].append("quantity_mark_removed")
    if out["suffix"]:
        out["flags"].append("suffix_separated")
    return out


def collect_oem(raw_codes, source, level, source_id):
    """Normalised, de-duplicated OEM entries of one source type; every original spelling is retained."""
    entries = {}
    for raw in raw_codes:
        n = normalize_oem(raw)
        if not n["code"] or "empty" in n["flags"]:
            continue
        e = entries.setdefault(n["code"], dict(code=n["code"], raw=[], qty=[], suffixes=[], source=source, level=level,
                                               source_ids=[source_id] if source_id else [], flags=[]))
        for key, value in (("raw", n["raw"]), ("qty", n["qty"]), ("suffixes", n["suffix"])):
            if value and value not in e[key]:
                e[key].append(value)
        for f in n["flags"]:
            if f not in e["flags"]:
                e["flags"].append(f)
    for e in entries.values():
        e["raw"].sort(), e["qty"].sort(), e["suffixes"].sort()
    return [entries[c] for c in sorted(entries)]


def merge_oem(target, extra):
    """Add entries (same shape) into target without losing originals; same code from several sources -> one entry."""
    index = {e["code"]: e for e in target}
    for e in extra:
        cur = index.get(e["code"])
        if cur is None:
            target.append(deepcopy(e))
            index[e["code"]] = target[-1]
            continue
        for key in ("raw", "qty", "suffixes", "source_ids", "flags", "articles"):
            for v in e.get(key, []):
                cur.setdefault(key, [])
                if v not in cur[key]:
                    cur[key].append(v)
        if e["source"] not in cur.get("also_from", []) and e["source"] != cur["source"]:
            cur.setdefault("also_from", []).append(e["source"])
    target.sort(key=lambda e: e["code"])
    return target


def annotate_oem(rows):
    """Status per OEM entry. An OEM is proven for a type only by its own source link; the same code on a
    different function (type) is a conflict and is never copied across. `fitment` says what the link covers:
    an Oracle article is linked to the modification, a market offer only shows the part on the generation and
    stays a candidate however many offers repeat it."""
    owners = defaultdict(set)
    for r in rows:
        for e in r["oem"]:
            owners[e["code"]].add(r["canonical_type_id"])
    for r in rows:
        codes = [e["code"] for e in r["oem"]]
        for e in r["oem"]:
            e["fitment"] = "modification" if "oracle" in (e["source"], *e.get("also_from", [])) else "generation"
            others = sorted(owners[e["code"]] - {r["canonical_type_id"]})
            variants = [c for c in codes if c != e["code"] and len(c) == len(e["code"]) + 1 and c.startswith(e["code"])]
            if others:
                e["status"], e["conflicts_with_types"] = "cross_type_conflict", others
            elif {"non_numeric", "short_code", *aleto_evidence.WEAK_FLAGS} & set(e["flags"]):
                e["status"] = "needs_review"
            else:
                e["status"] = "source_linked" if e["fitment"] == "modification" else "generation_candidate"
            if variants:
                e["possible_variant_codes"] = variants
            e["scope"] = "placement" if r["placement_status"] == "stated_in_name" else "type_only"
    return rows


# ---------------------------------------------------------------- adapters (layer 2)

def plan_parts_adapter(results):
    """Plan.parts aftermarket categories -> source types. article_count is never a quantity."""
    out = []
    for row in results or []:
        pt = row.get("pt_id")
        if type(pt) is not int or pt <= 0 or not str(row.get("name", "")).strip():
            continue
        out.append(dict(source="plan.parts", id=pt, name_en=row["name"].strip(), article_count=row.get("article_count")))
    return out


def oracle_adapter(rows):
    """Oracle/Master catalogue rows (product_id, name_uk, category_path, kind, oem) -> source types."""
    out = []
    for row in rows or []:
        prd = row.get("prd", row.get("product_id"))
        if type(prd) is not int or prd <= 0:
            continue
        path = row.get("category_path") or []
        out.append(dict(source="oracle", id=prd, name_en=row.get("name_source") or "", name_uk=row.get("name_uk") or "",
                        section=path[0] if len(path) > 0 else "", subcategory=path[1] if len(path) > 1 else "",
                        source_category=" / ".join(path), kind=ORACLE_KIND.get(row.get("kind") or "part", "part"),
                        oem=[c for c in row.get("oem", []) if isinstance(c, str) and c.strip()]))
    return out


def oracle_navigation_adapter():
    """Packaged reviewed Oracle names for the control vehicle (no OEM): offline fallback."""
    nav = json.loads((DATA / "xc90_107555_navigation.json").read_text(encoding="utf-8"))
    return oracle_adapter([dict(prd=int(k), name_source=v[0], name_uk=v[1], category_path=[v[2], v[3]], kind="part")
                           for k, v in nav.items()])


def aleto_adapter(rows):
    """Aleto adds evidence only: rows {type_id, oem, article, ...} already resolved by aleto_evidence.collect."""
    return [dict(source="aleto", type_id=r["type_id"], oem=r["oem"], article=r.get("article"), brand=r.get("brand"),
                 basis=r.get("basis") or "shared_rules_exact_type", flags=list(r.get("flags") or ()),
                 placement=r.get("placement"), years=list(r.get("years") or ()))
            for r in rows or [] if r.get("type_id") and r.get("oem")]


def aleto_oem(items, source_id):
    """OEM entries of one type from its offers. A weak flag survives only if every offer of that number has it."""
    by_code = defaultdict(list)
    for item in items:
        for e in collect_oem([item["oem"]], "aleto", item["basis"], source_id):
            by_code[e["code"]].append((item, e))
    out = []
    for code in sorted(by_code):
        target = []
        for item, e in by_code[code]:
            if item.get("article"):
                e["articles"] = [item["article"]]
            merge_oem(target, [e])
        entry = target[0]
        entry["flags"] += sorted(set.intersection(*(set(i["flags"]) for i, _ in by_code[code])))
        entry["offers"] = len(by_code[code])
        years = sorted({y for i, _ in by_code[code] for y in i["years"]})
        if years:
            entry["title_years"] = years
        out.append(entry)
    return out


def applicability(row, profile, market):
    """Two separate answers: is the type linked to the modification, and what is known about one VIN's equipment."""
    ktype = (profile or {}).get("ktype")
    names = {"oracle": "oracle_modification", "plan.parts": "plan_parts_ktype" if ktype else "plan_parts_type"}
    evidence = [names[s] for s in row["sources"] if s in names]
    if market:
        evidence.append("market_generation")
    if row["attribute_conflicts"]:
        modification = "needs_vehicle_attribute"
    elif "oracle" in row["sources"]:
        modification = "confirmed" if len(row["sources"]) > 1 else "confirmed_single_source"
    elif not ktype or "plan.parts" not in row["sources"]:
        modification = "unknown"
    else:
        modification = "linked_with_market_evidence" if market else "linked_single_source"
    policy = POLICIES.get(row["canonical_type_id"])
    reasons = sorted({*("vehicle_attribute:" + a for a in row["attribute_conflicts"]),
                      *("equipment:" + c for c in row["condition_unproven"]),
                      # The reviewed construction reference leaves the suspension option to the individual vehicle.
                      *("equipment:suspension_type" for m in row["position_missing"] if m.endswith((":coil_spring", ":air_suspension", ":shock"))),
                      *("required:" + f for f in (policy or {}).get("required_fields", []))})
    open_facts = [m for m in row["position_missing"] if m.startswith(("axle:", "applicability:")) and ":count:" not in m]
    assessed = bool(reasons or ((policy or row["master_condition"]) and not open_facts))
    return dict(modification=dict(status=modification, ktype=ktype, evidence=evidence),
                vin_configuration=dict(status="not_verified", depends_on_equipment=bool(reasons) if assessed else None, reasons=reasons),
                blocks_receiving=False)


# ---------------------------------------------------------------- identity (layer 3)

def merge_sources(plan_parts, oracle):
    merged = {}
    for item in [*oracle, *plan_parts]:
        entry = merged.setdefault(item["id"], dict(id=item["id"], sources=[], plan_parts=None, oracle=None))
        entry["sources"].append(item["source"])
        entry["plan_parts" if item["source"] == "plan.parts" else "oracle"] = item
    for entry in merged.values():
        entry["sources"] = sorted(set(entry["sources"]))
    return merged


def resolve_type(sid, name_uk, section, subcategory):
    """Existing canonical function first; a new deterministic type only when none matches."""
    if sid in PRD_TYPES:
        return PRD_TYPES[sid], "master_seed"
    if sid in CATALOGUE_TYPES:
        return CATALOGUE_TYPES[sid], "catalogue_vocabulary"
    result = classify(dict(title=name_uk, category=section, subcategory=subcategory, manufacturer="", model=""))
    # An assembly ("у зборі"/"голий") is a different entity than the plain component: never reuse its type.
    if (result.get("type_id") and result.get("quality") in ("verified_rule", "verified_owner")
            and not result.get("features", {}).get("assembly")):
        return result["type_id"], "canonical_rules"
    same = [tid for tid, t in TYPES.items() if norm(t["name"]) == norm(name_uk)]
    if len(same) == 1:
        return same[0], "existing_type_by_name"
    record = type_record(name_uk, section, subcategory, {"source": VERSION, "evidence": "Plan.parts/Oracle source type"})
    return record["id"], "new_type"


def _requirement_conflicts(name_en, profile):
    for attr, needed, pattern in REQUIRES:
        if pattern.search(name_en or "") and not REQUIRES_EXCEPT.search(name_en or ""):
            known = (profile or {}).get(attr)
            if known is None:
                yield attr, "unknown"
            elif known != needed:
                yield attr, "conflict"


# "Mirror of the rear view" and "reverse gear" name a function, not the rear axle.
NOT_A_PLACE = re.compile(r"\bзаднього\s+(?:виду|ходу)\b", re.I)


def triage(entry, profile=None):
    """One merged source type -> included / excluded / unresolved row with reasons."""
    sid = entry["id"]
    oracle, plan = entry["oracle"], entry["plan_parts"]
    curated = CURATED.get(sid, {})
    name_en = (plan or {}).get("name_en") or (oracle or {}).get("name_en") or curated.get("en", "")
    name_uk = curated.get("uk") or (oracle or {}).get("name_uk") or ""
    # Oracle's own group names (e.g. "Тормозная система") are source data, not CarPot categories: keep them as
    # `source_category` and take the CarPot section/subcategory from the reviewed catalogue.
    section, subcategory = (oracle or {}).get("section", ""), (oracle or {}).get("subcategory", "")
    if section not in SECTIONS or subcategory not in SUBS[SECTIONS.index(section)]:
        section, subcategory = curated.get("section", ""), curated.get("subcategory", "")
    # An excluded class from either source wins (Oracle has no 'accessory' class; the reviewed catalogue does).
    kinds = [curated.get("kind"), (oracle or {}).get("kind")]
    kind = next((k for k in kinds if k in EXCLUDED_KINDS), None) or next((k for k in kinds if k), "part")
    base = dict(source_id=sid, sources=entry["sources"], name_en=name_en, name_uk=name_uk, section=section,
                subcategory=subcategory, kind=kind or "part",
                source_category=(oracle or {}).get("source_category", ""),
                source_oem_raw=list((oracle or {}).get("oem", [])))
    if kind in EXCLUDED_KINDS:
        code, text = EXCLUDED_KINDS[kind]
        return "excluded", dict(base, reason=code, reason_uk=text)
    if not name_uk:
        return "unresolved", dict(base, reason="needs_translation", reason_uk="Немає затвердженої української назви")
    if section not in SECTIONS or not subcategory:
        return "unresolved", dict(base, reason="needs_category", reason_uk="Не визначено категорію або підкатегорію")
    conflicts = list(_requirement_conflicts(name_en, profile))
    if any(state == "conflict" for _, state in conflicts):
        return "excluded", dict(base, reason="incompatible_with_vehicle", reason_uk="Не відповідає характеристикам автомобіля",
                                conflicts=[a for a, s in conflicts if s == "conflict"])
    type_id, how = resolve_type(sid, name_uk, section, subcategory)
    facts = surface(dict(title=NOT_A_PLACE.sub(" ", name_uk)))
    oem = collect_oem((oracle or {}).get("oem", []), "oracle", "source_catalogue", sid)
    status = SOURCE_LABEL[tuple(entry["sources"])]
    if conflicts:
        status = "Потребує перевірки характеристик авто: " + ", ".join(a for a, _ in conflicts)
    return "included", dict(base, canonical_type_id=type_id, identity=how,
                            side=facts["side"], position=facts["position"], mount=facts["mount"],
                            placement_status="stated_in_name" if facts["side"] != "unknown" or facts["position"] != "unknown" else "not_specified",
                            applicability=status, unverified=bool(conflicts) or entry["sources"] == ["plan.parts"],
                            attribute_conflicts=sorted({a for a, _ in conflicts}),
                            oem=oem, oem_raw_count=len((oracle or {}).get("oem", [])))


def market_row(item):
    """An existing Master type proven only by market offers. Nothing links it to the modification, so it stays unverified.

    A market candidate (recognised by the universal title classifier, not by the reviewed list) carries
    market_status="candidate", so layer 4 can keep it apart from confirmed positions."""
    extra = dict(market_status="candidate") if item.get("evidence") == "market_candidate" else {}
    return extra | dict(source_id=item["source_id"], sources=["aleto"], name_en="", name_uk=item["name_uk"], section=item["section"],
                subcategory=item["subcategory"], kind="part", source_category="", source_oem_raw=[],
                canonical_type_id=item["canonical_type_id"], identity="market_addition", side="unknown", position="unknown", mount=[],
                placement_status="not_specified", applicability=CANDIDATE_LABEL if extra else MARKET_LABEL, unverified=True, attribute_conflicts=[], oem=[], oem_raw_count=0)


def build_catalogue(plan_parts_rows, oracle_rows, aleto_rows=(), profile=None, additions=()):
    plan = plan_parts_adapter(plan_parts_rows)
    oracle = oracle_adapter(oracle_rows) if oracle_rows is not None else oracle_navigation_adapter()
    merged = merge_sources(plan, oracle)
    included, excluded, unresolved = [], [], []
    for sid in sorted(merged):
        bucket, row = triage(merged[sid], profile)
        {"included": included, "excluded": excluded, "unresolved": unresolved}[bucket].append(row)
    # duplicates: several source ids that name the same canonical function keep the lowest id as primary.
    first = {}
    for row in included:
        key = (row["canonical_type_id"], row["side"], row["position"], tuple(row["mount"]), norm(row["name_uk"]) if row["identity"] == "new_type" else "")
        if key in first:
            row["duplicate_of"] = first[key]
        else:
            first[key] = row["source_id"]
    primary = {r["source_id"]: r for r in included if "duplicate_of" not in r}
    # A duplicate source id is the same function: its OEM and source links move to the primary row (nothing is dropped).
    for r in included:
        if "duplicate_of" in r:
            target = primary[r["duplicate_of"]]
            merge_oem(target["oem"], r["oem"])
            target["merged_source_ids"] = sorted({*target.get("merged_source_ids", []), r["source_id"]})
            target["oem_raw_count"] += r["oem_raw_count"]
    before = {r["source_id"]: len(r["oem"]) for r in primary.values()}
    present = {r["canonical_type_id"] for r in included}
    for item in additions:
        if item["canonical_type_id"] in present or item["source_id"] in merged:
            raise ValueError("addition repeats a catalogue type: " + item["name_uk"])
        present.add(item["canonical_type_id"])
        row = market_row(item)
        included.append(row)
        primary[item["canonical_type_id"]] = row
    # Aleto: OEM evidence only, attached to the exact canonical type, never across types.
    by_type = defaultdict(list)
    for item in aleto_adapter(aleto_rows):
        by_type[item["type_id"]].append(item)
    facts = catalogue_positions.construction_facts(profile)
    rows_of_type = defaultdict(list)
    for r in primary.values():
        rows_of_type[r["canonical_type_id"]].append(r)
    for r in primary.values():
        items = by_type.get(r["canonical_type_id"], [])
        items = [i for i in items if aleto_evidence.rows_for_place(rows_of_type[r["canonical_type_id"]], i["placement"]) == [r]]
        r["oem_raw_count"] += len(items)
        known = {e["code"] for e in r["oem"]}
        entries = aleto_oem(items, r["source_id"])
        for e in entries:
            if e["code"] in known:  # the stronger source already proves the number; market doubts do not weaken it
                e["flags"] = [f for f in e["flags"] if f not in aleto_evidence.WEAK_FLAGS]
        merge_oem(r["oem"], entries)
        strong = [i for i in items if not i["flags"]]
        observed = [dict(i["placement"], oem=normalize_oem(i["oem"])["code"]) for i in strong if i["placement"]]
        place = catalogue_positions.positions(r, facts, observed)
        r.update(positions=place["positions"], quantity=place["quantity"], position_missing=place["missing"],
                 placement_scheme=place["scheme"], master_condition=place["condition"], condition_unproven=place["condition_unproven"],
                 market_offers=len(items))
        r["applicability_detail"] = applicability(r, profile, bool(strong))
        if r["sources"] == ["plan.parts"] and not r["attribute_conflicts"] and (profile or {}).get("ktype"):
            r["applicability"] = KTYPE_MARKET_LABEL if strong else KTYPE_LABEL
    annotate_oem(list(primary.values()))
    return dict(contract=CONTRACT, engine=VERSION, vehicle_profile=profile or {}, included=included, excluded=excluded,
                unresolved=unresolved, stats=stats(merged, included, excluded, unresolved),
                oem_before=before)


def oem_stats(primary):
    entries = [e for r in primary for e in r["oem"]]
    status = Counter(e["status"] for e in entries)
    return dict(
        types_with_oem=sum(1 for r in primary if r["oem"]),
        types_with_confirmed_oem=sum(1 for r in primary if any(e["status"] == "source_linked" for e in r["oem"])),
        types_without_oem=sum(1 for r in primary if not r["oem"]),
        types_with_modification_oem=sum(1 for r in primary if any(e["fitment"] == "modification" for e in r["oem"])),
        types_with_generation_oem_only=sum(1 for r in primary if r["oem"] and all(e["fitment"] == "generation" for e in r["oem"])),
        types_with_conflicting_oem=sum(1 for r in primary if any(e["status"] == "cross_type_conflict" for e in r["oem"])),
        confirmed_by_both_sources=sum(1 for e in entries if e.get("also_from")),
        raw_values=sum(r["oem_raw_count"] for r in primary),
        distinct_raw_values=len({x for e in entries for x in e["raw"]}),
        normalized_codes=len(entries), distinct_normalized_codes=len({e["code"] for e in entries}),
        by_source=dict(Counter(e["source"] for e in entries)), by_status=dict(status),
        with_quantity_mark=sum(1 for e in entries if e["qty"]), with_suffix=sum(1 for e in entries if e["suffixes"]),
        zero_padding_removed=sum(1 for e in entries if "zero_padding_removed" in e["flags"]),
        merged_spellings=sum(len(e["raw"]) - 1 for e in entries),
        cross_type_conflicts=sorted({e["code"] for e in entries if e["status"] == "cross_type_conflict"}),
        needs_review=sorted({e["code"] for e in entries if e["status"] == "needs_review"}))


def verify_no_loss(plan_parts_rows, oracle_rows, catalogue, aleto_rows=()):
    """Proof that the Master Catalogue dropped nothing: every source id sits in exactly one bucket, every original
    OEM string survives (in a type, a merged duplicate, or an excluded/unresolved row)."""
    plan = plan_parts_adapter(plan_parts_rows)
    oracle = oracle_adapter(oracle_rows) if oracle_rows is not None else oracle_navigation_adapter()
    src_ids = {i["id"] for i in [*plan, *oracle]}
    placed = Counter(r["source_id"] for b in ("included", "excluded", "unresolved") for r in catalogue[b] if r["sources"] != ["aleto"])
    kept = {x for r in catalogue["included"] if "duplicate_of" not in r for e in r["oem"] for x in e["raw"]}
    kept |= {x for b in ("excluded", "unresolved") for r in catalogue[b] for x in r.get("source_oem_raw", [])}
    kept |= {x for r in catalogue["included"] if "duplicate_of" in r for x in r.get("source_oem_raw", [])}
    src_oem = {x for i in oracle for x in i.get("oem", [])}
    market = {(i["type_id"], i["oem"]) for i in aleto_adapter(aleto_rows) if normalize_oem(i["oem"])["code"]}
    held = {(r["canonical_type_id"], x) for r in catalogue["included"] for e in r["oem"] for x in e["raw"]}
    return dict(source_ids=len(src_ids), placed_ids=len(placed), missing_ids=sorted(src_ids - set(placed)),
                aleto_type_oem_links=len(market), missing_aleto_links=sorted(market - held),
                multiply_placed_ids=sorted(i for i, n in placed.items() if n > 1),
                source_oem_values=len(src_oem), kept_oem_values=len(src_oem & kept), missing_oem_values=sorted(src_oem - kept),
                ok=not (src_ids - set(placed)) and not (market - held) and all(n == 1 for n in placed.values()) and not (src_oem - kept))


def stats(merged, included, excluded, unresolved):
    primary = [r for r in included if "duplicate_of" not in r]
    return dict(
        source_types=len(merged),
        by_sources={"+".join(k): v for k, v in Counter(tuple(e["sources"]) for e in merged.values()).items()},
        included=len(included), included_primary=len(primary), duplicates=len(included) - len(primary),
        excluded=len(excluded), unresolved=len(unresolved),
        excluded_by_reason=dict(Counter(r["reason"] for r in excluded)),
        unresolved_by_reason=dict(Counter(r["reason"] for r in unresolved)),
        categories=len({r["section"] for r in primary}), subcategories=len({(r["section"], r["subcategory"]) for r in primary}),
        canonical_types=len({r["canonical_type_id"] for r in primary}),
        placements=len({(r["canonical_type_id"], r["side"], r["position"], tuple(r["mount"])) for r in primary}),
        market_additions=sum(1 for r in primary if r["identity"] == "market_addition"),
        new_types=sum(1 for r in primary if r["identity"] == "new_type"),
        positions=dict(
            physical_positions=sum(len(r["positions"]) for r in primary),
            types_with_positions=sum(1 for r in primary if r["positions"]),
            types_without_positions=sum(1 for r in primary if not r["positions"]),
            types_with_known_quantity=sum(1 for r in primary if r["quantity"] is not None),
            types_with_left_and_right=sum(1 for r in primary if {"left", "right"} <= {p["side"] for p in r["positions"]}),
            types_with_front_and_rear=sum(1 for r in primary if {"front", "rear"} <= {p["position"] for p in r["positions"]}),
            by_evidence=dict(sorted(Counter("+".join(p["evidence"]) for r in primary for p in r["positions"]).items()))),
        applicability=dict(
            modification=dict(sorted(Counter(r["applicability_detail"]["modification"]["status"] for r in primary).items())),
            depends_on_equipment=dict(sorted(Counter(str(r["applicability_detail"]["vin_configuration"]["depends_on_equipment"]) for r in primary).items())),
            unverified=sum(1 for r in primary if r["unverified"]),
            blocked=sum(1 for r in primary if r["applicability_detail"]["blocks_receiving"])),
        oem=oem_stats(primary),
        identity=dict(Counter(r["identity"] for r in primary)))


# ---------------------------------------------------------------- contract (layer 3 -> Warehouse)

def contract(catalogue):
    """Versioned, deterministic payload. `content_sha256` makes publication idempotent."""
    types = [dict(canonical_type_id=r["canonical_type_id"], name_uk=r["name_uk"], category=r["section"],
                  subcategory=r["subcategory"], kind=r["kind"], source_ids=r["source_id"], merged_source_ids=r.get("merged_source_ids", []), sources=r["sources"],
                  source_category=r.get("source_category", ""),
                  placement=dict(side=r["side"], position=r["position"], mount=r["mount"], status=r["placement_status"]),
                  positions=r["positions"], quantity=r["quantity"], position_missing=r["position_missing"],
                  applicability=r["applicability"], unverified=r["unverified"], applicability_detail=r["applicability_detail"],
                  oem=r["oem"]) | ({"market_status": r["market_status"]} if r.get("market_status") else {})
             for r in catalogue["included"] if "duplicate_of" not in r]
    aliases = [dict(source_id=r["source_id"], duplicate_of=r["duplicate_of"], canonical_type_id=r["canonical_type_id"])
               for r in catalogue["included"] if "duplicate_of" in r]
    body = dict(contract=CONTRACT, engine=VERSION, vehicle_profile=catalogue["vehicle_profile"], types=types,
                aliases=aliases, excluded=catalogue["excluded"], unresolved=catalogue["unresolved"])
    body["content_sha256"] = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True,
                                                       separators=(",", ":")).encode()).hexdigest()
    return body


def validate_contract(payload):
    """Warehouse-side guard: reject a malformed or tampered publication before any write."""
    errors = []
    if payload.get("contract") != CONTRACT:
        errors.append("unsupported contract version")
    body = {k: v for k, v in payload.items() if k != "content_sha256"}
    digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if digest != payload.get("content_sha256"):
        errors.append("content hash mismatch")
    seen = set()
    for t in payload.get("types", []):
        if not t.get("canonical_type_id") or not t.get("name_uk") or t.get("category") not in SECTIONS:
            errors.append(f"invalid type {t.get('source_ids')}")
        place = t.get("placement", {})
        key = (t.get("canonical_type_id"), place.get("side"), place.get("position"), tuple(place.get("mount", [])))
        if key in seen:
            errors.append(f"duplicate canonical type/placement {t['canonical_type_id']}")
        seen.add(key)
        places = t.get("positions")
        if (not isinstance(places, list) or (t.get("quantity") is not None and t["quantity"] != len(places))
                or any(p.get("position") not in ("front", "rear", "unknown") or p.get("side") not in ("left", "right", "unknown")
                       or not p.get("evidence") for p in places)
                or len({(p["position"], p["side"], tuple(p["mount"]), p["unit"]) for p in places}) != len(places)):
            errors.append(f"invalid positions on {t.get('canonical_type_id')}")
        elif {c for p in places for c in p["oem"]} - {o.get("code") for o in t.get("oem", [])}:
            errors.append(f"position OEM without a status on {t.get('canonical_type_id')}")
        if t.get("applicability_detail", {}).get("blocks_receiving") is not False:
            errors.append(f"invalid applicability on {t.get('canonical_type_id')}")
        for o in t.get("oem", []):
            if (not o.get("code") or o.get("source") not in ("oracle", "aleto", "factory") or not o.get("raw")
                    or o.get("fitment") not in ("modification", "generation")
                    or o.get("status") not in ("source_linked", "generation_candidate", "cross_type_conflict", "needs_review")
                    or (o["status"] == "source_linked" and o["fitment"] != "modification")):
                errors.append(f"invalid OEM on {t.get('canonical_type_id')}")
    return errors


SOURCE_ORDER = ("oracle", "plan.parts", "aleto")


def sort_key(r):
    return r["section"], r["subcategory"], r["name_uk"], r["source_id"] or 0, r["canonical_type_id"]


def marked(entry):
    return entry["code"] + {"source_linked": "", "generation_candidate": "?"}.get(entry["status"], "*")


def to_csv(catalogue):
    """OEM marks: none = linked to the modification, "?" = generation candidate, "*" = conflict or needs review."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["Категорія", "Підкатегорія", "Запчастина", "Фізичне розташування", "OEM", "Джерело", "Статус застосовності",
                "ID джерела", "Канонічний тип", "Кількість місць", "Залежить від комплектації", "Комплектація VIN"])
    equipment = {True: "так", False: "ні", None: "не оцінено"}
    for r in sorted((r for r in catalogue["included"] if "duplicate_of" not in r),
                    key=sort_key):
        place = "; ".join(p["label_uk"] for p in r["positions"]) or "не визначено"
        w.writerow([r["section"], r["subcategory"], r["name_uk"], place, "; ".join(map(marked, r["oem"])),
                    "+".join(sorted({*r["sources"], *(["aleto"] if r["market_offers"] else [])}, key=SOURCE_ORDER.index)), r["applicability"],
                    r["source_id"] or "", r["canonical_type_id"],
                    r["quantity"] if r["quantity"] is not None else "не визначено",
                    equipment[r["applicability_detail"]["vin_configuration"]["depends_on_equipment"]], "не перевірено"])
    return out.getvalue()


def positions_csv(catalogue):
    """One row per physical place; a type without a proven place keeps one row with the missing facts."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["ID джерела", "Категорія", "Підкатегорія", "Запчастина", "Місце", "Вісь", "Сторона", "Рівень", "Докази місця", "OEM цього місця",
                "Бракує даних"])
    for r in sorted((r for r in catalogue["included"] if "duplicate_of" not in r), key=sort_key):
        codes = {e["code"]: marked(e) for e in r["oem"]}
        head = [r["source_id"] or "", r["section"], r["subcategory"], r["name_uk"]]
        for p in r["positions"]:
            w.writerow([*head, p["label_uk"], p["position"], p["side"], "+".join(p["mount"]), "+".join(p["evidence"]), "; ".join(codes[c] for c in p["oem"]), ", ".join(r["position_missing"])])
        if not r["positions"]:
            w.writerow([*head, "не визначено", "unknown", "unknown", "", "", "", ", ".join(r["position_missing"])])
    return out.getvalue()


def oem_csv(catalogue):
    """Every source OEM string with its normalised code, so normalisation is auditable and nothing is lost."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["ID джерела", "Запчастина", "OEM (нормалізований)", "Оригінальні значення джерела", "Кількість (з позначки)",
                "Суфікс", "Джерело", "Статус", "Конфлікт з типами", "Прапорці", "Також із", "Рівень застосовності"])
    for r in sorted((r for r in catalogue["included"] if "duplicate_of" not in r), key=lambda r: (r["source_id"] is None, r["source_id"] or 0, r["name_uk"])):
        for e in r["oem"]:
            w.writerow([r["source_id"], r["name_uk"], e["code"], " | ".join(e["raw"]), ",".join(map(str, e["qty"])),
                        ",".join(e["suffixes"]), e["source"], e["status"], ",".join(e.get("conflicts_with_types", [])),
                        ",".join(e["flags"]), ",".join(e.get("also_from", [])), e["fitment"]])
    return out.getvalue()


def excluded_csv(catalogue):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["ID джерела", "Назва (EN)", "Назва (UA)", "Статус", "Причина", "Джерела"])
    for status, rows in (("виключено", catalogue["excluded"]), ("не визначено", catalogue["unresolved"])):
        for r in rows:
            w.writerow([r["source_id"], r["name_en"], r["name_uk"], status, r["reason_uk"], "+".join(r["sources"])])
    for r in catalogue["included"]:
        if "duplicate_of" in r:
            w.writerow([r["source_id"], r["name_en"], r["name_uk"], "дублікат", f"Дублікат типу {r['duplicate_of']}", "+".join(r["sources"])])
    return out.getvalue()


def types_by_source_id(catalogue):
    """Every included source id (duplicates too) -> its canonical type."""
    return {r["source_id"]: r["canonical_type_id"] for r in catalogue["included"] if r["source_id"]}


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")


def main(argv=None):
    """python -m app.services.data_engine inputs.json out_dir

    inputs: plan_parts and oracle rows, profile, and either resolved `aleto` rows or `aleto_offers`
    {manufacturer, model, offers}, which are resolved here against the types of this very catalogue.
    """
    import sys
    args = argv or sys.argv[1:]
    if len(args) != 2:
        raise SystemExit("usage: data_engine INPUTS.json OUT_DIR")
    data = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    out = Path(args[1])
    out.mkdir(parents=True, exist_ok=True)
    profile, aleto, market = data.get("profile"), data.get("aleto") or (), data.get("aleto_offers")
    additions = ()
    if market:
        base = build_catalogue(data.get("plan_parts"), data.get("oracle"), (), profile)
        names = dict(manufacturer=market["manufacturer"], model=market["model"])
        additions, outside = aleto_evidence.select_additions(market["offers"], types_by_source_id(base), profile or {}, **names)
        wider = build_catalogue(data.get("plan_parts"), data.get("oracle"), (), profile, additions)
        aleto, decisions = aleto_evidence.collect(market["offers"], types_by_source_id(base), profile or {},
                                                  rows=[r for r in wider["included"] if "duplicate_of" not in r], **names)
        _write_json(out / "aleto_outside_types.json", outside)
        aleto_evidence.write_decisions(out / "aleto_decisions.json", decisions)
        _write_json(out / "stats_before_aleto.json", base["stats"])
    cat = build_catalogue(data.get("plan_parts"), data.get("oracle"), aleto, profile, additions)
    payload = contract(cat)
    problems = validate_contract(payload)
    if problems:
        raise SystemExit("contract invalid: " + "; ".join(problems[:5]))
    _write_json(out / "catalogue.json", payload)
    (out / "catalogue.csv").write_text(to_csv(cat), encoding="utf-8-sig", newline="\n")
    (out / "excluded_and_unresolved.csv").write_text(excluded_csv(cat), encoding="utf-8-sig", newline="\n")
    (out / "oem_normalization.csv").write_text(oem_csv(cat), encoding="utf-8-sig", newline="\n")
    (out / "positions.csv").write_text(positions_csv(cat), encoding="utf-8-sig", newline="\n")
    _write_json(out / "no_loss_proof.json", verify_no_loss(data.get("plan_parts"), data.get("oracle"), cat, aleto))
    _write_json(out / "stats.json", cat["stats"])
    sys.stdout.buffer.write((json.dumps(cat["stats"], ensure_ascii=False, indent=1) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
