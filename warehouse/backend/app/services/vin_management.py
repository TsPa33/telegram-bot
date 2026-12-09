"""Owner-only CRM VIN enrichment. No catalogue purchase, no donor writes.
Versioned evidence rows separate each spend reservation from a successful report.
A committed reservation survives a timeout, worker crash, or failed outer CRM transaction.
"""
import json
import os
import re
from datetime import datetime, timezone
from copy import deepcopy
from fastapi import HTTPException
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session
from app.db import engine
from app.models.vin_evidence import VinEvidenceSnapshot as Evidence
from app.partsbond import PartsBondError
from app.partsbond.transport import Client, validate, Refused, credentials, CODES
from app.partsbond.vehicle import normalize
from app.services.vin_fields import IMPORTANT, PRIMARY_KEYS
from app.services.vin_normalize import ukrainian, validate_consistency
from app.services.plan_parts_vin import _lock

PROVIDER = "partsbond"
REPORT = "crm-vin-v1"
ATTEMPT = "crm-attempt-v1"
ATTEMPT_PREFIX = "crm-attempt-v2-"
CONFIG = "crm-settings-v1"
ACCESS = "crm-access-v1"       # Warehouse accounts allowed to buy, managed by the platform owner in the CRM
CONFIG_VIN = "00000000000000000"
COST = 80
LABEL = "PartsBond"
ACTIONS = {"vinbase.list", "vinbase.read", "vinbase.import", "vinbase.decode", "vinbase.reprocess", "vinbase.release", "vinbase.retry", "vinbase.configure", "vinbase.access"}
READS = {"vinbase.list", "vinbase.read"}
SECRET_KEYS = {"token", "open_id", "secret", "secret_key", "api_key", "apikey", "authorization", "password", "access_token", "refresh_token"}

def vin_value(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", value.strip().upper()):
        raise HTTPException(422, "VIN має складатися з 17 символів без I, O, Q")
    return value.strip().upper()

def scrub(value):
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if k.casefold() in SECRET_KEYS else scrub(v)) for k,v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"(?i)((?:token|open_id|secret_key|api_key|password)=)[^&\s]+", r"\1[REDACTED]", value)
    return value

def string(value):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    value = str(value).strip()
    return value if value.casefold() not in {"", "none", "null", "no signification", "unknown", "[redacted]"} else ""

def prepare(vin, body):
    try:
        body = validate(json.dumps(body, ensure_ascii=False, allow_nan=False))
        if not isinstance(body.get("data"), dict) or body["data"].get("vin") != vin:
            raise ValueError("VIN mismatch")
        body = scrub(body)
        car = normalize(body)
    except (PartsBondError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        raise HTTPException(422, "Некоректна або неповна відповідь PartsBond для цього VIN") from None
    facts = {f["key"]: f for f in car["facts"]}
    data = body["data"]
    standard = body.get("standard") or {}
    if not isinstance(standard, dict): standard = {}
    extra = data.get("new_maindata") or {}
    main = data.get("maindata") or {}
    if not isinstance(extra, dict): extra = {}
    if not isinstance(main, dict): main = {}
    def raw(key): return facts.get(key, {}).get("raw", "")
    vehicle = {}
    def put(key, value):
        value = string(value)
        if value and len(value) <= 160:
            vehicle[key] = ukrainian(key, value)
    for k, v in {"manufacturer":"manufacturer", "model":"model", "year":"model_year", "engine_code":"engine_code", "fuel_type":"fuel", "transmission":"transmission", "transmission_code":"transmission_code", "drive_type":"drive", "trim":"trim", "market":"market"}.items():
        put(k, raw(v))
    # The vendor's opaque type code is not a CarPot generation or Oracle ID.
    if not vehicle.get("manufacturer") or not vehicle.get("model"):
        raise HTTPException(422, "У відповіді відсутні марка або модель")
    if not re.fullmatch(r"(?:19|20)\d{2}", vehicle.get("year", "")):
        vehicle.pop("year", None)
    size = re.fullmatch(r"(\d{1,2}(?:[.,]\d{1,3})?)\s*(?:[TLlл])?", raw("displacement"))
    if size: put("engine_displacement_l", size[1].replace(",", "."))
    # Prefer explicit numeric units, never infer horsepower or drive from trim.
    for key, val in {"body_class":standard.get("body_type"), "doors":standard.get("doors"), "engine_power_kw":standard.get("engine_power_kw"), "engine_power_hp":standard.get("engine_power_hp"), "transmission_speeds":standard.get("transmission_speeds"), "engine":standard.get("engine_description")}.items():
        put(key, val)
    # All provider fields remain in the protected raw report; only allowlisted fields enter client intake.
    details = [{"label": f["label"], "value": f["value"], "original": f["raw"], "source": f["source"]} for f in car["facts"]]
    for section in ("maindata", "new_maindata", "subdata"):
        rows = data.get(section)
        if isinstance(rows, dict):
            labels = {"Engine part number":"OEM двигуна", "Transmission part number":"OEM КПП", "Steering gear part number":"OEM рульового механізму", "Production Week":"Тиждень виробництва", "Body color code":"Код фарби", "Body color":"Колір кузова", "Sales version":"Комплектація", "Transmission":"Код КПП", "engine":"Код двигуна", "Partner Group":"Ринок"}
            details.extend({"label": labels.get(k, str(k)), "code": str(k), "value": string(v), "original": string(v), "source": section} for k,v in rows.items() if string(v) and k.casefold() not in SECRET_KEYS)
    return {"raw": body, "vehicle": vehicle, "details": details}

def row(db, vin, version=REPORT):
    return db.scalar(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == vin, Evidence.contract_version == version))

def attempt_filter():
    return or_(Evidence.contract_version == ATTEMPT, Evidence.contract_version.startswith(ATTEMPT_PREFIX, autoescape=True))


def attempts(db, vin):
    return list(db.scalars(select(Evidence).where(Evidence.provider == PROVIDER, Evidence.vin == vin, attempt_filter()).order_by(Evidence.contract_version.desc())))


def latest_attempt(db, vin):
    items = attempts(db, vin)
    return items[0] if items else None


def successful_raw(item):
    raw = item.vehicle.get("raw_response") if item else None
    return isinstance(raw, dict) and str(raw.get("code")) == "1"


def can_release(item):
    return bool(item and item.status in {"refused", "uncertain"} and not successful_raw(item))


def describe_attempt(item):
    v = item.vehicle
    code = v.get("provider_code")
    return {"attempt_id": item.id, "provider_code": code, "provider_message": CODES.get(code, "Невідомий код провайдера") if code is not None else None,
            "reserved_credits": 0 if item.status == "released" else v.get("reserved_credits", COST),
            "original_reserved_credits": v.get("reserved_credits", COST), "can_release": can_release(item),
            "released_at": v.get("released_at"), "released_by": v.get("released_by"), "release_reason": v.get("release_reason"),
            "prior_status": v.get("prior_status"), "actor_id": v.get("actor_id")}


def report(db, vin):
    item = row(db, vin)
    return item if item and item.status == "saved" else None

def observed(item):
    value = item.observed_at
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()

def view(item, *, details=False):
    if not item: return None
    value = item.vehicle
    result = dict(vin=item.vin, status=item.status, source=item.source, observed_at=observed(item),
                  has_raw=isinstance(value.get("raw_response"), dict), diagnostic=value.get("diagnostic"),
                  vehicle=value.get("vehicle", {}), characteristics=len(value.get("details", [])))
    if details: result["details"] = value.get("details", [])
    return result

def decoded(vin, item=None):
    vehicle = deepcopy(item.vehicle["vehicle"]) if item else {}
    missing = sorted(IMPORTANT - vehicle.keys())
    source = LABEL if item else "unavailable"
    issues = validate_consistency(vehicle)
    return dict(vin=vin, source=source, vehicle=vehicle, additional={}, diagnostics={},
                field_sources={k:source for k in vehicle}, available_fields=list(vehicle), conflicts={}, consistency_issues=issues,
                provider_contributions={source: sorted(vehicle)} if item else {}, requires_review=True,
                observed_at=observed(item) if item else datetime.now(timezone.utc).isoformat(),
                live_data_received=bool(item), missing_fields=missing, provider_status={source:"saved"} if item else {},
                counts=dict(received_useful=len(vehicle), catalogue_useful=len(vehicle), undefined_important=len(missing),
                            undefined_supported=len(PRIMARY_KEYS-vehicle.keys()), conflicting=len(issues)),
                message="Перевірте збережені характеристики VIN." if item else "Збережених характеристик VIN немає. Оберіть автомобіль із каталогу.",
                cached=bool(item), plan_parts_identities=[])

def local_decode(db, who, vin):
    from app.services import vehicle_source, plan_parts_vin
    from app.services.crm_intake import _import_module
    package = vehicle_source.announce(db, vin)
    if package:
        return {**vehicle_source.vin_report(package), "plan_parts_identities":vehicle_source.directory_identities(package), "cache_source":"factory"}
    item = report(db, vin)
    if item:
        return {**decoded(vin, item), "cache_source":"partsbond"}
    module = _import_module()
    if module is not None:
        try: imported = module.lookup(db, who.workspace_account_id, vin)
        except module.ImportError: raise HTTPException(503, "Збережені характеристики VIN потребують перевірки") from None
        if imported:
            return {**imported["report"], "plan_parts_identities":(imported.get("plan") or {}).get("identities", []), "cached":True, "cache_source":"workspace_import"}
    identities = plan_parts_vin.cached_identities(db, vin, who.workspace_account_id)
    result = decoded(vin)
    result.update(plan_parts_identities=identities or [], cached=identities is not None, cache_source="saved_answer" if identities is not None else "not_saved")
    if identities and len({(r["manufacturer"], r["model"]) for r in identities}) == 1:
        for key in ("manufacturer", "model"):
            result["vehicle"][key] = identities[0][key]
            result["field_sources"][key] = "Plan.Parts"
        result.update(source="Plan.Parts", available_fields=list(result["vehicle"]), live_data_received=True,
                      missing_fields=sorted(IMPORTANT-result["vehicle"].keys()), message="Збережені ідентифікатори Plan.Parts. Уточніть характеристики.")
        result["counts"].update(received_useful=2, catalogue_useful=2, undefined_important=len(result["missing_fields"]), undefined_supported=len(PRIMARY_KEYS-result["vehicle"].keys()))
    return result

def local_only():
    from app.config import is_staging
    return is_staging() or os.getenv("WAREHOUSE_VIN_LOCAL_ONLY", "").lower() == "true"

def limit(name):
    try: return max(0, int(os.getenv(name, "0")))
    except ValueError: return 0

def live_env():
    # Reuse the reviewed transport; separate explicit owner-only credentials/configuration.
    return {"PARTSBOND_LIVE":os.getenv("WAREHOUSE_VIN_PARTSBOND_LIVE", "false"),
            "PARTSBOND_OPEN_ID":os.getenv("WAREHOUSE_VIN_PARTSBOND_OPEN_ID", ""),
            "PARTSBOND_API_TOKEN":os.getenv("WAREHOUSE_VIN_PARTSBOND_API_TOKEN", ""),
            "PARTSBOND_SECRET_KEY":os.getenv("WAREHOUSE_VIN_PARTSBOND_SECRET_KEY", "")}

def settings(db):
    query = select(func.count()).select_from(Evidence).where(Evidence.provider==PROVIDER, attempt_filter())
    total = db.scalar(query) or 0
    released = db.scalar(query.where(Evidence.status=="released")) or 0
    midnight = datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
    daily = db.scalar(query.where(Evidence.observed_at>=midnight)) or 0
    config = row(db, CONFIG_VIN, CONFIG)
    budget, day_limit = limit("WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS"), limit("WAREHOUSE_VIN_PARTSBOND_DAILY_LIMIT")
    if config:
        budget, day_limit = config.vehicle["budget_credits"], config.vehicle["daily_limit"]
    try: credentials(live_env()); configured=True
    except PartsBondError: configured=False
    enabled = live_env()["PARTSBOND_LIVE"].lower()=="true" and configured
    # One budget for the VIN answers and the factory catalogue requests of the Warehouse (partsbond_epc).
    from app.services.partsbond_epc import spent as epc_spent
    epc = epc_spent(db)
    reserved = (total-released)*COST + epc
    switch = live_env()["PARTSBOND_LIVE"].lower()=="true"
    blocked = (None if enabled and budget >= reserved+COST and daily < day_limit else
               "Платні запити PartsBond вимкнено на сервері" if not switch else
               "Не налаштовано ключі PartsBond" if not configured else
               f"Недостатньо внутрішнього бюджету CarPot: доступно {max(0, budget-reserved)}, потрібно {COST} кредитів. Змініть бюджет у CRM" if budget < reserved+COST else
               f"Вичерпано денний ліміт VIN-запитів ({daily}/{day_limit}). Змініть ліміт у CRM")
    return dict(cost_credits=COST, budget_credits=budget, reserved_credits=reserved, epc_reserved_credits=epc, daily_limit=day_limit, daily_attempts=daily,
                available_credits=max(0, budget-reserved), released_attempts=released, released_credits=released*COST, total_attempts=total,
                live_enabled=blocked is None, blocked_reason=blocked, credentials_configured=configured,
                api_enabled=enabled, provider_balance=None, budget_source="crm" if config else "environment", budget_last_change=(config.vehicle.get("audit") or [None])[-1] if config else None,
                paid_accounts=access_accounts(db))


def env_accounts():
    out = set()
    for item in os.getenv("WAREHOUSE_VIN_PARTSBOND_ACCOUNTS", "").split(","):
        actor, _, workspace = item.strip().partition(":")
        if actor and workspace:
            out.add((actor.strip(), workspace.strip()))
    return out


def access_accounts(db):
    """[{actor_id, workspace_id, email, source}] allowed to buy in the Warehouse: Railway variable and CRM list together."""
    from app.models import Account
    config = row(db, CONFIG_VIN, ACCESS)
    listed = {(a["actor_id"], a["workspace_id"]): dict(a, source="crm") for a in (config.vehicle.get("accounts", []) if config else [])}
    for pair in env_accounts() - set(listed):
        account = db.get(Account, pair[0])
        listed[pair] = dict(actor_id=pair[0], workspace_id=pair[1], email=account.email if account else None, source="environment")
    return sorted(listed.values(), key=lambda a: (a.get("email") or "", a["actor_id"]))


def paid_pairs(db):
    return {(a["actor_id"], a["workspace_id"]) for a in access_accounts(db)}


def set_access(db, args, actor, reason):
    """Allow or stop paid PartsBond requests in the Warehouse for one account, found by its e-mail. Audited."""
    from app.models import Account
    if set(args) != {"email", "enabled"} or not isinstance(args["email"], str) or type(args["enabled"]) is not bool or not reason or len(reason.strip()) < 3:
        raise HTTPException(422, "Вкажіть e-mail акаунта, дію та причину")
    email = args["email"].strip().lower()
    account = db.scalar(select(Account).where(func.lower(Account.email) == email))
    if account is None or not account.is_active:
        raise HTTPException(404, "Активний акаунт із таким e-mail не знайдено")
    pair = dict(actor_id=account.id, workspace_id=account.workspace_account_id or account.id, email=account.email)
    if not args["enabled"] and (pair["actor_id"], pair["workspace_id"]) in env_accounts():
        raise HTTPException(409, "Доступ задано змінною сервера WAREHOUSE_VIN_PARTSBOND_ACCOUNTS; його вимикає адміністратор Railway")
    _lock(db, "vinbase-access-v1")
    config = row(db, CONFIG_VIN, ACCESS)
    accounts = [a for a in (config.vehicle.get("accounts", []) if config else []) if a["actor_id"] != account.id]
    if args["enabled"]:
        accounts.append({**pair, "added_at": datetime.now(timezone.utc).isoformat(), "added_by": actor})
    audit = {"actor_id": actor, "reason": reason.strip(), "at": datetime.now(timezone.utc).isoformat(), "email": account.email, "enabled": args["enabled"]}
    data = {"accounts": accounts, "audit": [*(config.vehicle.get("audit", []) if config else []), audit][-200:]}
    if config:
        config.vehicle = data
    else:
        db.add(Evidence(provider=PROVIDER, vin=CONFIG_VIN, contract_version=ACCESS, source="crm_access_config", status="configured", vehicle=data, missing=[],
                        logo_field_available=False))
    db.flush()
    return settings(db)


def configure(db, args, actor, reason):
    if set(args) != {"budget_credits", "daily_limit"} or not reason or len(reason.strip())<3:
        raise HTTPException(422,"Вкажіть бюджет, денний ліміт та причину")
    budget, daily = args["budget_credits"], args["daily_limit"]
    if type(budget) is not int or type(daily) is not int or not 0<=budget<=1000000 or not 0<=daily<=10000:
        raise HTTPException(422,"Некоректні ліміти")
    _lock(db,"vinbase-budget-v1")
    old = settings(db)
    config = row(db, CONFIG_VIN, CONFIG)
    audit = {"actor_id":actor,"reason":reason.strip(),"at":datetime.now(timezone.utc).isoformat(),"before":{"budget_credits":old["budget_credits"],"daily_limit":old["daily_limit"]},"after":{"budget_credits":budget,"daily_limit":daily}}
    data = {"budget_credits":budget,"daily_limit":daily,"audit":[*(config.vehicle.get("audit",[]) if config else []),audit]}
    if config: config.vehicle=data
    else: db.add(Evidence(provider=PROVIDER,vin=CONFIG_VIN,contract_version=CONFIG,source="crm_budget_config",status="configured",vehicle=data,missing=[],logo_field_available=False))
    db.flush()
    return settings(db)


def release(db, vin, attempt_id, actor, reason):
    if not isinstance(attempt_id,str) or not reason or len(reason.strip())<3:
        raise HTTPException(422,"Потрібна причина звірки балансу")
    _lock(db,"vinbase-budget-v1"); _lock(db,"vinbase:"+vin)
    item = next((a for a in attempts(db,vin) if a.id==attempt_id),None)
    if not item: raise HTTPException(404,"Спробу не знайдено")
    if item.status=="released": return {**view(item),**describe_attempt(item)}
    if not can_release(item): raise HTTPException(409,"Не можна повернути резерв активної, успішної спроби або відповіді з кодом 1. Обробіть збережені дані.")
    item.vehicle={**item.vehicle,"prior_status":item.status,"released_at":datetime.now(timezone.utc).isoformat(),"released_by":actor,"release_reason":reason.strip()}
    item.status="released"
    db.flush()
    return {**view(item),**describe_attempt(item)}

def save(db, vin, body, actor, source):
    prepared = prepare(vin, body)
    _lock(db,"vinbase:"+vin)
    old = report(db, vin)
    if old: return view(old, details=True)
    item = Evidence(provider=PROVIDER, vin=vin, contract_version=REPORT, source=source, status="saved",
                    vehicle={**prepared, "actor_id":actor}, missing=sorted(IMPORTANT-prepared["vehicle"].keys()), logo_field_available=False)
    db.add(item); db.flush()
    return view(item, details=True)

def paid(vin, actor, request_id, *, session_factory=None, client_factory=Client, retry_attempt_id=None, repeat=False):
    """``repeat``: the person pressed «Повторити запит» in the Warehouse. A refused or unanswered attempt is followed by a new
    paid attempt; the earlier reservation stays counted (it is never returned without a reconciliation in the CRM)."""
    from app.config import is_staging
    if not is_staging():
        raise HTTPException(403, "Платний VIN доступний лише на staging")
    factory = session_factory or (lambda: Session(engine(), expire_on_commit=False))
    # Serialize budget reservation across ALL VINs, not just same VIN. Commit before external request.
    with factory() as db, db.begin():
        _lock(db,"vinbase-budget-v1"); _lock(db,"vinbase:"+vin)
        old=report(db,vin)
        if old: return view(old,details=True)
        from app.services import vehicle_source
        package=vehicle_source.find(db,vin)
        if package: return dict(vin=vin,status="saved",source="factory",vehicle=package["report"],characteristics=len(package["report"]),observed_at=package["received"])
        previous=attempts(db,vin)
        if any(a.vehicle.get("request_id")==request_id for a in previous):
            raise HTTPException(409,"Цю спробу вже виконано")
        if previous:
            last=previous[0]
            if last.status=="pending":
                raise HTTPException(409,"Запит PartsBond уже виконується")
            if repeat and last.status in {"refused","uncertain","released"}:
                if successful_raw(last):
                    raise HTTPException(409,"Відповідь PartsBond уже отримано. Її буде оброблено без нової оплати")
                retry_attempt_id=last.id
            elif last.status!="released" or retry_attempt_id!=last.id:
                raise HTTPException(409,"Попередня спроба заблокована. Потрібна звірка списання та явне підтвердження повтору.")
        elif retry_attempt_id is not None:
            raise HTTPException(409,"Попередньої спроби немає")
        if len(previous)>=99999: raise HTTPException(409,"Вичерпано ліміт історії VIN")
        version = ATTEMPT if not previous else ATTEMPT_PREFIX+f"{len(previous):05d}"
        state = settings(db)
        if not state["live_enabled"]:
            raise HTTPException(409, state["blocked_reason"])
        db.add(Evidence(provider=PROVIDER,vin=vin,contract_version=version,source="crm_paid_reservation",status="pending",
                        vehicle={"actor_id":actor,"request_id":request_id,"reserved_credits":COST,"retry_of":retry_attempt_id},missing=[],logo_field_available=False))
    status="uncertain"; error_code=None; body=None; diagnostic="transport_error"
    try:
        client=client_factory(live_env())
        try:
            import httpx
            client.http.timeout=httpx.Timeout(30,connect=5)
            raw=client.get("vin",{"vin":vin})
            try:
                payload=json.loads(raw)
                if isinstance(payload,dict):
                    candidate=scrub(payload)
                    json.dumps(candidate,allow_nan=False)
                    body=candidate
            except (ValueError, UnicodeError, RecursionError):
                diagnostic="invalid_json"
        finally: client.http.close()
        # Commit the sanitized response BEFORE checking provider status or normalizing.
        if body is not None:
            with factory() as db, db.begin():
                _lock(db,"vinbase:"+vin)
                attempt=row(db,vin,version)
                attempt.vehicle={**attempt.vehicle,"raw_response":body,"diagnostic":"response_received"}
                attempt.status="response_received"
                if str(body.get("code"))=="1":
                    # The paid answer also enters the shared EPC store at once: the catalogue walk and every client use it
                    # even when the card fields cannot be normalised. It is never bought again.
                    from app.services import partsbond_epc
                    if partsbond_epc.raw_row(db, vin, partsbond_epc.cache_key("vin", {"vin": vin})) is None:
                        db.add(Evidence(**partsbond_epc.raw_values(vin, "vin", {"vin": vin}, json.dumps(body, ensure_ascii=False), origin="crm_paid_attempt")))
        body=validate(raw)
        diagnostic="normalization_failed"
        prepare(vin,body)
        status="success"; diagnostic=None
    except Refused as exc:
        error_code=exc.code; status="refused" if exc.code is not None else "uncertain"
        diagnostic="provider_refused" if exc.code is not None else "invalid_provider_response"
    except (PartsBondError, HTTPException, ValueError, TypeError, OSError, RecursionError):
        pass
    with factory() as db, db.begin():
        _lock(db,"vinbase:"+vin)
        attempt=row(db,vin,version)
        if attempt.status=="success" and report(db,vin):
            return view(report(db,vin),details=True)
        attempt.status=status
        attempt.vehicle={**attempt.vehicle,"provider_code":error_code,"diagnostic":diagnostic,"finished_at":datetime.now(timezone.utc).isoformat()}
        if status=="success": return save(db,vin,body,actor,"crm_partsbond_api")
    if error_code is not None:
        raise HTTPException(409,f"PartsBond: {CODES.get(error_code, 'невідомий код')} (код {error_code}). Звірте списання перед повтором.")
    if diagnostic=="normalization_failed":
        raise HTTPException(409,"Відповідь отримано. Нормалізація не вдалася; перевірте історію та повторіть обробку без оплати.")
    raise HTTPException(409,"Успішне розшифрування не підтверджено. Перевірте історію та баланс провайдера. Повторного запиту не буде.")


def reprocess(db, vin, actor):
    _lock(db,"vinbase:"+vin)
    old=report(db,vin)
    if old: return view(old,details=True)
    attempt=latest_attempt(db,vin)
    if not successful_raw(attempt) or attempt.status not in {"uncertain", "response_received"}:
        raise HTTPException(404,"Оригінальна відповідь не збережена. Імпортуйте JSON провайдера.")
    result=save(db,vin,attempt.vehicle["raw_response"],actor,"crm_partsbond_reprocess")
    attempt.status="success"
    attempt.vehicle={**attempt.vehicle,"diagnostic":None,"reprocessed_at":datetime.now(timezone.utc).isoformat()}
    return result

def operation(db, command):
    if command.role != "Owner" or command.workspace_id is not None:
        raise HTTPException(403,"Доступ лише власнику платформи")
    action,args=command.action,command.args
    if action=="vinbase.configure":
        return configure(db,args,str(command.actor_id),getattr(command,"reason",None))
    if action=="vinbase.access":
        return set_access(db,args,str(command.actor_id),getattr(command,"reason",None))
    if action=="vinbase.list":
        if set(args)-{"q","offset"}: raise HTTPException(422,"Некоректні параметри")
        q=args.get("q",""); offset=args.get("offset",0)
        if not isinstance(q,str) or len(q)>17 or not re.fullmatch(r"[A-Za-z0-9]*",q) or type(offset) is not int or not 0<=offset<=100000:
            raise HTTPException(422,"Некоректний пошук")
        query=select(Evidence).where(Evidence.provider==PROVIDER,or_(Evidence.contract_version==REPORT,attempt_filter()))
        if q: query=query.where(Evidence.vin.startswith(q.upper()))
        entries=list(db.scalars(query.order_by(Evidence.observed_at.desc(),Evidence.id).offset(offset).limit(51)))
        return {"settings":settings(db),"items":[{**view(r),**(describe_attempt(r) if r.contract_version!=REPORT else {"actor_id":r.vehicle.get("actor_id")})} for r in entries[:50]],"next_offset":offset+50 if len(entries)>50 else None}
    vin=vin_value(args.get("vin"))
    if action=="vinbase.read" and set(args)=={"vin"}:
        item=report(db,vin)
        if item: return view(item,details=True)
        from app.services import vehicle_source
        pkg=vehicle_source.find(db,vin)
        if pkg: return dict(vin=vin,status="saved",source="factory",vehicle=pkg["report"],characteristics=len(pkg["report"]),observed_at=pkg["received"])
        attempt=latest_attempt(db,vin)
        return {**view(attempt),**describe_attempt(attempt),"can_reprocess":successful_raw(attempt) and attempt.status in {"uncertain", "response_received"},"can_retry":attempt.status=="released"} if attempt else {"vin":vin,"status":"not_saved"}
    if action=="vinbase.release" and set(args)=={"vin","attempt_id","confirmed_no_charge"} and args["confirmed_no_charge"] is True:
        return release(db,vin,args["attempt_id"],str(command.actor_id),getattr(command,"reason",None))
    if action=="vinbase.retry" and set(args)=={"vin","attempt_id","confirmed"} and args["confirmed"] is True and isinstance(args["attempt_id"],str):
        return paid(vin,str(command.actor_id),str(command.request_id),retry_attempt_id=args["attempt_id"])
    if action=="vinbase.import" and set(args)=={"vin","body"}:
        return save(db,vin,args["body"],str(command.actor_id),"crm_json_import")
    if action=="vinbase.reprocess" and set(args)=={"vin"}:
        return reprocess(db,vin,str(command.actor_id))
    if action=="vinbase.decode" and set(args)=={"vin","confirmed"} and args["confirmed"] is True:
        return paid(vin,str(command.actor_id),str(command.request_id))
    raise HTTPException(422,"Некоректна VIN-операція")
