"""Warehouse integration of VIN Intelligence over the EXISTING contract.

Decode returns the legacy decoded dict (``vehicle``, ``field_sources``, ``conflicts`` ...)
plus an ``intelligence`` block, so the current modal, signed resolution context,
``VinCataloguePicker`` and the dismantling-plan entrypoint keep working. The
resolution route delegates to :func:`search` when the context was issued by VIN
Intelligence; choices are signed with the existing ``vin_resolution`` tokens and
must also pass the legacy eligibility check, so ``selected_candidate`` revalidates
every choice server-side before a vehicle is created by the user's click.

Configuration (off by default; nothing changes until the owner enables it):
    WAREHOUSE_VIN_INTELLIGENCE = off | remote | local
    VIN_INTELLIGENCE_URL, VIN_INTELLIGENCE_TOKEN         (remote: Debian API)
    VIN_INTELLIGENCE_VPIC_DSN, VIN_INTELLIGENCE_ASTRA_DSN (local: same process)
"""
import os
import threading
import time
from copy import deepcopy

from app.services.vin_intelligence import CONTRACT_VERSION, catalogue as cat, engine as eng
from app.services.vin_intelligence import evidence as ev, normalize as nz, stored

_lock = threading.Lock()
_engine = None
_cache = {}                       # vin -> (expires, decoded); public-source decode only
CACHE_SECONDS, CACHE_MAX = 600, 512

# legacy field <- fact
_LEGACY = {"manufacturer": "manufacturer", "model": "model", "year": "year", "engine_code": "engine_code",
           "fuel_type": "fuel", "drive_type": "drive", "engine_power_kw": "power_kw",
           "engine_displacement_l": "displacement_cc", "vehicle_type": "vehicle_kind", "body_class": "body",
           "transmission": "transmission", "engine_cylinders": "cylinders", "axle_configuration": "axle_configuration",
           "electrification": "electrification"}
_FUEL_UA = {"petrol": "Бензин", "diesel": "Дизель", "electric": "Електро", "lpg": "Газ (LPG)", "cng": "Метан (CNG)",
            "ethanol": "Етанол", "hydrogen": "Водень"}
_KIND_UA = {"passenger": "Легковий автомобіль", "commercial": "Вантажний автомобіль"}
_ELECTRIC_UA = {"none": "Без електрифікації", "mhev": "М'який гібрид (MHEV)", "hev": "Гібрид (HEV)",
                "hev_or_mhev": "Гібрид (рівень не вказано)", "phev": "Плагін-гібрид (PHEV)", "bev": "Електромобіль (BEV)"}
# my question field -> legacy clarification field
_QUESTION_FIELD = {"power_kw": "engine_power_kw", "fuel": "fuel_type", "drive": "drive_type",
                   "displacement_cc": "engine_displacement_l", "engine_code": "engine_code", "body": "body_class",
                   "axle_configuration": "axle_configuration", "electrification": "electrification", "year": "year"}


def mode():
    return os.getenv("WAREHOUSE_VIN_INTELLIGENCE", "off").strip().lower()


def enabled():
    return mode() in ("remote", "local")


def get_engine():
    global _engine
    with _lock:
        if _engine is None:
            from app.services.vin_intelligence.providers.rules import Rules
            if mode() == "remote":
                from app.services.vin_intelligence.providers.remote import RemoteDecoder
                providers = [RemoteDecoder(os.environ["VIN_INTELLIGENCE_URL"], os.environ["VIN_INTELLIGENCE_TOKEN"],
                                           proxy=os.getenv("VIN_INTELLIGENCE_PROXY") or None)]
            else:
                from app.services.vin_intelligence.providers.astra import Astra
                from app.services.vin_intelligence.providers.nhtsa_local import NhtsaLocal
                from app.services.vin_intelligence.providers.rules import vpic_wmi_lookup
                vpic = os.environ["VIN_INTELLIGENCE_VPIC_DSN"]
                providers = [NhtsaLocal(vpic), Astra(os.environ["VIN_INTELLIGENCE_ASTRA_DSN"]),
                             Rules(wmi_lookup=vpic_wmi_lookup(vpic))]
            _engine = eng.Engine(providers, catalogue=None, timeout=float(os.getenv("VIN_INTELLIGENCE_TIMEOUT", "4")))
        return _engine


def _public_decode(vin, engine=None):
    """Cached decode of public sources (identical for every workspace)."""
    now = time.monotonic()
    hit = _cache.get(vin)
    if hit and hit[0] > now:
        return deepcopy(hit[1]), True
    decoded = (engine or get_engine()).decode(vin)
    if not any(r.get("status") == "unavailable" for r in decoded.get("providers", {}).values()):
        if len(_cache) >= CACHE_MAX:
            _cache.pop(next(iter(_cache)))
        _cache[vin] = (now + CACHE_SECONDS, deepcopy(decoded))
    return decoded, False


def clear_cache():
    _cache.clear()


def _display(field, value):
    if value is None:
        return None
    if field == "fuel":
        return _FUEL_UA.get(value, value)
    if field == "vehicle_kind":
        return _KIND_UA.get(value, value)
    if field == "displacement_cc":
        return f"{value / 1000:.1f}" if value % 100 == 0 else f"{value / 1000:.3f}"
    if field == "power_kw":
        return f"{value:.0f}"
    if field == "body":
        return "Сідельний тягач" if value == "tractor" else None
    if field == "electrification":
        return _ELECTRIC_UA.get(value, value)
    if field == "drive":
        return {"FWD": "Передній привід (FWD)", "RWD": "Задній привід (RWD)", "AWD": "Повний привід (AWD)"}.get(value, value)
    if field == "transmission":
        return {"manual": "Механічна КПП", "automatic": "Автоматична КПП"}.get(value, value)
    return value


def legacy_decoded(vin, facts, providers, stored_decoded=None, *, configurations=0):
    """The existing decode shape from facts. Hints never become vehicle fields; conflicts
    are listed for review instead of being filled with a guess."""
    vehicle, sources, conflicts, issues = {}, {}, {}, {}
    for legacy, field in _LEGACY.items():
        f = facts.get(field)
        if not f or f.status == "hint":
            continue
        if f.status == "conflict":
            alt = f.alternatives[0]["value"] if f.alternatives else None
            conflicts[legacy] = {"primary": str(_display(field, f.value)), "secondary": str(_display(field, alt))}
            issues[legacy] = "Джерела суперечать одне одному. Уточніть значення."
            continue
        if field == "year" and not f.hard:
            continue                                     # an unverified year is never presented as known
        value = _display(field, f.value)
        if value not in (None, ""):
            vehicle[legacy] = value
            sources[legacy] = ", ".join(f.sources)[:100]
    if "model" not in vehicle and facts.get("model_family") and facts["model_family"].status not in ("hint", "conflict"):
        vehicle["model"] = facts["model_family"].value.upper()
        sources["model"] = ", ".join(facts["model_family"].sources)[:100]
    make = facts.get("manufacturer")
    found = bool(make and make.status not in ("hint", "conflict"))
    down = [n for n, r in providers.items() if r.get("status") == "unavailable"]
    status = "recognised" if found else ("unavailable" if down and len(down) == len(providers) else "not_found")
    message = {"recognised": "Перевірте знайдені характеристики та оберіть модифікацію.",
               "not_found": eng.MESSAGES[eng.NOT_FOUND], "unavailable": eng.MESSAGES[eng.UNAVAILABLE_STATUS]}[status]
    base = dict(stored_decoded or {})
    return {
        **{k: base[k] for k in ("partsbond", "cache_source") if k in base},
        "vin": vin, "source": "CarPot VIN Intelligence", "vehicle": vehicle, "additional": {}, "diagnostics": {},
        "field_sources": sources, "available_fields": list(vehicle), "conflicts": conflicts, "consistency_issues": issues,
        "provider_contributions": {}, "requires_review": True, "observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "live_data_received": bool(vehicle), "missing_fields": [k for k in ("manufacturer", "model", "fuel_type", "engine_power_kw")
                                                                 if k not in vehicle],
        "provider_status": {n: r.get("status") for n, r in providers.items()},
        "counts": {"received_useful": len(vehicle), "catalogue_useful": len(vehicle), "undefined_important": 0,
                   "undefined_supported": 0, "conflicting": len(conflicts)},
        "message": message, "cached": bool(base.get("cached")), "plan_parts_identities": base.get("plan_parts_identities") or [],
        "intelligence": {
            "contract": CONTRACT_VERSION, "status": status, "message": message,
            "facts": {k: {"value": f.value, "status": f.status, "reliability": f.reliability, "sources": f.sources}
                      for k, f in facts.items()},
            "pattern_configurations": configurations, "paid_requests": 0,
            "prefill": {"manufacturer": make.value if found else None,
                        "model": vehicle.get("model")},
        },
    }


def decode(db, who, vin):
    """POST /vehicles/vin/decode: stored CarPot data first, then local free sources."""
    stored_obs, stored_decoded, identities = stored.read(db, who, vin)
    if identities:
        return stored_decoded                            # saved Oracle identities: the existing direct path
    public, _ = _public_decode(vin)
    facts = ev.merge([*public.get("observations", []), *stored_obs])
    result = legacy_decoded(vin, facts, public.get("providers", {}), stored_decoded,
                            configurations=len(public.get("configurations") or []))
    result["intelligence"]["stored"] = [{"field": o.field, "value": o.value, "source": o.source,
                                         "evidence_type": o.evidence_type, "reliability": o.reliability}
                                        for o in stored_obs]
    return result


def context_payload(decoded):
    """Kept inside the signed resolution context (small): stored observations + marker."""
    intel = decoded.get("intelligence")
    return {"contract": intel["contract"], "stored": intel.get("stored", [])} if intel else None


def _answers(clarifications):
    out = {}
    for field, value in (clarifications.answers or {}).items():
        if value in (None, "", "unknown"):
            continue
        if field == "engine_power_kw":
            out["power_kw"] = nz.power_kw(value)
        elif field == "fuel_type":
            out["fuel"] = nz.fuel(value)
        elif field == "drive_type":
            out["drive"] = nz.drive(value)
        elif field == "engine_displacement_l":
            out["displacement_cc"] = nz.displacement_cc(value, None if "cc" in str(value) else "l")
        elif field == "engine_code":
            out["engine_code"] = nz.engine_code(value, designated=True)
        elif field == "axle_configuration":
            out["axle_configuration"] = nz.axle_configuration(value)
        elif field == "body_class" and "тягач" in str(value).casefold():
            out["body"] = "tractor"
        elif field == "electrification":
            out["electrification"] = "yes" if nz.key(value) in ("так", "yes", "гібрид") else "no"
        elif field == "year" and str(value).isdigit():
            out["year"] = int(value)
    return {k: v for k, v in out.items() if v not in (None, "")}


def _legacy_question(q):
    if not q:
        return []
    field = _QUESTION_FIELD.get(q["field"])
    if not field:
        return []
    options = []
    for o in q["options"]:
        v = o["value"]
        if v is None:
            continue
        label = {"engine_power_kw": lambda: f"{v} kW", "engine_displacement_l": lambda: f"{v / 1000:.1f} l",
                 "electrification": lambda: "Так" if v == "yes" else "Ні", "body_class": lambda: o["label"],
                 "fuel_type": lambda: o["label"], "drive_type": lambda: v, "year": lambda: ""}.get(field, lambda: str(v))()
        if label and label not in options:
            options.append(label)
    return [{"field": field, "options": options, "question": q["question"]}]


def search(adapter, context, clarifications, who):
    """GET /vehicles/vin/resolution for an Intelligence context (same response shape)."""
    from app.services import vin_resolution as legacy
    from app.services.catalogue_format import digest
    engine = get_engine()
    vin = context["vin"]
    public, _ = _public_decode(vin, engine)
    stored_obs = [ev.Observation(o["field"], o["value"], o["source"], o["evidence_type"], o["reliability"], group=o["source"])
                  for o in (context["details"].get("intelligence") or {}).get("stored", [])]
    answers = _answers(clarifications)
    facts_obs = [*public.get("observations", []), *stored_obs, *eng.answer_observations(answers)]
    decoded = {**public, "facts": ev.merge(facts_obs)}
    result = engine.resolve(decoded, answers=answers, catalogue=cat.DirectoryCatalogue(adapter))
    evidence = legacy.effective_evidence(context, clarifications)
    revision = digest(evidence)
    items, disagree = [], 0
    for c in result["candidates"]:
        maker = {"kind": c["kind"], "manufacturer_id": c["manufacturer_id"], "manufacturer": c["manufacturer"]}
        model = {"id": c["model_id"], "name": c["model"], "construction_interval": c.get("model_interval")}
        variant = {"id": c["source_modification_id"], "name": c["modification"], "construction_interval": c["construction_interval"]}
        candidate = legacy._candidate(adapter, maker, model, variant)
        if not legacy._eligible(evidence, candidate):
            disagree += 1                                  # never offer what selected_candidate would reject
            continue
        locator = {k: candidate[k] for k in ("kind", "manufacturer_id", "model_id", "source_modification_id")}
        token = legacy._sign("choice", {"locator": locator, "snapshot": legacy._candidate_revision(candidate),
                                        "evidence": revision, "vin": vin, "by_characteristics": True}, who)
        items.append({**locator, **{k: candidate[k] for k in ("model", "manufacturer", "modification",
                                                              "construction_interval", "attributes_complete")},
                      "matches": legacy.policy.compare(evidence, candidate), "choice": token})
    status = {"unavailable": "unavailable"}.get(result["status"], "complete")
    return dict(items=items, models=[{**{k: m[k] for k in ("kind", "manufacturer_id", "model_id", "model",
                                                             "construction_interval")}, "source_modification_id": 0}
                                      for m in result["catalogue"]["models"]],
                questions=_legacy_question(result["question"]), review=[c["field"] for c in result["conflicts"]],
                search_complete=result["status"] != "unavailable", next_after=None, model_cursors=[], status=status,
                automatic=items[0]["choice"] if result["automatic"] and len(items) == 1 else None,
                intelligence={"status": result["status"], "message": result["message"],
                              "candidates": len(items), "other_candidates": len(result["other_candidates"]),
                              "excluded": result["excluded_count"], "legacy_disagreements": disagree,
                              "catalogue_gap": result["status"] == eng.CATALOGUE_GAP, "paid_requests": 0})
