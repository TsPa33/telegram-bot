"""Owner-only CRM VIN enrichment. No catalogue purchase, no donor writes.
The two versioned evidence rows deliberately separate a spend reservation from a successful report.
A committed reservation survives a timeout, worker crash, or failed outer CRM transaction.
"""
import json
import os
import re
from datetime import datetime, timezone
from copy import deepcopy
from fastapi import HTTPException
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from app.db import engine
from app.models.vin_evidence import VinEvidenceSnapshot as Evidence
from app.partsbond import PartsBondError
from app.partsbond.transport import Client, validate, Refused, credentials
from app.partsbond.vehicle import normalize
from app.services.vin_fields import IMPORTANT, PRIMARY_KEYS
from app.services.vin_normalize import ukrainian, validate_consistency
from app.services.plan_parts_vin import _lock

PROVIDER = "partsbond"
REPORT = "crm-vin-v1"
ATTEMPT = "crm-attempt-v1"
COST = 80
LABEL = "PartsBond"
ACTIONS = {"vinbase.list", "vinbase.read", "vinbase.import", "vinbase.decode", "vinbase.reprocess"}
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
        return {**vehicle_source.vin_report(package), "plan_parts_identities":package["identities"], "cache_source":"factory"}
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
    total = db.scalar(select(func.count()).select_from(Evidence).where(Evidence.provider==PROVIDER, Evidence.contract_version==ATTEMPT)) or 0
    midnight = datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
    daily = db.scalar(select(func.count()).select_from(Evidence).where(Evidence.provider==PROVIDER, Evidence.contract_version==ATTEMPT, Evidence.observed_at>=midnight)) or 0
    budget, day_limit = limit("WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS"), limit("WAREHOUSE_VIN_PARTSBOND_DAILY_LIMIT")
    try: credentials(live_env()); configured=True
    except PartsBondError: configured=False
    enabled = live_env()["PARTSBOND_LIVE"].lower()=="true" and configured
    return dict(cost_credits=COST, budget_credits=budget, reserved_credits=total*COST, daily_limit=day_limit, daily_attempts=daily,
                live_enabled=enabled and budget >= (total+1)*COST and daily < day_limit, credentials_configured=configured, provider_balance=None)

def save(db, vin, body, actor, source):
    prepared = prepare(vin, body)
    _lock(db,"vinbase:"+vin)
    old = report(db, vin)
    if old: return view(old, details=True)
    item = Evidence(provider=PROVIDER, vin=vin, contract_version=REPORT, source=source, status="saved",
                    vehicle={**prepared, "actor_id":actor}, missing=sorted(IMPORTANT-prepared["vehicle"].keys()), logo_field_available=False)
    db.add(item); db.flush()
    return view(item, details=True)

def paid(vin, actor, request_id, *, session_factory=None, client_factory=Client):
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
        if row(db,vin,ATTEMPT):
            raise HTTPException(409,"Попередня спроба вже зарезервована. Автоматичного повтору немає; імпортуйте отриману відповідь після звірки.")
        if not settings(db)["live_enabled"]:
            raise HTTPException(409,"Платний API вимкнено, відсутні ключі або вичерпано бюджет")
        db.add(Evidence(provider=PROVIDER,vin=vin,contract_version=ATTEMPT,source="crm_paid_reservation",status="pending",
                        vehicle={"actor_id":actor,"request_id":request_id,"reserved_credits":COST},missing=[],logo_field_available=False))
    status="uncertain"; error_code=None; body=None; diagnostic="transport_error"
    try:
        client=client_factory(live_env())
        try:
            import httpx
            client.http.timeout=httpx.Timeout(15,connect=3)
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
                attempt=row(db,vin,ATTEMPT)
                attempt.vehicle={**attempt.vehicle,"raw_response":body,"diagnostic":"response_received"}
                attempt.status="response_received"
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
        attempt=row(db,vin,ATTEMPT)
        attempt.status=status
        attempt.vehicle={**attempt.vehicle,"provider_code":error_code,"diagnostic":diagnostic,"finished_at":datetime.now(timezone.utc).isoformat()}
        if status=="success": return save(db,vin,body,actor,"crm_partsbond_api")
    if error_code is not None:
        raise HTTPException(409,f"PartsBond відмовив (код {error_code}). Повторного платного запиту не буде.")
    if diagnostic=="normalization_failed":
        raise HTTPException(409,"Відповідь отримано. Нормалізація не вдалася; перевірте історію та повторіть обробку без оплати.")
    raise HTTPException(409,"Успішне розшифрування не підтверджено. Перевірте історію та баланс провайдера. Повторного запиту не буде.")


def reprocess(db, vin, actor):
    _lock(db,"vinbase:"+vin)
    old=report(db,vin)
    if old: return view(old,details=True)
    attempt=row(db,vin,ATTEMPT)
    if not attempt or not isinstance(attempt.vehicle.get("raw_response"),dict):
        raise HTTPException(404,"Оригінальна відповідь не збережена. Імпортуйте JSON провайдера.")
    result=save(db,vin,attempt.vehicle["raw_response"],actor,"crm_partsbond_reprocess")
    attempt.status="success"
    attempt.vehicle={**attempt.vehicle,"diagnostic":None,"reprocessed_at":datetime.now(timezone.utc).isoformat()}
    return result

def operation(db, command):
    if command.role != "Owner" or command.workspace_id is not None:
        raise HTTPException(403,"Доступ лише власнику платформи")
    action,args=command.action,command.args
    if action=="vinbase.list":
        if set(args)-{"q","offset"}: raise HTTPException(422,"Некоректні параметри")
        q=args.get("q",""); offset=args.get("offset",0)
        if not isinstance(q,str) or len(q)>17 or not re.fullmatch(r"[A-Za-z0-9]*",q) or type(offset) is not int or not 0<=offset<=100000:
            raise HTTPException(422,"Некоректний пошук")
        query=select(Evidence).where(Evidence.provider==PROVIDER,Evidence.contract_version.in_([REPORT,ATTEMPT]))
        if q: query=query.where(Evidence.vin.startswith(q.upper()))
        entries=list(db.scalars(query.order_by(Evidence.observed_at.desc(),Evidence.id).offset(offset).limit(51)))
        return {"settings":settings(db),"items":[{**view(r),"reserved_credits":r.vehicle.get("reserved_credits"),"provider_code":r.vehicle.get("provider_code"),"actor_id":r.vehicle.get("actor_id")} for r in entries[:50]],"next_offset":offset+50 if len(entries)>50 else None}
    vin=vin_value(args.get("vin"))
    if action=="vinbase.read" and set(args)=={"vin"}:
        item=report(db,vin)
        if item: return view(item,details=True)
        from app.services import vehicle_source
        pkg=vehicle_source.find(db,vin)
        if pkg: return dict(vin=vin,status="saved",source="factory",vehicle=pkg["report"],characteristics=len(pkg["report"]),observed_at=pkg["received"])
        attempt=row(db,vin,ATTEMPT)
        return {"vin":vin,"status":attempt.status if attempt else "not_saved", "has_raw":bool(attempt and isinstance(attempt.vehicle.get("raw_response"),dict)), "diagnostic":attempt.vehicle.get("diagnostic") if attempt else None}
    if action=="vinbase.import" and set(args)=={"vin","body"}:
        return save(db,vin,args["body"],str(command.actor_id),"crm_json_import")
    if action=="vinbase.reprocess" and set(args)=={"vin"}:
        return reprocess(db,vin,str(command.actor_id))
    if action=="vinbase.decode" and set(args)=={"vin","confirmed"} and args["confirmed"] is True:
        return paid(vin,str(command.actor_id),str(command.request_id))
    raise HTTPException(422,"Некоректна VIN-операція")
