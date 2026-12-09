"""Factory catalogue (EPC) of one VIN from PartsBond, kept in the shared CarPot catalogue.

Every answer is a row of ``vin_evidence_snapshots`` without an owner, so any workspace that enters the same VIN reads it
without a new request. A request is reserved in the database before it is sent; the reservation names the request, so the
same answer is never bought twice, and an unanswered request stays ``uncertain`` until a person reconciles the provider's
balance. Nothing is retried by itself.

Rows (provider ``partsbond``):

=====================  ===================  ===========================================================
source                 contract_version     meaning
=====================  ===================  ===========================================================
partsbond_raw          r + request key      one request: pending -> saved | refused | uncertain -> released
partsbond_epc_job      epc-job-v1           progress of the walk of one VIN (one row per VIN)
partsbond_catalogue    pb-catalogue-v1      the normalised catalogue built from the saved answers
partsbond_settings     pb-settings-v1       reviewed decisions for one VIN (optional)
partsbond_mapping      pb-mapping-v1        private name rules of the provider (one row, VIN 0…0)
=====================  ===================  ===========================================================

Paid requests: only the accounts named in ``WAREHOUSE_VIN_PARTSBOND_ACCOUNTS`` (``actor id:workspace id`` pairs) on staging,
within the budget kept by the CRM (``vin_management.settings``). Every other account reads what is saved.
"""
import base64
import gzip
import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.vin_evidence import VinEvidenceSnapshot as Evidence
from app.partsbond import PartsBondError
from app.partsbond.store import cache_key
from app.partsbond.transport import CODES, METHODS, Client, Refused, request_params, validate

log = logging.getLogger(__name__)

PROVIDER = "partsbond"
RAW, JOB, CATALOGUE, SETTINGS, MAPPING = "partsbond_raw", "partsbond_epc_job", "partsbond_catalogue", "partsbond_settings", "partsbond_mapping"
JOB_VERSION, CATALOGUE_VERSION, SETTINGS_VERSION, MAPPING_VERSION = "epc-job-v1", "pb-catalogue-v1", "pb-settings-v1", "pb-mapping-v1"
CONFIG_VIN = "00000000000000000"
STALE = timedelta(minutes=3)          # a running walk that wrote nothing for so long has lost its process
VIN_RE = re.compile(r"[A-HJ-NPR-Z0-9]{17}")
TYPICAL_REQUESTS = 460                # one VIN answer, the main groups, ~45 branches and ~410 nodes of a modern car (Volvo XC90 II)
STAGES = ("local", "vehicle", "characteristics", "tree", "parts", "oem", "ready")


class Stop(Exception):
    """The walk cannot go on without a person: budget, permission, an uncertain request or a refusal of the provider."""

    def __init__(self, reason, text):
        super().__init__(text)
        self.reason = reason


# ---------------------------------------------------------------- access

def accounts():
    """{(actor id, workspace id)} allowed to buy. Ids, not names: a renamed account keeps its rights, a namesake gets none."""
    out = set()
    for item in os.getenv("WAREHOUSE_VIN_PARTSBOND_ACCOUNTS", "").split(","):
        actor, _, workspace = item.strip().partition(":")
        if actor and workspace:
            out.add((actor.strip(), workspace.strip()))
    return out


def paid_allowed(who):
    from app.config import is_staging

    return is_staging() and (str(who.actor_id), str(who.workspace_account_id)) in accounts()


def vin_value(value):
    value = (value or "").strip().upper()
    if not VIN_RE.fullmatch(value):
        raise HTTPException(422, "VIN має складатися з 17 символів без I, O, Q")
    return value


def now():
    return datetime.now(timezone.utc)


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _lock(db, value):
    from app.services.plan_parts_vin import _lock as lock

    lock(db, value)


# ---------------------------------------------------------------- raw answers

def _gz(text):
    return base64.b64encode(gzip.compress(text.encode(), mtime=0)).decode()


def _plain(value):
    return gzip.decompress(base64.b64decode(value)).decode()


def version_of(key):
    return "r" + key[:19]


def raw_row(db, vin, key):
    return db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == vin, Evidence.contract_version == version_of(key),
                                            Evidence.source == RAW))


def raw_values(vin, method, params, text, *, origin, credits=0, actor=None, saved_at=None):
    """A saved answer. The body is kept exactly as received (compressed) with its checksum."""
    key = cache_key(method, params)
    return dict(provider=PROVIDER, vin=vin, contract_version=version_of(key), source=RAW, status="saved", missing=[], logo_field_available=False,
                vehicle=dict(method=method, key=key, params=request_params(method, params), origin=origin, credits=credits, actor_id=actor,
                             saved_at=saved_at or now().isoformat(), sha256=hashlib.sha256(text.encode()).hexdigest(), body=_gz(text)))


def body_of(row):
    """The answer of a saved row, or None when the row is not a saved answer or its checksum does not match."""
    if row is None or row.status != "saved" or not row.vehicle.get("body"):
        return None
    text = _plain(row.vehicle["body"])
    if hashlib.sha256(text.encode()).hexdigest() != row.vehicle["sha256"]:
        raise PartsBondError("Збережену відповідь PartsBond пошкоджено")
    return json.loads(text)


class Store:
    """The interface of the pilot file store (``get``) over the shared database, read only.

    ``catalogue.build`` reads every answer through it; a missing answer leaves its branch unloaded and the catalogue incomplete."""

    def __init__(self, db, vin):
        self.db, self.vin = db, vin
        self._keys = None

    def keys(self):
        """Request keys of the saved answers of this VIN; the bodies are not read."""
        if self._keys is None:
            self._keys = set(self.db.scalars(select(Evidence.vehicle["key"].as_string()).where(
                Evidence.provider == PROVIDER, Evidence.vin == self.vin, Evidence.source == RAW, Evidence.status == "saved")))
        return self._keys

    def has(self, method, params):
        return cache_key(method, params) in self.keys()

    def bodies(self, method):
        for row in self.db.scalars(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == self.vin, Evidence.source == RAW,
                                                          Evidence.status == "saved", Evidence.vehicle["method"].as_string() == method)):
            yield body_of(row)

    def get(self, method, params):
        key = cache_key(method, params)
        found = body_of(raw_row(self.db, self.vin, key)) if key in self.keys() else None
        if found is None and method == "vin":
            from app.services import vin_management as vm

            report = vm.report(self.db, self.vin)      # the VIN answer bought through the CRM or the decoder
            raw = report.vehicle.get("raw") if report else None
            found = raw if isinstance(raw, dict) and str(raw.get("code")) == "1" else None
        return found


# ---------------------------------------------------------------- what is saved and what is missing

def survey(store, vin):
    """What the saved answers of one VIN cover. Requests that are still unknown (children of unloaded branches) are not counted."""
    from app.partsbond import tree, vehicle

    out = dict(vin_saved=False, groups_saved=False, structures_saved=0, structures_missing=0, leaves_total=0, leaves_loaded=0, tree_complete=False,
               missing=[], car=None)
    answer = store.get("vin", {"vin": vin})
    if answer is None:
        out["missing"] = [("vin", {"vin": vin})]
        return out
    car = vehicle.normalize(answer)
    out.update(vin_saved=True, car=car)
    identity = dict(mcid=car["mcid"], brand=car["brand"], vin=vin)
    group_params = dict(mcid=car["mcid"], brandCode=car["brand"], vin=vin)
    groups = store.get("group", group_params)
    if groups is None:
        out["missing"] = [("group", group_params)]
        return out
    out["groups_saved"] = True
    queue = [dict(brandCode=car["brand"], mcid=car["mcid"], vin=vin, num=str(g["num"])) for g in groups["data"]]
    leaves, missing, seen = [], [], set()
    while queue:
        request = queue.pop(0)
        signature = cache_key("structure", request)
        if signature in seen:
            raise PartsBondError("Гілка каталогу повторюється")
        seen.add(signature)
        saved = store.get("structure", request)
        if saved is None:
            missing.append(("structure", request))
            continue
        out["structures_saved"] += 1
        for row in saved["data"]:
            if row.get("has_child") == 1:
                queue.append(tree.child_request(row, **identity))
            else:
                leaves.append(dict(brandCode=car["brand"], mcid=car["mcid"], vin=vin, num=str(row["num"]), mid=str(row["mid"]), subgroup=str(row["subgroup"])))
    unique = {cache_key("part", p): p for p in leaves}
    loaded = {k for k in unique if k in store.keys()}
    out.update(structures_missing=len(missing), leaves_total=len(unique), leaves_loaded=len(loaded), tree_complete=not missing,
               missing=missing + [("part", p) for k, p in unique.items() if k not in loaded])
    return out


def credits(requests):
    return sum(METHODS[m][3] or 0 for m, _ in requests)


def estimate(survey_):
    """Credits by the provider's published tariff for what is known to be missing; ``exact`` is False while branches are unknown."""
    known = credits(survey_["missing"])
    exact = survey_["tree_complete"]
    if not survey_["groups_saved"]:
        # the tree is unknown: a modern car needs about TYPICAL_REQUESTS requests
        known = (0 if survey_["vin_saved"] else METHODS["vin"][3]) + TYPICAL_REQUESTS - 1
    return dict(credits=known, exact=exact, requests=len(survey_["missing"]) if exact else None)


# ---------------------------------------------------------------- budget

def spent(db):
    """Credits of EPC requests: every reservation, except one a person reconciled as not charged."""
    rows = db.execute(select(Evidence.status, Evidence.vehicle["credits"].as_integer(), Evidence.vehicle["charged"].as_boolean())
                      .where(Evidence.provider == PROVIDER, Evidence.source == RAW))
    return sum(c or 0 for status, c, charged in rows if status != "released" or charged)


def today_requests(db):
    midnight = now().replace(hour=0, minute=0, second=0, microsecond=0)
    return db.scalar(select(func.count()).select_from(Evidence).where(Evidence.provider == PROVIDER, Evidence.source == RAW,
                                                                    Evidence.observed_at >= midnight, Evidence.vehicle["origin"].as_string() == "api")) or 0


def epc_daily_limit():
    """Optional cap of EPC requests per day. Unset: the credit budget is the only limit."""
    try:
        return max(0, int(os.getenv("WAREHOUSE_VIN_PARTSBOND_EPC_DAILY_REQUESTS", "")))
    except ValueError:
        return None


def budget(db):
    from app.services import vin_management as vm

    s = vm.settings(db)
    return dict(budget_credits=s["budget_credits"], reserved_credits=s["reserved_credits"], available_credits=max(0, s["budget_credits"] - s["reserved_credits"]),
                budget_source=s["budget_source"], api_enabled=s["api_enabled"], credentials_configured=s["credentials_configured"],
                vin_daily_limit=s["daily_limit"], vin_daily_attempts=s["daily_attempts"], epc_daily_limit=epc_daily_limit(), epc_requests_today=today_requests(db),
                epc_reserved_credits=s.get("epc_reserved_credits", 0))


# ---------------------------------------------------------------- one paid request

class Buyer:
    """Sends one request at a time, only after the reservation is committed."""

    def __init__(self, factory, vin, actor, *, client_factory=Client, max_credits=0):
        self.factory, self.vin, self.actor, self.client_factory = factory, vin, actor, client_factory
        self.max_credits, self.spent, self.client = max_credits, 0, None

    def close(self):
        if self.client is not None:
            self.client.http.close()

    def _client(self):
        if self.client is None:
            from app.services.vin_management import live_env

            self.client = self.client_factory(live_env())
        return self.client

    def buy(self, method, params):
        key, price = cache_key(method, params), METHODS[method][3]
        if price is None:
            raise Stop("tariff", f"Тариф методу {method} не підтверджено")
        if self.spent + price > self.max_credits:
            raise Stop("confirm", "Досягнуто погодженої суми. Підтвердіть продовження")
        with self.factory() as db, db.begin():
            _lock(db, "vinbase-budget-v1")
            _lock(db, "pb:" + key)
            row = raw_row(db, self.vin, key)
            if row is not None and row.status == "saved":
                return body_of(row)
            if row is not None and row.status in ("pending", "uncertain"):
                raise Stop("uncertain", "Результат попереднього запиту невідомий. Звірте списання в кабінеті PartsBond")
            if row is not None and row.status == "refused":
                raise Stop("refused", "PartsBond відмовив у цьому запиті: " + CODES.get(row.vehicle.get("provider_code"), "невідомий код"))
            state = budget(db)
            if not state["api_enabled"]:
                raise Stop("disabled", "Платні запити PartsBond вимкнено або не налаштовано ключі")
            if state["available_credits"] < price:
                raise Stop("budget", f"Недостатньо внутрішнього бюджету: доступно {state['available_credits']} кредитів")
            if state["epc_daily_limit"] is not None and state["epc_requests_today"] >= state["epc_daily_limit"]:
                raise Stop("daily", "Вичерпано денний ліміт запитів каталогу")
            values = dict(status="pending", observed_at=now(), vehicle=dict(method=method, key=key, params=request_params(method, params), origin="api",
                                                                           credits=price, actor_id=self.actor, reserved_at=now().isoformat(),
                                                                           retry_of=row.id if row is not None else None))
            if row is None:
                db.add(Evidence(provider=PROVIDER, vin=self.vin, contract_version=version_of(key), source=RAW, missing=[], logo_field_available=False, **values))
            else:                                       # a released reservation: the person confirmed that nothing was charged
                row.status, row.observed_at = values["status"], values["observed_at"]
                row.vehicle = {**values["vehicle"], "history": [*row.vehicle.get("history", []), {k: row.vehicle.get(k) for k in ("released_at", "released_by", "reason", "provider_code")}]}
        self.spent += price
        status, code, raw = "uncertain", None, None
        try:
            raw = self._client().get(method, params)
            body = validate(raw)
            status = "saved"
        except Refused as error:
            code = error.code
            status = "refused" if code is not None else "uncertain"
        except PartsBondError:
            pass                                        # no answer: maybe charged, never repeated by itself
        with self.factory() as db, db.begin():
            _lock(db, "pb:" + key)
            row = raw_row(db, self.vin, key)
            if status == "saved":
                text = raw.decode("utf-8-sig")
                saved = raw_values(self.vin, method, params, text, origin="api", credits=price, actor=self.actor)
                row.vehicle = {**saved["vehicle"], "reserved_at": row.vehicle.get("reserved_at"), "history": row.vehicle.get("history", [])}
            else:
                row.vehicle = {**row.vehicle, "provider_code": code, "finished_at": now().isoformat()}
            row.status = status
        if status == "refused":
            raise Refused(code, f"PartsBond: {CODES.get(code, 'невідомий код ' + str(code))}")
        if status == "uncertain":
            raise Stop("uncertain", "PartsBond не відповів. Запит міг бути списаний; повторно не надсилаємо до звірки балансу")
        return body


# ---------------------------------------------------------------- job state

def job_row(db, vin):
    return db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == vin, Evidence.contract_version == JOB_VERSION))


def _set_job(db, vin, **changes):
    row = job_row(db, vin)
    state = {**(row.vehicle if row else {}), **changes, "updated_at": now().isoformat()}
    if row is None:
        db.add(Evidence(provider=PROVIDER, vin=vin, contract_version=JOB_VERSION, source=JOB, status=state.get("status", "queued"), vehicle=state,
                        missing=[], logo_field_available=False))
    else:
        row.vehicle, row.status, row.observed_at = state, state.get("status", row.status), now()
    db.flush()
    return state


def _write_job(factory, vin, **changes):
    with factory() as db, db.begin():
        return _set_job(db, vin, **changes)


def stale(state):
    if state.get("status") not in ("queued", "running", "building"):
        return False
    updated = datetime.fromisoformat(state["updated_at"]) if state.get("updated_at") else None
    return updated is None or now() - _aware(updated) > STALE


def uncertain(db, vin):
    """Requests whose answer is not known. A pending reservation of a process that is gone counts too."""
    rows = list(db.scalars(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == vin, Evidence.source == RAW,
                                                  Evidence.status.in_(("pending", "uncertain")))))
    job = job_row(db, vin)
    live = job is not None and not stale(job.vehicle) and job.vehicle.get("status") in ("running", "queued")
    return [r for r in rows if r.status == "uncertain" or not live]


# ---------------------------------------------------------------- package

def mapping(db):
    """(rules, options, node rules, names) from the private mapping row; empty rules when it was never imported."""
    from app.partsbond.master import Rules, read_rows

    row = db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == CONFIG_VIN, Evidence.contract_version == MAPPING_VERSION))
    files = {k: _plain(v) for k, v in (row.vehicle.get("files") or {}).items()} if row else {}
    text = lambda name: files.get(name, "")
    rules = Rules(text("names.tsv"), text("offer_rules.tsv"))
    options = [dict(code=c, group=g, present=p == "+", name=n) for c, g, p, n in read_rows(text("equipment.tsv"), "|", 4)]
    facts = {c: (k, label, value) for c, k, label, value in read_rows(text("option_facts.tsv"), "|", 4)}
    options = [{**o, "fact": facts.get(o["code"])} for o in options]
    node_rules = [tuple(line.rsplit("|", 2)) for line in text("node_conflicts.tsv").splitlines() if line.strip() and not line.startswith("#")]
    pairs = lambda name: dict(line.replace(" (уточнити)", "").split("|", 1) for line in text(name).splitlines() if "|" in line)
    return rules, options, node_rules, dict(terms=pairs("terms.tsv"), nodes=pairs("nodes.tsv")), bool(row)


def reviewed(db, vin):
    row = db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == vin, Evidence.contract_version == SETTINGS_VERSION))
    return json.loads(_plain(row.vehicle["settings"])) if row else None


def automatic_settings(vin, identity):
    """Settings of a VIN nobody has reviewed: the chosen modification, nothing else. A function the Master has no type for is
    kept in the saved catalogue and left out of the plan until an administrator decides about it."""
    return dict(vin=vin, received=date.today().isoformat(), identity=identity, report={}, card={}, facts={}, words={}, values={}, functions={},
                other_equipment=[], unreviewed=dict(action="skip", reason="функція без типу в Master, чекає рішення"))


def package_identity(candidate):
    return dict(kind=candidate["kind"], manufacturer_id=int(candidate["manufacturer_id"]), model_id=int(candidate["model_id"]),
                source_modification_id=int(candidate["source_modification_id"]), manufacturer=str(candidate["manufacturer"])[:200],
                model=str(candidate["model"])[:200], name=str(candidate.get("modification") or candidate.get("name") or candidate["model"])[:200])


def evidence_of(settings, rules, codes):
    from app.partsbond.master import Evidence as OemEvidence

    found = OemEvidence()
    data = settings.get("evidence")
    if data:
        for item in data.get("types", ()):
            if item["oem"] in codes:
                found.add_type(item["oem"], item["type_id"], item["source"])
        found.add_offers(data.get("offers", ()), rules, manufacturer=data["manufacturer"], model=data["model"], codes=codes)
    return found


def build_package(db, vin, identity, *, allow_partial=False):
    """Normalise the saved answers, form the vehicle package and keep both in the shared catalogue. No request is sent."""
    from app.partsbond import catalogue as pcat
    from app.services import vehicle_source, vehicle_source_partsbond as vsp

    rules, options, node_rules, names, mapped = mapping(db)
    if not mapped:
        raise Stop("mapping", "Правила зіставлення PartsBond не імпортовано")
    settings = reviewed(db, vin)
    if settings is None or settings["identity"]["source_modification_id"] != identity["source_modification_id"]:
        settings = automatic_settings(vin, identity)
    store = Store(db, vin)
    codes = set()
    for body in store.bodies("part"):
        codes.update(str(r.get("pid") or "").strip() for g in body["data"]["part_detail"] for r in g)
    old = vehicle_source.find(db, vin)
    image = old.get("image") if old else None          # a render reviewed earlier for this VIN stays with it
    if image is None:                                   # otherwise the picture of the saved VIN answer; optional
        from app.services import vehicle_images

        sha = vehicle_images.capture(db, vin)
        kept = vehicle_images.blob(db, sha) if sha else None
        if kept is not None:
            image = dict(webp=kept.vehicle["webp"], sha256=sha, kind="factory_render", licence="owner_decision_2026_12_05")
    data = pcat.build(store, vin=vin, rules=rules, evidence=evidence_of(settings, rules, codes - {""}), options=options, node_rules=node_rules, names=names)
    stats = data["stats"]["tree"]
    if not stats["leaves"] or not stats["loaded"]:
        raise Stop("incomplete", "Немає жодного завантаженого вузла каталогу")
    if not stats["complete"] and not allow_partial:
        raise Stop("incomplete", f"Каталог завантажено не повністю: {stats['loaded']}/{stats['leaves']} вузлів")
    package, left = vsp.build(data, settings)
    if image:
        package["image"] = image
    package["epc"] = dict(complete=stats["complete"], leaves=stats["leaves"], loaded=stats["loaded"], rows=data["stats"]["rows"], oem=data["stats"]["oem"],
                          reviewed=settings.get("unreviewed") is None)
    body = vehicle_source.pack(package)
    saved = vehicle_source.store(db, body)
    summary = dict(sha256=saved.vehicle["sha256"], parts=len(package["parts"]), oem=len({c for p in package["parts"] for c in p["oem"]}), left_out=left,
                   tree=stats, rows=data["stats"]["rows"], catalogue_oem=data["stats"]["oem"], diagrams=data["stats"]["diagrams"], plan=data["stats"]["plan"])
    text = json.dumps(dict(tree=data["tree"], rows=data["rows"], diagrams=data["diagrams"], plan=data["plan"], stats=data["stats"], vehicle=data["vehicle"]),
                      ensure_ascii=False, sort_keys=True, default=sorted)
    row = db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == vin, Evidence.contract_version == CATALOGUE_VERSION))
    value = dict(sha256=hashlib.sha256(text.encode()).hexdigest(), body=_gz(text), stats=data["stats"], package=summary, built_at=now().isoformat())
    if row is None:
        db.add(Evidence(provider=PROVIDER, vin=vin, contract_version=CATALOGUE_VERSION, source=CATALOGUE, status="built", vehicle=value, missing=[],
                        logo_field_available=False))
    else:
        row.vehicle, row.observed_at = value, now()
    db.flush()
    return summary


# ---------------------------------------------------------------- the walk

def walk(factory, vin, buyer, progress, *, saved_only=False):
    """Fetch what is missing in the provider's order. Every answer is committed at once, so a stopped walk continues from the first missing one."""
    from app.partsbond import tree as ptree, vehicle

    def get(method, params, saved=None):
        if saved is None or cache_key(method, params) in saved:
            with factory() as db:
                found = Store(db, vin).get(method, params)
            if found is not None:
                return found, False
        if buyer is None and saved_only and method in ("structure", "part"):
            return None, False                      # forming from saved answers only: the missing branch stays unloaded
        if buyer is None:
            raise Stop("paid_forbidden", "Каталогу цього VIN ще немає в базі CarPot. Отримати його може лише власник платного доступу")
        return buyer.buy(method, params), True

    answer, _ = get("vin", {"vin": vin})
    car = vehicle.normalize(answer)
    progress(stage="tree")
    identity = dict(mcid=car["mcid"], brand=car["brand"], vin=vin)
    groups, _ = get("group", dict(mcid=car["mcid"], brandCode=car["brand"], vin=vin))
    queue = [dict(brandCode=car["brand"], mcid=car["mcid"], vin=vin, num=str(g["num"])) for g in groups["data"]]
    leaves, done = [], 0
    while queue:
        request = queue.pop(0)
        try:
            saved, _ = get("structure", request)
        except Refused as error:
            if error.stops_batch:
                raise
            continue                                # an answered refusal of one branch: that branch stays unloaded
        if saved is None:
            continue
        done += 1
        progress(stage="tree", structures=done)
        for row in saved["data"]:
            if row.get("has_child") == 1:
                queue.append(ptree.child_request(row, **identity))
            else:
                leaves.append(dict(brandCode=car["brand"], mcid=car["mcid"], vin=vin, num=str(row["num"]), mid=str(row["mid"]), subgroup=str(row["subgroup"])))
    leaves = list({cache_key("part", p): p for p in leaves}.values())
    with factory() as db:
        have = Store(db, vin).keys()
    loaded = sum(cache_key("part", p) in have for p in leaves)
    progress(stage="parts", total=len(leaves), loaded=loaded)
    refused = 0
    for params in leaves:
        if cache_key("part", params) in have:
            continue
        try:
            loaded += get("part", params, have)[0] is not None
        except Refused as error:
            if error.stops_batch:
                raise
            refused += 1
        progress(stage="parts", total=len(leaves), loaded=loaded, refused=refused)
    return dict(total=len(leaves), loaded=loaded, refused=refused)


def run(vin, identity, actor, *, paid, max_credits=0, allow_partial=False, session_factory=None, client_factory=Client):
    """One walk of one VIN, then the package. Called in a background thread; every state change is committed."""
    from app.db import engine as make_engine

    engine = None
    if session_factory is None:
        engine = make_engine()
        session_factory = lambda: Session(engine, expire_on_commit=False)
    # forming from what is saved (allow_partial) never buys, whoever asks
    buyer = Buyer(session_factory, vin, actor, client_factory=client_factory, max_credits=max_credits) if paid and not allow_partial else None

    def progress(**changes):
        _write_job(session_factory, vin, status="running", **changes)

    try:
        result = walk(session_factory, vin, buyer, progress, saved_only=allow_partial)
        if identity is None:                        # prefetch of a list of VINs: the answers are saved, no vehicle and no package
            _write_job(session_factory, vin, status="fetched", stage="ready", reason=None, message=None, spent=buyer.spent if buyer else 0, **result)
            return
        _write_job(session_factory, vin, status="building", stage="oem", **result)
        with session_factory() as db, db.begin():
            summary = build_package(db, vin, identity, allow_partial=allow_partial)
        _write_job(session_factory, vin, status="ready", stage="ready", package=summary, reason=None, message=None,
                   spent=buyer.spent if buyer else 0)
    except Stop as stop:
        _write_job(session_factory, vin, status="stopped", reason=stop.reason, message=str(stop), spent=buyer.spent if buyer else 0)
    except Refused as error:
        _write_job(session_factory, vin, status="stopped", reason="refused", message=str(error), spent=buyer.spent if buyer else 0)
    except PartsBondError as error:                 # a saved answer that cannot be read: nothing is bought instead of it
        _write_job(session_factory, vin, status="failed", reason="invalid_answer", message=str(error), spent=buyer.spent if buyer else 0)
    except Exception as error:                      # the walk must leave a readable state; the details stay in the log
        log.exception("PartsBond EPC walk failed")
        _write_job(session_factory, vin, status="failed", reason="error", message="Внутрішня помилка обробки каталогу: " + type(error).__name__,
                   spent=buyer.spent if buyer else 0)
    finally:
        if buyer:
            buyer.close()
        if engine is not None:
            engine.dispose()


# ---------------------------------------------------------------- the routes call these

def view(db, who, vin):
    """What the person sees before and while the catalogue is fetched."""
    from app.services import vehicle_source

    vin = vin_value(vin)
    state = (job_row(db, vin).vehicle if job_row(db, vin) else None) or {}
    if stale(state):
        state = {**state, "status": "interrupted", "message": "Обробку перервано. Уже отримані дані збережено; продовжіть з місця зупинки"}
    package = vehicle_source.find(db, vin)
    running = state.get("status") in ("queued", "running", "building")
    try:
        # while a walk runs its own counters are current; the tree is read again only when nothing moves it
        found = survey(Store(db, vin), vin) if not running else None
    except PartsBondError:
        found = None
    if found is None:
        found = dict(vin_saved=bool(state), groups_saved=bool(state), tree_complete=state.get("stage") == "parts", leaves_total=state.get("total") or 0,
                     leaves_loaded=state.get("loaded") or 0, structures_saved=state.get("structures") or 0, missing=[])
    cost = estimate(found)
    allowed = paid_allowed(who)
    open_requests = uncertain(db, vin)
    # a package made before this module states no completeness: the saved answers tell it
    epc = (package or {}).get("epc") or (dict(complete=found["tree_complete"] and found["leaves_total"] > 0 and found["leaves_loaded"] == found["leaves_total"],
                                              leaves=found["leaves_total"] or None, loaded=found["leaves_loaded"]) if package and found["vin_saved"] else {})
    out = dict(vin=vin, paid_allowed=allowed, job={k: v for k, v in state.items() if k not in ("actor_id", "workspace_id")} or None,
               saved=dict(vin=found["vin_saved"], tree=found["tree_complete"], structures=found["structures_saved"], nodes_total=found["leaves_total"],
                          nodes_loaded=found["leaves_loaded"], complete=found["tree_complete"] and found["leaves_total"] > 0 and found["leaves_loaded"] == found["leaves_total"]),
               package=dict(sha256=package["sha256"], identity=package["identities"][0], parts=len(package["parts"]), complete=epc.get("complete"),
                            nodes_total=epc.get("leaves"), nodes_loaded=epc.get("loaded")) if package else None,
               uncertain=len(open_requests), estimate=cost if found["missing"] or not found["vin_saved"] else dict(credits=0, exact=True, requests=0))
    if allowed:
        from app.services import vin_management as vm

        out["budget"] = budget(db)
        attempt = vm.latest_attempt(db, vin)
        if attempt is not None and not found["vin_saved"]:
            code = attempt.vehicle.get("provider_code")
            out["vin_attempt"] = dict(status=attempt.status, provider_code=code, provider_message=CODES.get(code) if code is not None else None,
                                      can_release=vm.can_release(attempt), can_retry=attempt.status == "released")
    return out


_threads = {}


def start(db, who, vin, candidate, *, max_credits=0, allow_partial=False, client_factory=Client, background=True, session_factory=None):
    """Fetch what is missing (paid accounts only) and form the package of the chosen modification."""
    from app.services import vehicle_source

    vin = vin_value(vin)
    identity = package_identity(candidate)
    paid = paid_allowed(who)
    _lock(db, "pb-job:" + vin)
    state = (job_row(db, vin).vehicle if job_row(db, vin) else None) or {}
    if state.get("status") in ("queued", "running", "building") and not stale(state):
        return view(db, who, vin)
    package = vehicle_source.find(db, vin)
    if package and package["identities"][0]["source_modification_id"] != identity["source_modification_id"]:
        raise HTTPException(409, "Заводський каталог цього VIN уже прив’язано до іншої модифікації. Оберіть її або додайте автомобіль без нього")
    if uncertain(db, vin) and paid:
        raise HTTPException(409, "Є запит PartsBond з невідомим результатом. Звірте списання й підтвердьте продовження")
    found = survey(Store(db, vin), vin)
    complete = found["tree_complete"] and found["leaves_total"] > 0 and found["leaves_loaded"] == found["leaves_total"]
    if not paid and not complete and not (allow_partial and found["leaves_loaded"]):
        raise HTTPException(403, "Каталогу цього VIN ще немає в базі CarPot. Його отримує власник платного доступу")
    if not paid:
        max_credits = 0
    if type(max_credits) is not int or max_credits < 0 or max_credits > 5000:
        raise HTTPException(422, "Некоректна погоджена сума")
    # written under the lock of this VIN: a second request sees the queued walk and only reads its progress
    _set_job(db, vin, status="queued", stage="tree", identity=identity, actor_id=str(who.actor_id), workspace_id=str(who.workspace_account_id),
             max_credits=max_credits, started_at=now().isoformat(), reason=None, message=None, total=found["leaves_total"] or None,
             loaded=found["leaves_loaded"], refused=0, structures=found["structures_saved"], spent=0)
    db.commit()
    args = (vin, identity, str(who.actor_id))
    kwargs = dict(paid=paid, max_credits=max_credits, allow_partial=allow_partial, client_factory=client_factory, session_factory=session_factory)
    if background:
        thread = threading.Thread(target=run, args=args, kwargs=kwargs, name="partsbond-epc-" + vin, daemon=True)
        _threads[vin] = thread
        thread.start()
    else:
        run(*args, **kwargs)
    return view(db, who, vin)


def reconcile(db, who, vin, *, charged, reason):
    """A person compared the provider's balance: release the reservations of unanswered requests so they may be sent again.

    The VIN answer itself (80 credits) goes through the CRM release of ``vin_management``: only a refused or uncertain attempt
    without a successful answer, only when nothing was charged. A charged attempt stays as it is."""
    from app.services import vin_management as vm

    if not paid_allowed(who):
        raise HTTPException(403, "Доступно лише власнику платного доступу")
    vin = vin_value(vin)
    if not reason or len(reason.strip()) < 3:
        raise HTTPException(422, "Вкажіть результат звірки балансу")
    attempt = vm.latest_attempt(db, vin)
    released_vin = None
    if attempt is not None and vm.can_release(attempt):
        if charged:
            raise HTTPException(409, "Списаний запит VIN без даних не повертається. Повторний запит буде новою оплатою; зверніться до PartsBond")
        released_vin = vm.release(db, vin, attempt.id, str(who.actor_id), "Warehouse: " + reason.strip())["attempt_id"]
    _lock(db, "vinbase-budget-v1")
    rows = uncertain(db, vin)
    for row in rows:
        row.vehicle = {**row.vehicle, "released_at": now().isoformat(), "released_by": str(who.actor_id), "reason": reason.strip(), "charged": bool(charged),
                       "credits": row.vehicle.get("credits", 0) if charged else 0, "prior_status": row.status}
        # charged: the credits stay spent in the budget; the request may still be sent again, it is a new purchase
        row.status = "released"
    db.flush()
    return dict(released=len(rows), released_vin_attempt=released_vin, view=view(db, who, vin))


# ---------------------------------------------------------------- import of answers saved before this module existed

def import_archive(db, root, vin):
    """Answers of the offline pilot store (``raw/<kind>/<key>.json``): each one is checked against its own request."""
    from pathlib import Path

    saved = skipped = 0
    for path in sorted(Path(root, "raw").glob("*/*.json")):
        envelope = json.loads(path.read_bytes())
        method, params, text = envelope["method"], envelope["params"], envelope["body"]
        if method not in ("vin", "group", "structure", "part"):
            continue
        if cache_key(method, params) != path.stem or hashlib.sha256(text.encode()).hexdigest() != envelope["sha256"]:
            raise PartsBondError(f"Файл {path.name} не відповідає своєму запиту")
        if (params.get("vin") or "") != vin:
            continue
        validate(text.encode())
        values = raw_values(vin, method, params, text, origin="pilot_archive", saved_at=datetime.fromtimestamp(envelope["saved_at"], timezone.utc).isoformat())
        if raw_row(db, vin, values["vehicle"]["key"]) is not None:
            skipped += 1
            continue
        try:
            with db.begin_nested():
                db.add(Evidence(**values))
            saved += 1
        except IntegrityError:
            skipped += 1
    db.flush()
    return dict(saved=saved, already_saved=skipped)


def import_mapping(db, folder):
    from pathlib import Path

    files = {p.name: _gz(p.read_text("utf-8-sig")) for p in sorted(Path(folder).glob("*.tsv"))}
    row = db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == CONFIG_VIN, Evidence.contract_version == MAPPING_VERSION))
    value = dict(files=files, sha256=hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(), imported_at=now().isoformat())
    if row is None:
        db.add(Evidence(provider=PROVIDER, vin=CONFIG_VIN, contract_version=MAPPING_VERSION, source=MAPPING, status="configured", vehicle=value, missing=[],
                        logo_field_available=False))
    else:
        row.vehicle = value
    db.flush()
    return dict(files=sorted(files), sha256=value["sha256"])


def import_settings(db, vin, settings, evidence=None):
    if settings["vin"] != vin:
        raise PartsBondError("Налаштування належать іншому VIN")
    if evidence:
        settings = {**settings, "evidence": evidence}
    row = db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == vin, Evidence.contract_version == SETTINGS_VERSION))
    value = dict(settings=_gz(json.dumps(settings, ensure_ascii=False, sort_keys=True)), imported_at=now().isoformat())
    if row is None:
        db.add(Evidence(provider=PROVIDER, vin=vin, contract_version=SETTINGS_VERSION, source=SETTINGS, status="reviewed", vehicle=value, missing=[],
                        logo_field_available=False))
    else:
        row.vehicle = value
    db.flush()
    return dict(functions=len(settings.get("functions", {})), evidence=bool(evidence))


def global_stats(db):
    """The shared VIN cache in numbers, for the owner's report."""
    rows = db.execute(select(Evidence.vin, Evidence.source, Evidence.status, Evidence.vehicle["method"].as_string(), Evidence.vehicle["origin"].as_string())
                      .where(Evidence.provider == PROVIDER, Evidence.source.in_((RAW, "vehicle_source", "crm_partsbond_api", "crm_json_import"))))
    out = dict(vins_with_report=set(), vins_with_package=set(), vins_with_epc=set(), raw_answers=0, by_method={}, by_origin={})
    for vin, source, status, method, origin in rows:
        if source == RAW and status == "saved":
            out["raw_answers"] += 1
            out["vins_with_epc"].add(vin)
            out["by_method"][method] = out["by_method"].get(method, 0) + 1
            out["by_origin"][origin] = out["by_origin"].get(origin, 0) + 1
        elif source == "vehicle_source":
            out["vins_with_package"].add(vin)
        elif source in ("crm_partsbond_api", "crm_json_import"):
            out["vins_with_report"].add(vin)
    return {k: sorted(v) if isinstance(v, set) else v for k, v in out.items()}


def estimate_list(db, vins):
    """Read only: what each VIN of a list already has in the shared catalogue and what the rest would cost by tariff."""
    from app.services import vehicle_source, vin_management as vm

    out, total = [], 0
    for vin in vins:
        vin = vin_value(vin)
        found = survey(Store(db, vin), vin)
        cost = estimate(found)
        attempt = vm.latest_attempt(db, vin)
        blocked = not found["vin_saved"] and attempt is not None and attempt.status != "released"
        out.append(dict(vin=vin, vin_saved=found["vin_saved"], nodes=f"{found['leaves_loaded']}/{found['leaves_total']}" if found["leaves_total"] else None,
                        package=bool(vehicle_source.find(db, vin)), blocked_attempt=attempt.status if blocked else None, credits=cost["credits"],
                        exact=cost["exact"]))
        total += cost["credits"]
    return dict(vins=out, credits=total, note="за тарифом: VIN 80, кожен запит каталогу 1; невідоме дерево оцінено як типове")


if __name__ == "__main__":
    # python -m app.services.partsbond_epc import ROOT VIN [SETTINGS.json [EVIDENCE.json]]
    # python -m app.services.partsbond_epc survey - VIN                                   (read only)
    # python -m app.services.partsbond_epc estimate FILE_WITH_VINS                       (read only)
    # python -m app.services.partsbond_epc fetch VIN MAX_CREDITS ACTOR_ID                 (paid: only with an agreed budget)
    import sys

    from app.db import engine as make_engine

    command = sys.argv[1]
    if command == "estimate":
        with Session(make_engine()) as session:
            first = lambda line: line.split(",")[0].strip().strip('"')
            vins = [first(line) for line in open(sys.argv[2], encoding="utf-8-sig") if VIN_RE.fullmatch(first(line))]
            print(json.dumps(estimate_list(session, vins), ensure_ascii=False, indent=1))
        sys.exit(0)
    if command == "fetch":
        vin, max_credits, actor = vin_value(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
        run(vin, None, actor, paid=True, max_credits=max_credits)
        with Session(make_engine()) as session:
            print(json.dumps(job_row(session, vin).vehicle, ensure_ascii=False, indent=1))
        sys.exit(0)
    root, vin = sys.argv[2:4]
    with Session(make_engine()) as session, session.begin():
        if command == "import":
            print(import_archive(session, root, vin))
            print(import_mapping(session, os.path.join(root, "mapping")))
            if len(sys.argv) > 4:
                evidence = json.loads(open(sys.argv[5], encoding="utf-8").read()) if len(sys.argv) > 5 else None
                print(import_settings(session, vin, json.loads(open(sys.argv[4], encoding="utf-8").read()), evidence))
        elif command == "survey":
            found = survey(Store(session, vin), vin)
            print({k: v for k, v in found.items() if k not in ("missing", "car")}, estimate(found))
