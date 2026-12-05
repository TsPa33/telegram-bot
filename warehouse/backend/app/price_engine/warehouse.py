"""The stored price base of the Warehouse as input of the Price Engine, and the answer a client may see.

One "view" holds the offers of one model line (VOLVO XC90), classified once per import revision. Classifying a large
model takes seconds, so it runs in one background thread; a request waits a little and then answers "preparing".
"""
import logging
import os
import re
import time
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import timezone
from threading import Lock

from pydantic import ValidationError
from sqlalchemy import and_, select
from sqlalchemy.orm import Session, aliased

from app.models import Vehicle
from app.models.catalogue import CatalogueApplication as Application
from app.models.catalogue import CatalogueEntity as Entity
from app.models.catalogue import CatalogueOffer as Offer
from app.models.catalogue import CataloguePath as Path
from app.models.catalogue import CataloguePrice as Price
from app.models.catalogue import CatalogueSource as Source
from app.models.catalogue import CatalogueState
from app.price_engine import VERSION, matching, pricing
from app.price_engine.contract import PriceRequest

log = logging.getLogger(__name__)
ENGINE = "carpot.price-engine." + VERSION
MIN_SAMPLE, FRESH_DAYS, MAX_AGE_DAYS = 3, 14, 90  # the accepted policy of Price Engine 1.0
WAIT_SECONDS = 1  # the request holds a workspace lock, so the client asks again instead
RETRY_SECONDS = 60
# Every offer states both amounts, so no rate is applied here. The currency of the client's own price changes nothing.
CURRENCY = "USD"
MAX_VIEWS = 8
LABELS = {"recommended": "Ринковий орієнтир", "limited": "Мало пропозицій", "none": "Немає даних про ціни", "preparing": "Готуємо орієнтир"}
REASONS = {
    "limited_sample": "Мало пропозицій", "wide_price_range": "Великий розкид цін", "mixed_variants": "Є різні виконання деталі",
    "outliers_present": "Нетипові ціни не враховано", "older_observations": "Частина цін старша за два тижні",
    "type_by_name_only": "Тип деталі визначено за назвою", "compatibility_not_fully_checked": "Сумісність перевірено не повністю"}
CONDITIONS = {"used": "used", "unknown": "used", None: "used", "damaged": "damaged", "new": "new_original"}
# What a vehicle directory adds to the model name of a market listing: generation, platform code, body.
MODEL_TAIL = re.compile(r"[a-z]\d{1,2}|\d[a-z]|i{1,3}|iv|vi{0,3}|avant|sportback|sedan|saloon|limousine|estate|variant|wagon|kombi|hatchback|quattro")


def enabled():
    return os.getenv("WAREHOUSE_PRICE_ENGINE_ENABLED", "false").strip().lower() == "true"


def same_maker(a, b):
    a, b = matching.norm(a), matching.norm(b)
    return bool(a and b) and (a == b or a.startswith(b + " ") or b.startswith(a + " "))


def listing_model(name, known):
    """The model name the price base uses for a vehicle model ("A4 B9 Avant" -> "A4"), or None."""
    words = matching.norm(re.sub(r"\([^)]*\)", " ", name or "")).split()
    for size in range(len(words), 0, -1):
        if size < len(words) and not MODEL_TAIL.fullmatch(words[size]):
            continue
        found = known.get("".join(words[:size]))
        if found and all(MODEL_TAIL.fullmatch(w) for w in words[size:]):
            return found
    return None


class View:
    """Offers of one model line, and the OEM index of the whole manufacturer."""

    def __init__(self, maker, model):
        self.maker, self.model = maker, model
        self.offers, self.parsed, self.spans = {}, {}, {}
        self.by_type, self.by_code, self.by_word = defaultdict(set), defaultdict(set), defaultdict(set)
        self.maker_codes, self.memory, self.rates = {}, {}, {}
        self.lock = Lock()

    def add(self, rows, previous=None, *, own=True):
        for offer, paths, spans in rows:
            key = (offer["title"], offer["oem"], paths)
            parsed = self.memory.get(key) or (previous.memory.get(key) if previous else None)
            if parsed is None:
                parsed = matching.parse(dict(offer, paths=paths), self.maker, self.model)
            self.memory[key] = parsed
            id = offer["article"]
            self.offers[id], self.parsed[id], self.spans[id] = offer, parsed, spans if own else frozenset()
            for tid in parsed["types"] | ({parsed["head"]} if parsed["head"] else set()):
                self.by_type[tid].add(id)
            if parsed["code"]:
                self.by_code[parsed["code"]].add(id)
            if not parsed["types"] and not parsed["head"] and parsed["phrase"]:
                self.by_word[parsed["phrase"].split()[0]].add(id)

    def linked(self, id, year):
        """The source lists the offer for this generation. Without catalogue years only the title can prove it."""
        return any(not year or first and first <= year <= (last or 9999) for first, last in self.spans[id])

    def candidates(self, request):
        """Only offers that can concern the request. matching.match() gives the same answer as on the whole base."""
        codes = {c for c in map(matching.oem_code, request.oem) if c}
        phrase = matching.surface(dict(title=request.name, manufacturer=request.manufacturer, model=request.model))["phrase"].split()
        ids = set(self.by_type[str(request.canonical_type_id)]) | (self.by_word[phrase[0]] if phrase else set())
        for code in codes | {self.parsed[id]["code"] for id in ids} - {""}:
            ids |= self.by_code[code]
        usable = lambda id: self.parsed[id]["code"] in codes or self.linked(id, request.year) or any(not first for first, _ in self.spans[id])
        return [id for id in sorted(ids) if usable(id)]


def offer_rows(db, condition, models=()):
    """(offer of the engine, category paths, catalogue years of these models) with the newest observation of every offer."""
    latest = (select(Price.offer_id, Price.price_uah, Price.price_usd, Price.observed_at).join(Offer, Offer.id == Price.offer_id).where(condition)
              .distinct(Price.offer_id).order_by(Price.offer_id, Price.observed_at.desc()).subquery())
    paths, spans = defaultdict(set), defaultdict(set)
    for id, model, raw in db.execute(select(Path.offer_id, Path.model_id, Path.raw).join(Offer, Offer.id == Path.offer_id).where(condition)):
        paths[id].add((raw.get("source_category") or raw.get("category") or "", raw.get("source_subcategory") or raw.get("subcategory") or ""))
        if model in models:
            spans[id].add(tuple(int(raw[k]) if str(raw.get(k) or "").isdecimal() else None for k in ("year_from", "year_to")))
    rows = db.execute(select(Offer.id, Offer.properties, Source.name, latest.c.price_uah, latest.c.price_usd, latest.c.observed_at)
                      .join(Source, Source.id == Offer.source_id).join(latest, latest.c.offer_id == Offer.id).where(condition))
    amount = lambda value: value if value is not None and value.is_finite() and value > 0 else None
    for id, props, source, uah, usd, seen in rows:
        yield (dict(source=source, article=id, title=props.get("part_name") or "", oem=(props.get("oem") or "").strip(), condition=props.get("condition") or "",
                    uah=amount(uah), usd=amount(usd), observed_at=seen.astimezone(timezone.utc).isoformat()),
               tuple(sorted(paths[id])) or (("", ""),), frozenset(spans[id]))


def applied(models):
    return Offer.id.in_(select(Application.offer_id).where(Application.model_id.in_(models)))


def directory(db):
    """{maker: [(model id, model name)]} of the price base."""
    brand, model = aliased(Entity), aliased(Entity)
    makers = defaultdict(list)
    for maker, id, name in db.execute(select(brand.name, model.id, model.name).join(model, and_(model.parent_id == brand.id, model.kind == "model"))):
        makers[maker].append((id, name))
    return makers


def build(key, models, maker_models, previous):
    from app.db import engine

    started = time.monotonic()
    view = View(*key[1:])
    with Session(engine()) as db:
        view.add(offer_rows(db, applied(models), set(models)), previous)
        view.rates = matching.exchange_rates(view.offers.values())
        for id, raw in db.execute(select(Offer.id, Offer.properties.op("->>")("oem")).where(applied(maker_models))):
            code = matching.oem_code(raw)
            if code:
                view.maker_codes.setdefault(code, set()).add(id)
    log.info("price base view: %s offers in %.1fs", len(view.offers), time.monotonic() - started)
    return view


class Views:
    """Finished views by revision, one build at a time."""

    def __init__(self):
        self.lock, self.ready, self.jobs, self.failed = Lock(), OrderedDict(), {}, {}
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="price-base")

    def get(self, key, models, maker_models, deadline):
        """A View, "preparing" or "unavailable"."""
        with self.lock:
            if key in self.ready:
                self.ready.move_to_end(key)
                return self.ready[key]
            if self.failed.get(key, 0) > time.monotonic():
                return "unavailable"
            if key not in self.jobs:
                for old in [k for k, job in self.jobs.items() if k[1:] == key[1:] and job.done()]:
                    del self.jobs[old]
                previous = next((v for k, v in self.ready.items() if k[1:] == key[1:]), None)
                self.jobs[key] = self.pool.submit(build, key, models, maker_models, previous)
            job = self.jobs[key]
        try:
            view = job.result(timeout=max(0, deadline - time.monotonic()))
        except FutureTimeout:
            return "preparing"
        except Exception:
            log.exception("price base view failed")
            with self.lock:
                self.jobs.pop(key, None)
                self.failed = {key: time.monotonic() + RETRY_SECONDS}
            return "unavailable"
        with self.lock:
            self.jobs.pop(key, None)
            for old in [k for k in self.ready if k[1:] == key[1:]]:
                del self.ready[old]
            self.ready[key] = view
            while len(self.ready) > MAX_VIEWS:
                self.ready.popitem(last=False)
        return view


views = Views()


def question(values, type_id, name, *, codes=(), place=None, condition="used", currency=CURRENCY):
    """A request of the engine, or None when the position cannot be asked about."""
    place = place or {}
    details = place.get("details") if isinstance(place.get("details"), dict) else {}
    mount = place.get("mount") or details.get("mount") or []
    text = lambda *parts, size: " ".join(str(p) for p in parts if p)[:size].strip()
    codes = [c for c in dict.fromkeys(str(c).strip() for c in codes if c) if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./()-]{2,39}", c)]
    pick = lambda field, allowed: place.get(field) if place.get(field) in allowed else "unknown"
    try:
        return PriceRequest(
            canonical_type_id=type_id, name=name, oem=codes[:30], manufacturer=text(values.get("manufacturer"), size=60), model=text(values.get("model"), size=60),
            year=values.get("year") or None, engine=text(values.get("engine"), size=60),
            modification=text(values.get("fuel_type"), values.get("drive_type") or values.get("drive"), size=120), condition=CONDITIONS[condition], currency=currency,
            placement=dict(side=pick("side", ("left", "right")), position=pick("position", ("front", "rear")),
                           mount=[m for m in ([mount] if isinstance(mount, str) else mount) if m in ("upper", "lower", "inner", "outer")][:4]))
    except (ValidationError, KeyError):
        return None


def recognised_type(name, type_id, values):
    """The function of a part that has no Data Engine row, recognised the way the titles of offers are.

    The stock classifier keeps separate types for a few names ("Фара", "Двері"), which no offer would ever match."""
    parsed = matching.parse(dict(title=name, oem="", article="", paths=(("", ""),)), values.get("manufacturer") or "", values.get("model") or "")
    return parsed["head"] or type_id or (next(iter(parsed["types"])) if len(parsed["types"]) == 1 else None)


def contract_facts(row):
    """(name, OEM numbers, place) of a plan row pinned to the Data Engine catalogue."""
    origin = ((row.plan_v3 or {}).get("catalogue_contract") if row is not None else None) or {}
    codes = [o["code"] for o in origin.get("oem", ()) if o.get("status") in ("source_linked", "generation_candidate")]
    return origin.get("name_uk"), codes, origin.get("position") or origin.get("placement")


def answer(view, request, rates, now):
    ids = view.candidates(request)
    accepted, _, found = matching.match(request, [view.offers[i] for i in ids], {i: view.parsed[i] for i in ids}, rates,
                                        {i for i in ids if view.linked(i, request.year)})
    items, _, stale = pricing.choose(accepted, now, min_sample=MIN_SAMPLE, fresh_days=FRESH_DAYS, max_age_days=MAX_AGE_DAYS)
    result = pricing.reference(items, found, request.currency, now, min_sample=MIN_SAMPLE, stale=stale)
    if not items:
        return empty("none", request.currency)
    strange = [o["amount"] for o in result["outliers"]]
    normal = sorted(pricing.money(a["amount"]) for a in items if pricing.money(a["amount"]) not in strange)
    return dict(empty("limited" if result["limited_sample"] else "recommended", request.currency), recommended=str(result["recommended"]),
                minimum=str(normal[0]), maximum=str(normal[-1]), offer_count=len(normal), confidence=result["confidence"],
                notes=[REASONS[r] for r in result["confidence_reasons"] if r in REASONS],
                observed_from=result["observed_from"][:10], observed_to=result["observed_to"][:10])


def empty(status, currency):
    """Everything a client may see. There are no source names, links, titles, article or OEM numbers of an offer."""
    return dict(status=status, label=LABELS.get(status, LABELS["none"]), currency=currency, recommended=None, minimum=None, maximum=None, offer_count=0,
                confidence="none", notes=[], observed_from=None, observed_to=None, is_sale_price=False)


def references(db, requests, *, wait=WAIT_SECONDS, now=None):
    """{key: public reference} for {key: request or None}. A failure never reaches the caller: the reference is optional."""
    out = {key: empty("none", r.currency if r else CURRENCY) for key, r in requests.items()}
    asked = {key: r for key, r in requests.items() if r}
    if not asked:
        return out
    now = now or pricing.utcnow()
    try:
        with db.begin_nested():
            _answer_all(db, asked, out, time.monotonic() + wait, now)
    except Exception:
        log.exception("price reference failed")
        for key, r in asked.items():
            if out[key]["status"] == "none":
                out[key] = empty("unavailable", r.currency)
    return out


def _answer_all(db, asked, out, deadline, now):
    state = db.get(CatalogueState, 1)
    if state is None:
        return
    makers, groups, lines = directory(db), defaultdict(dict), {}
    for key, request in asked.items():
        line = (request.manufacturer, request.model)
        if line not in lines:
            owned = [(id, name) for maker, rows in makers.items() if same_maker(maker, request.manufacturer) for id, name in rows]
            known = {}
            for _, name in sorted(owned, key=lambda m: m[1]):
                known.setdefault(matching.model_key(name), name)
            model = listing_model(request.model, known)
            lines[line] = model and (matching.norm(request.manufacturer), model, tuple(sorted(i for i, n in owned if matching.model_key(n) == matching.model_key(model))),
                                     tuple(sorted(i for i, _ in owned)))
        if lines[line]:
            groups[lines[line]][key] = request.model_copy(update={"model": lines[line][1]})
    for (maker, model, models, maker_models), requests in groups.items():
        view = views.get((state.revision, maker, model), models, maker_models, deadline)
        if isinstance(view, str):
            for key, request in requests.items():
                out[key] = empty(view, request.currency)
            continue
        # The same number on another model of the maker is the same part.
        codes = {c for r in requests.values() for c in map(matching.oem_code, r.oem) if c}
        missing = sorted({id for c in codes for id in view.maker_codes.get(c, ())} - view.offers.keys())
        if missing:
            rows = [(o, p, s) for start in range(0, len(missing), 500) for o, p, s in offer_rows(db, Offer.id.in_(missing[start:start + 500]))]
        else:
            rows = []
        with view.lock:
            view.add(rows, own=False)
            answers = {}
            for key, request in requests.items():
                same = request.model_dump_json()
                if same not in answers:
                    answers[same] = answer(view, request, view.rates, now)
                out[key] = answers[same]


def part_questions(db, parts, account, *, currency=CURRENCY):
    """{part id: request or None} for stock parts of one workspace, built from the part and its donor only."""
    from app.services.price_guidance import context

    contexts, requests = context(db, parts, account), {}
    for part in parts:
        ctx = contexts[part.id]
        name, codes, place = contract_facts(ctx["link"])
        values = dict(ctx["values"], drive_type=getattr(ctx["vehicle"], "drive_type", None))
        type_id = ctx["type_id"] if name else recognised_type(part.name, ctx["type_id"], values)
        requests[part.id] = question(values, type_id, name or part.name, codes=[part.oem_number, *codes], place=place or ctx["placement"],
                                     condition=part.condition, currency=currency) if type_id else None
    return requests


def for_parts(db, parts, account, *, wait=WAIT_SECONDS):
    """Rows of the price-guidance API for stock parts of one workspace. Reads only; selling prices are never touched."""
    requests = part_questions(db, parts, account)
    found = references(db, requests, wait=wait)
    level = {"recommended": "A", "limited": "B"}
    return {p.id: dict(part_id=p.id, level=level.get(found[p.id]["status"], "D"), label=found[p.id]["label"], cohorts=[], examples=[], example_count=0,
                       offer_count=found[p.id]["offer_count"], reasons={}, policy=ENGINE, reference=found[p.id],
                       seller_price=str(p.selling_price) if p.selling_price is not None else None, seller_currency=p.currency) for p in parts}


def for_plan_row(db, vehicle: Vehicle, row, *, wait=WAIT_SECONDS):
    """Reference for a plan position that is not in stock yet."""
    from app.services.constructive_identity import type_for_row

    plan = row.plan_v3 or {}
    name, codes, place = contract_facts(row)
    values = {k: getattr(vehicle, k, None) for k in ("manufacturer", "model", "year", "engine", "fuel_type", "drive_type")}
    type_id = plan.get("canonical_part_type_id")
    if not name:
        type_id = recognised_type(row.name, type_for_row(row) or type_id, values)
    place = place or (plan.get("snapshot") or {}).get("installation_position")
    request = question(values, type_id, name or row.name, codes=codes, place=place, condition=row.condition) if type_id else None
    return references(db, {"row": request}, wait=wait)["row"]
