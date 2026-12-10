"""VIN intake over the read-only Oracle directory and pinned Catalogue plans."""
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import zlib

from fastapi import HTTPException

from app.services import unified_catalogue as catalogue
from app.services import vin_source_directory as directory
from app.services import vin_resolution_policy as policy
from app.services.catalogue_format import digest

_CONTEXT_TTL = 30 * 60
_RUNTIME_KEY = secrets.token_bytes(32)
_MAX_MAKERS = 4
_MAX_MODELS = 4
_MAX_VARIANTS = 16
_MAX_MATCHED_VARIANTS = 50
_AUTO_TECHNICAL = {"engine_code", "fuel_type", "engine_displacement_l", "engine_power_kw",
                   "drive_type", "transmission"}
_AUTO_CONFLICTS = _AUTO_TECHNICAL | {"manufacturer", "model", "year", "vehicle_type", "generation"}
# Recognize compact engine designations while leaving layout and capacity
# descriptions (such as V6DOHC or 2.0L AWD) as display-only observations.
_REPORTED_ENGINE_CODE = re.compile(
    r"(?=.{5,21}$)(?![VILWH](?:[1-9]|1[0-6])(?:[A-Z]|$))[A-Z]{1,5}[0-9]{2,}[A-Z0-9]*"
    r"|[1-9](?![LIV]-)[A-Z]{1,3}-[A-Z][A-Z0-9]{0,6}", re.I)


def _signature(purpose, payload):
    configured = os.getenv("WAREHOUSE_CATALOGUE_KEY", "").encode()
    key = hmac.digest(configured or _RUNTIME_KEY, b"carpot/warehouse/vin-resolution/v1", "sha256")
    return hmac.new(key, purpose.encode() + b"." + payload.encode(), hashlib.sha256).hexdigest()


def _binding(who):
    return [who.workspace_account_id, who.actor_id, hashlib.sha256(who.session.token_hash.encode()).hexdigest()]


def _sign(purpose, payload, who):
    payload = base64.urlsafe_b64encode(zlib.compress(json.dumps(
        [int(time.time()) + _CONTEXT_TTL, _binding(who), payload], ensure_ascii=False,
        separators=(",", ":"),
    ).encode())).decode()
    return f"{payload}.{_signature(purpose, payload)}"


def _read(purpose, token, who, limit):
    if not token or len(token) > limit:
        raise HTTPException(409, "Оновіть розпізнавання VIN і повторіть вибір")
    try:
        payload, mac = token.split(".")
        if not payload.isascii() or not mac.isascii() or not hmac.compare_digest(_signature(purpose, payload), mac):
            raise ValueError()
        expires, binding, contents = json.loads(zlib.decompress(base64.urlsafe_b64decode(payload)))
        if expires <= time.time() or binding != _binding(who):
            raise ValueError()
        return contents
    except (ValueError, TypeError, binascii.Error, zlib.error):
        raise HTTPException(409, "Контекст VIN застарів. Повторіть розпізнавання") from None


def issue_context(decoded, who):
    from app.services.vehicle_source import own_names

    own_names(decoded)
    vehicle = decoded.get("vehicle", {})
    conflicts = decoded.get("conflicts") or {}
    issues = decoded.get("consistency_issues") or {}
    sources = decoded.get("field_sources", {})
    observations = {}
    for field in policy.FIELDS:
        reported = str(vehicle.get(field) or "")[:160]
        alternatives = conflicts.get(field) or {}
        disputed = field in issues or field in conflicts
        if reported or disputed:
            observations[field] = {
                "reported": reported,
                "source": str(sources.get(field) or decoded.get("source") or "")[:100],
                "confidence": "conflict" if disputed else "reported",
                **({"alternative": str(alternatives.get("secondary") or "")[:160]} if alternatives else {}),
            }
    details = {key: decoded[key] for key in (
        "vehicle", "field_sources", "diagnostics", "additional", "conflicts",
        "consistency_issues", "source", "observed_at", "plan_parts_identities") if key in decoded}
    if decoded.get("intelligence"):                     # VIN Intelligence (issue #634): resolved by its engine
        from app.services.vin_intelligence.warehouse import context_payload
        details["intelligence"] = context_payload(decoded)
    return _sign("decode", {"vin": decoded["vin"], "observations": observations, "details": details}, who)


def trusted_context(token, who, vin=None):
    context = _read("decode", token, who, 12000)
    if vin is not None and context["vin"] != vin:
        raise HTTPException(409, "Дані декодування належать іншому VIN")
    return context


def _value(field, reported):
    normalized = policy.normalized(field, reported)
    return str(reported).strip() if field == "model" and normalized else normalized


def effective_evidence(context, clarifications):
    evidence = {}
    original = context["observations"]
    for field, observation in original.items():
        value = None if observation["confidence"] == "conflict" else _value(field, observation["reported"])
        evidence[field] = {**observation, "value": value}
    for field, answer in clarifications.answers.items():
        if field not in policy.FIELDS:
            raise HTTPException(422, "Непідтримуване уточнення VIN")
        value = _value(field, answer)
        if answer and value is None:
            raise HTTPException(422, "Не вдалося розпізнати значення уточнення")
        evidence[field] = {"value": value, "reported": answer or "", "source": "operator",
                           "confidence": "clarified" if value is not None else "unknown"}
    correction = clarifications.model_correction
    if correction:
        evidence["model"] = {"value": correction, "reported": correction,
                             "source": "operator", "confidence": "corrected"}
    engine = evidence.get("engine")
    if "engine_code" not in evidence and engine:
        reported = engine["reported"].strip()
        if (engine["confidence"] == "conflict" and any(_REPORTED_ENGINE_CODE.fullmatch(raw)
                for raw in (reported, engine.get("alternative", "").strip()))):
            evidence["engine_code"] = {**engine, "value": None}
        elif engine["value"] is not None and _REPORTED_ENGINE_CODE.fullmatch(reported):
            evidence["engine_code"] = {**engine, "value": _value("engine_code", reported)}
    hp = evidence.pop("engine_power_hp", None)
    kw = evidence.get("engine_power_kw")
    if not kw and hp and hp["confidence"] == "conflict":
        evidence["engine_power_kw"] = hp
    if hp and hp["value"] is not None:
        if not kw:
            evidence["engine_power_kw"] = hp
        elif kw["value"] is not None and not policy.equivalent("engine_power_kw", kw["value"], hp["value"]):
            evidence["engine_power_kw"] = {**kw, "value": None, "confidence": "conflict"}
    return evidence


def _model_facts(maker, model):
    return {"manufacturer": maker["manufacturer"], "model": model["name"],
            "model_period": policy.interval(model.get("construction_interval")),
            "variant_period": (None, None), "specs": {
                "manufacturer": {policy.normalized("manufacturer", maker["manufacturer"]): maker["manufacturer"]},
                "vehicle_type": {maker["kind"]: maker["kind"]},
            }}


def _locator(maker, model, variant):
    return {"kind": maker["kind"], "manufacturer_id": maker["manufacturer_id"],
            "model_id": model["id"], "source_modification_id": variant["id"]}


def _attributes(adapter, locator):
    result = directory.fetch(adapter, "attributes", {
        "car_id": locator["source_modification_id"], "kind": locator["kind"], "limit": 50,
    }, locator["kind"])
    if (result.get("source_modification_id") != locator["source_modification_id"]
            or len(result["items"]) > 50 or any(not isinstance(item, dict) for item in result["items"])):
        raise HTTPException(503, "Некоректні характеристики модифікації")
    return policy.source_specs(result["items"]), result.get("truncated") is False


def _candidate(adapter, maker, model, variant):
    locator = _locator(maker, model, variant)
    facts = _model_facts(maker, model)
    facts["variant_period"] = policy.interval(variant.get("construction_interval"))
    try:
        specs, complete = _attributes(adapter, locator)
    except HTTPException as error:
        if error.status_code != 503:
            raise
        specs, complete = {}, False
    facts["specs"].update(specs)
    return {**facts, **locator, "modification": variant["name"],
            "construction_interval": variant.get("construction_interval"), "attributes_complete": complete}


def _candidate_revision(candidate):
    # JSON cannot sort mixed numeric/string keys throughout a mixed contract.
    return digest({**candidate, "specs": {field: sorted(values.items()) for field, values in candidate["specs"].items()}})


def _eligible(evidence, candidate):
    return "mismatch" not in policy.compare(evidence, candidate).values()


def electrified(context):
    """The decoder reports a hybrid drive; a catalogue row that does not name it is another modification."""
    reported = str((context["details"].get("vehicle") or {}).get("electrification") or "")
    return bool(re.search(r"hev\b|hybrid|гібрид", reported, re.I))


def names_hybrid(candidate):
    return "hybrid" in candidate["specs"].get("fuel_type", {}) or bool(re.search(r"hybrid|hev\b|гібрид", candidate["modification"], re.I))


def _automatic_match(evidence, candidate):
    matches = policy.compare(evidence, candidate)
    if (matches.get("manufacturer") != "compatible" or matches.get("model") != "compatible"
            or any(item["confidence"] == "conflict" for field, item in evidence.items() if field in _AUTO_CONFLICTS)):
        return False
    supported = {field for field in _AUTO_TECHNICAL if matches.get(field) == "compatible"}
    # An exact engine code can corroborate identity without a model year.
    # Otherwise require a compatible year and independent technical evidence.
    return len(supported) >= 2 and ("engine_code" in supported or matches.get("year") == "compatible")


def _model_pages(adapter, maker, selected_model, model_after=0):
    after = selected_model - 1 if selected_model else model_after
    models = []
    for _ in range(3):
        page = directory.source_page("models", source_id=maker["manufacturer_id"],
                                     kind=maker["kind"], after=after, adapter=adapter)
        if selected_model:
            return [row for row in page["items"] if row["id"] == selected_model], None
        models.extend(page["items"])
        after = page["next_after"]
        if after is None:
            return models, None
    return models, after


_LOCATOR_FIELDS = ("kind", "manufacturer_id", "model_id", "source_modification_id")


def _direct_candidate(adapter, identity):
    maker_page = directory.manufacturer_page(
        adapter, kind=identity["kind"], after=identity["manufacturer_id"] - 1, limit=1)
    maker = next((row for row in maker_page["items"] if row["id"] == identity["manufacturer_id"]), None)
    if not maker or directory.maker_key(maker["name"]) != directory.maker_key(identity["manufacturer"]):
        return None
    maker = {"kind": identity["kind"], "manufacturer_id": maker["id"], "manufacturer": maker["name"]}
    models, _ = _model_pages(adapter, maker, identity["model_id"])
    if not models or policy.model_relation(identity["model"], models[0]["name"]) != "compatible":
        return None
    page = directory.source_page("modifications", source_id=identity["model_id"], kind=identity["kind"],
                                 after=identity["source_modification_id"] - 1, adapter=adapter)
    variant = next((row for row in page["items"] if row["id"] == identity["source_modification_id"]), None)
    return _candidate(adapter, maker, models[0], variant) if variant else None


def _directory_revision(candidate):
    return digest({key: candidate[key] for key in (*_LOCATOR_FIELDS, "manufacturer", "model",
                   "modification", "model_period", "variant_period", "construction_interval")})


def _direct_eligible(evidence, candidate):
    return not any(match == "mismatch" for field, match in policy.compare(evidence, candidate).items()
                   if field in _AUTO_CONFLICTS)



def search(adapter, context, clarifications, who, *, selected_maker=None, selected_model=None, after=0, model_after=0):
    if context["details"].get("intelligence") and not (selected_maker or selected_model or after or model_after):
        from app.services.vin_intelligence import warehouse as intelligence
        return intelligence.search(adapter, context, clarifications, who)
    evidence = effective_evidence(context, clarifications)
    review = [field for field, observation in evidence.items() if observation["confidence"] == "conflict"]
    direct = context["details"].get("plan_parts_identities", [])
    reported = None
    if direct:
        candidates = []
        missing = False
        for row in direct:
            candidate = _direct_candidate(adapter, row)
            if candidate is None:
                missing = True
            elif _direct_eligible(evidence, candidate):
                candidates.append(candidate)
        items = []
        for candidate in candidates:
            locator = {key: candidate[key] for key in _LOCATOR_FIELDS}
            token = _sign("choice", {"locator": locator, "snapshot": _directory_revision(candidate),
                                     "evidence": digest(evidence), "vin": context["vin"]}, who)
            items.append({**locator, **{key: candidate[key] for key in (
                "model", "manufacturer", "modification", "construction_interval", "attributes_complete"
            )}, "matches": policy.compare(evidence, candidate), "choice": token})
        critical_review = [field for field in review if field in _AUTO_CONFLICTS]
        questions = policy.needed_questions(evidence, candidates, clarifications.answers)
        for field in critical_review:
            if any(question["field"] == field for question in questions):
                continue
            observation = evidence[field]
            options = list(dict.fromkeys(value for value in (
                observation["reported"], observation.get("alternative")
            ) if value and _value(field, value) is not None))
            if options:
                questions.append({"field": field, "options": options})
        if items or questions:
            return dict(items=items, models=[], questions=questions,
                        review=review, search_complete=not missing, next_after=None, model_cursors=[],
                        status="incomplete" if missing else "complete",
                        automatic=items[0]["choice"] if len(items) == 1 and not missing and not critical_review else None)
        # The VIN names a modification the directory does not have. Rows that agree with the characteristics
        # are offered for a person to choose; none of them is the modification of this VIN.
        reported = next((row["name"] for row in direct if row.get("name")), "")
    make = evidence.get("manufacturer", {}).get("reported")
    if not make or not evidence.get("manufacturer", {}).get("value"):
        return dict(items=[], models=[], questions=[], review=review, search_complete=False,
                    status="manufacturer_required", next_after=None, automatic=None)
    model_rows = []
    next_after = None
    directory_rows = []
    model_cursors = []
    unavailable = False
    with ThreadPoolExecutor(max_workers=8) as executor:
        all_makers = directory.manufacturer_choices(make, adapter)
        makers = [maker for maker in all_makers["items"] if not selected_maker or f'{maker["kind"]}:{maker["manufacturer_id"]}' == selected_maker]
        complete = not all_makers["partial"] and not selected_maker and len(makers) <= _MAX_MAKERS
        for maker in makers[_MAX_MAKERS:]:
            model_cursors.append({"maker": f'{maker["kind"]}:{maker["manufacturer_id"]}',
                                  "after": 0, "kind": maker["kind"]})
        makers = makers[:_MAX_MAKERS]
        for maker, future in zip(makers, [executor.submit(_model_pages, adapter, maker, selected_model, model_after) for maker in makers]):
            try:
                models, model_cursor = future.result()
            except HTTPException as error:
                if error.status_code != 503:
                    raise
                unavailable, complete = True, False
                continue
            if model_cursor is not None:
                complete = False
                model_cursors.append({"maker": f'{maker["kind"]}:{maker["manufacturer_id"]}',
                                      "after": model_cursor, "kind": maker["kind"]})
            model_rows.extend((maker, model) for model in models)
        if reported is not None and not selected_model:
            # The provider still names the model itself, for example the second generation and not the first.
            named = {(row["kind"], row["manufacturer_id"], row["model_id"]) for row in direct}
            model_rows = [(maker, model) for maker, model in model_rows
                          if (maker["kind"], maker["manufacturer_id"], model["id"]) in named] or model_rows
        model_rows = [pair for pair in model_rows if _eligible(evidence, _model_facts(*pair))]
        model_rows.sort(key=lambda pair: (
            policy.compare(evidence, _model_facts(*pair)).get("model") != "compatible",
            policy.compare(evidence, _model_facts(*pair)).get("year") != "compatible",
            policy.compare(evidence, _model_facts(*pair)).get("vehicle_type") == "mismatch",
            pair[1]["id"],
        ))
        matched_models = [pair for pair in model_rows
                          if policy.compare(evidence, _model_facts(*pair)).get("model") == "compatible"]
        # A compatible model name provides the search scope. Other directory
        # entries remain available for an operator to review the decoded model.
        scope = matched_models or model_rows
        complete &= len(scope) <= _MAX_MODELS
        scanned_models = scope[:_MAX_MODELS]
        futures = [executor.submit(directory.source_page, "modifications", source_id=model["id"],
                   kind=maker["kind"], after=after, adapter=adapter) for maker, model in scanned_models]
        for (maker, model), future in zip(scanned_models, futures):
            try:
                page = future.result()
            except HTTPException as error:
                if error.status_code != 503:
                    raise
                unavailable, complete = True, False
                continue
            cursor = page["next_after"]
            if selected_model:
                next_after = cursor
            complete &= cursor is None
            for variant in page["items"]:
                year = evidence.get("year", {}).get("value")
                if policy.year_relation(year, policy.interval(variant.get("construction_interval"))) != "mismatch":
                    directory_rows.append((maker, model, variant))
        variant_limit = _MAX_MATCHED_VARIANTS if matched_models else _MAX_VARIANTS
        complete &= len(directory_rows) <= variant_limit
        candidates = list(executor.map(lambda row: _candidate(adapter, *row),
                                       directory_rows if selected_model else directory_rows[:variant_limit]))
    complete &= all(candidate["attributes_complete"] for candidate in candidates)
    def rank(candidate):
        matches = policy.compare(evidence, candidate)
        values = list(matches.values())
        return (matches.get("model") != "compatible", matches.get("model") == "mismatch",
                matches.get("year") == "mismatch", values.count("mismatch"), -values.count("compatible"))

    candidates = [candidate for candidate in candidates if _eligible(evidence, candidate)]
    candidates.sort(key=rank)
    status = ("complete" if complete
              else "unavailable" if unavailable and not candidates else "incomplete")
    revision = digest(evidence)
    items = []
    for candidate in candidates:
        locator = {field: candidate[field] for field in ("kind", "manufacturer_id", "model_id", "source_modification_id")}
        token = _sign("choice", {"locator": locator, "snapshot": _candidate_revision(candidate),
                                 "evidence": revision, "vin": context["vin"], "by_characteristics": True}, who)
        items.append({**locator, **{field: candidate[field] for field in (
            "model", "manufacturer", "modification", "construction_interval", "attributes_complete")},
            "matches": policy.compare(evidence, candidate), "choice": token})
    auto = (items[0]["choice"] if complete and len(items) == 1 and reported is None and _automatic_match(evidence, candidates[0])
            and (not electrified(context) or names_hybrid(candidates[0])) else None)
    return dict(items=items, models=[{**_locator(maker, model, {"id": 0}), "model": model["name"],
                                    "construction_interval": model.get("construction_interval")}
                                   for maker, model in model_rows],
                questions=policy.needed_questions(evidence, candidates, clarifications.answers), review=review,
                search_complete=complete, next_after=next_after, model_cursors=model_cursors, status=status, automatic=auto,
                **({"reported_modification": reported} if reported is not None else {}))


def for_vehicle(adapter, vehicle, who):
    """What the card and its saved VIN report already tell about the modification. Uses the directory only, never a VIN provider."""
    from app.schemas import VinClarifications

    details = vehicle.vin_details or {}
    card = {field: getattr(vehicle, field, None) for field in ("manufacturer", "model", "year", "fuel_type", "engine", "engine_code",
                                                                "engine_displacement_l", "transmission", "drive_type")}
    if card["engine_displacement_l"] is not None:
        card["engine_displacement_l"] = f"{card['engine_displacement_l']} л"
    known = {**{k: v for k, v in (details.get("characteristics") or {}).items() if k in policy.FIELDS},
             **{k: v for k, v in card.items() if v not in (None, "")}}
    if known.get("engine_power_hp"):
        known.pop("engine_power_kw", None)                  # older reports repeat the horsepower as kilowatts
    context = trusted_context(issue_context({"vin": vehicle.vin or "", "vehicle": known}, who), who)
    named = {(r["kind"], r["manufacturer_id"], r["model_id"], r["manufacturer"], r["model"]) for r in details.get("provider_identities") or []}
    facts = ((vehicle.dismantling_v3 or {}).get("master_construction_intake") or {}).get("facts") or {}
    scope = {}
    if len(named) == 1:
        kind, maker, model = next(iter(named))[:3]
        scope = dict(selected_maker=f"{kind}:{maker}", selected_model=model)
    page = search(adapter, context, VinClarifications(), who, **scope)
    models = {(r["kind"], r["manufacturer_id"], r["model_id"], r["manufacturer"], r["model"]) for r in page["items"]} or named
    if len(models) != 1 and facts.get("model_id"):
        models = {row for row in models if row[2] == facts["model_id"]} or models
    if not models:                                          # nothing is compatible: the named model still saves the search
        compatible = [r for r in page["models"] if policy.model_relation(vehicle.model, r["model"]) == "compatible"]
        models = {(r["kind"], r["manufacturer_id"], r["model_id"], "", r["model"]) for r in compatible}
    if len(models) > 1:                                     # the card often holds the very name of the directory
        models = {row for row in models if policy.key(row[4]) == policy.key(vehicle.model)} or models
    makers = {(row[0], row[1]) for row in models}
    chosen = next(iter(models)) if len(models) == 1 else None
    first = min(models) if len(makers) == 1 else None
    return dict(kind=first and first[0], manufacturer_id=first and first[1], manufacturer=(first and first[3]) or vehicle.manufacturer,
                model_id=chosen and chosen[2], model=chosen and chosen[4], reported=next((r.get("name") for r in details.get("provider_identities") or []), None),
                compatible=sorted(r["source_modification_id"] for r in page["items"] if chosen and r["model_id"] == chosen[2]))


def selected_candidate(adapter, context, clarifications, token, who):
    signed = _read("choice", token, who, 1800)
    evidence = effective_evidence(context, clarifications)
    if signed["vin"] != context["vin"] or signed["evidence"] != digest(evidence):
        raise HTTPException(409, "Характеристики змінилися. Повторіть вибір модифікації")
    locator = signed["locator"]
    direct = context["details"].get("plan_parts_identities")
    if direct and not signed.get("by_characteristics"):
        identity = next((row for row in direct if all(row[key] == locator[key] for key in _LOCATOR_FIELDS)), None)
        candidate = _direct_candidate(adapter, identity) if identity else None
        if not candidate or signed["snapshot"] != _directory_revision(candidate):
            raise HTTPException(409, "Дані модифікації змінилися. Повторіть вибір")
        if not _direct_eligible(evidence, candidate) or any(
                item["confidence"] == "conflict" for field, item in evidence.items() if field in _AUTO_CONFLICTS):
            raise HTTPException(409, "Модифікація суперечить характеристикам VIN. Уточніть дані та повторіть вибір")
        return candidate, evidence
    make = evidence.get("manufacturer", {}).get("reported") or ""
    makers = directory.manufacturer_choices(make, adapter, kinds=(locator["kind"],))
    maker = next((row for row in makers["items"] if all(row[field] == locator[field]
                 for field in ("kind", "manufacturer_id"))), None)
    if not maker and makers["partial"]:
        raise HTTPException(503, "Не вдалося підтвердити виробника в довіднику")
    models, _ = _model_pages(adapter, maker, locator["model_id"]) if maker else ([], False)
    model = models[0] if models else None
    if not model:
        raise HTTPException(409, "Обрану модель більше не знайдено")
    page = directory.source_page("modifications", source_id=model["id"], kind=maker["kind"],
        after=locator["source_modification_id"] - 1, adapter=adapter)
    variant = next((row for row in page["items"] if row["id"] == locator["source_modification_id"]), None)
    if not variant:
        raise HTTPException(409, "Обрану модифікацію більше не знайдено")
    candidate = _candidate(adapter, maker, model, variant)
    if signed["snapshot"] != _candidate_revision(candidate):
        if not candidate["attributes_complete"]:
            raise HTTPException(503, "Дані модифікації тимчасово недоступні")
        raise HTTPException(409, "Дані модифікації змінилися. Повторіть вибір")
    if not _eligible(evidence, candidate):
        raise HTTPException(409, "Модифікація суперечить характеристикам VIN. Уточніть дані та повторіть вибір")
    return candidate, evidence


def vehicle_details(context, evidence):
    original = context["details"]
    decoded = original.get("vehicle", {})
    characteristics = {**decoded, **{field: item["reported"] if item["value"] is not None else None
                                     for field, item in evidence.items()}}
    power = evidence.get("engine_power_kw") or {}
    if power.get("value") is not None and power["reported"] == str(decoded.get("engine_power_hp")) and not decoded.get("engine_power_kw"):
        characteristics["engine_power_kw"] = f'{power["value"]:.0f}'     # reported in horsepower
    return dict(
        source=original.get("source") or "server_vin_resolution", observed_at=original.get("observed_at") or "",
        decoded=decoded, field_sources=original.get("field_sources") or {},
        conflicts=original.get("conflicts") or {}, consistency_issues=original.get("consistency_issues") or {},
        **({"provider_identities": original["plan_parts_identities"]} if original.get("plan_parts_identities") else {}),
        diagnostics=original.get("diagnostics") or {}, additional=original.get("additional") or {},
        decoded_additional=original.get("additional") or {}, characteristics=characteristics,
        trust="server_vin_report_with_operator_review",
    )


def validate_vehicle_fields(values, evidence):
    for field in ("manufacturer", "model", "generation", "year", "fuel_type", "engine_code",
                  "engine_displacement_l", "transmission", "drive_type"):
        supplied = values.get(field)
        observation = evidence.get(field)
        actual = _value(field, supplied)
        if not observation or observation["value"] is None:
            continue
        expected = observation["value"]
        if actual is None and supplied in (None, ""):
            continue
        matched = (policy.model_relation(actual, expected) == "compatible" if field == "model"
                   else actual is not None and policy.equivalent(field, actual, expected))
        if not matched:
            raise HTTPException(409, "Дані автомобіля змінилися. Підтвердьте актуальні уточнення VIN")


def validate_saved_evidence(vehicle, entry):
    details = vehicle.vin_details or {}
    if details.get("trust") != "server_vin_report_with_operator_review":
        return
    specs = policy.source_specs(entry.get("specifications") or [])
    specs["manufacturer"] = {policy.normalized("manufacturer", entry["manufacturer"]): entry["manufacturer"]}
    if entry.get("generation"):
        specs["generation"] = {policy.normalized("generation", entry["generation"]): entry["generation"]}
    modification = entry["modification"]
    period = policy.interval(modification.get("constructioninterval") or modification.get("construction_interval"))
    typed_years = tuple(entry.get(key) if type(entry.get(key)) is int else None for key in ("year_from", "year_to"))
    candidate = {"model": entry["model"], "model_period": typed_years, "variant_period": period, "specs": specs}
    evidence = {field: {"value": _value(field, value), "reported": value}
                for field, value in details.get("characteristics", {}).items()
                if field in policy.FIELDS and field != "engine_power_hp"}
    if not _eligible(evidence, candidate):
        raise HTTPException(409, "Модифікація суперечить збереженим характеристикам VIN")


def recover_cached_identity(db, vehicle, adapter):
    from app.services.plan_parts_vin import cached_identities

    if not vehicle.vin:
        return None
    identities = cached_identities(db, vehicle.vin.strip().upper())
    if not identities:
        return None
    details = vehicle.vin_details or {}
    stored = details.get("characteristics") or {}
    fields = {**stored, **{key: getattr(vehicle, key) for key in (
        "manufacturer", "model", "year", "generation", "engine_code", "engine_displacement_l",
        "fuel_type", "drive_type", "transmission") if getattr(vehicle, key, None)}}
    evidence = {key: {"value": _value(key, value), "reported": value}
                for key, value in fields.items() if key in _AUTO_CONFLICTS}
    candidates = [_direct_candidate(adapter, item) for item in identities]
    if not all(candidates):
        return None
    compatible = [candidate for candidate in candidates
                  if directory.maker_key(vehicle.manufacturer) == directory.maker_key(candidate["manufacturer"])
                  and policy.model_relation(vehicle.model, candidate["model"]) == "compatible"
                  and _direct_eligible(evidence, candidate)]
    if len(compatible) != 1:
        return None
    return source_identity(compatible[0], "identity_only", allow_upgrade=True)


def source_identity(candidate, readiness, *, allow_upgrade):
    return {**{field: candidate[field] for field in ("kind", "manufacturer_id", "model_id",
             "source_modification_id", "model", "modification", "construction_interval")},
            "source": "oracle", "directory_snapshot": _candidate_revision(candidate),
            "confirmation": "user_selected_identity_only", "vin_fitment_verified": False,
            "parts_graph_verified": readiness in ("exact", "partial"),
            "catalogue_readiness": readiness, "allow_upgrade": allow_upgrade}


def graph_plan(adapter, identity):
    requested = {field: identity[field] for field in ("kind", "manufacturer_id", "model_id")}
    requested["car_id"] = identity["source_modification_id"]
    try:
        reply = adapter.get("global:vehicles/source-graph", requested)
        if reply["identity"] != requested:
            raise catalogue.CatalogueUnavailable("invalid_identity")
        status = reply["status"]
        if status in ("absent", "unsupported", "unverified", "identity_mismatch"):
            return status, None
        live = reply.get("source_scope") == "oracle_vehicle_prd_article_oem"
        if status != "available" or (not live and
                (requested["kind"] != "passenger" or reply["source_scope"] != "passenger_prd_article_oem")):
            raise catalogue.CatalogueUnavailable("invalid_scope")
        payload = catalogue.checked_plan(reply["plan"])
        if any(payload[field] != requested[field] for field in ("car_id", "manufacturer_id", "model_id")):
            raise catalogue.CatalogueUnavailable("invalid_identity")
        if live:
            if payload.get("kind") != requested["kind"] or not payload["categories"]:
                raise catalogue.CatalogueUnavailable("invalid_identity")
            graph = reply["article_graph"]
            if (not isinstance(graph.get("items"), list) or not isinstance(graph.get("product_links"), dict)
                    or digest(graph) != payload.get("article_graph_sha")):
                raise catalogue.CatalogueUnavailable("invalid_article_graph")
            from app.services.master_parts_reconciliation import linked_offers
            envelope = {**reply["plan"], "article_graph": graph, "counts": reply["counts"]}
            linked_offers(envelope)
            return "partial", envelope
        linked = [row for row in payload["categories"]
                  if row.get("source_fitment_linked") is True and row.get("article_count", 0) > 0
                  and row.get("kind") != "equipment"]
        if not linked:
            return "unverified", None
        exact = (payload.get("coverage") == "complete_verified" and payload.get("coverage_verified") is True
                 and payload.get("taxonomy_status") == "reviewed" and len(linked) == len(payload["categories"]))
        if not exact:
            payload = {**payload, "categories": linked, "coverage": "partial", "coverage_verified": False}
        return "exact" if exact else "partial", {"payload": payload, "sha256": digest(payload)}
    except (catalogue.CatalogueUnavailable, KeyError, TypeError, AttributeError, ValueError):
        return "unavailable", None


def graph_preview(adapter, candidate):
    return graph_plan(adapter, candidate)


def persist_graph(db, vehicle, envelope, *, readiness, retain_existing_plan=False, refresh=False, audit=True):
    from app.services.dismantling_plan_v3 import generator_basis

    payload = envelope["payload"]
    state = vehicle.dismantling_v3
    vehicle.dismantling_v3 = {
        **state,
        "oracle_vehicle_identity": {**state["oracle_vehicle_identity"], "parts_graph_verified": True,
                                    "catalogue_readiness": readiness},
        "global_selection": dict(
            car_id=payload["car_id"], model_id=payload["model_id"],
            manufacturer_id=payload["manufacturer_id"], source_snapshot_sha=payload["source_snapshot_sha"],
            modification_description=state["oracle_vehicle_identity"]["modification"],
            vehicle_basis=catalogue.vehicle_basis(vehicle), identity_fingerprint=generator_basis(vehicle),
            confirmation="oracle_source_identity", vin_verified=False,
        ),
    }
    saved = catalogue.persist(db, vehicle, envelope, allow_partial=readiness != "exact",
                              retain_existing_plan=retain_existing_plan, replace_selection=refresh, audit=audit)
    if "article_graph" in saved:
        initialize_graph_oem(db, vehicle, saved)
    return saved


def graph_status(readiness, plan):
    if not plan:
        return {"status": readiness, "source_snapshot_sha": None}
    payload = plan["payload"]
    return dict(status=readiness, source_snapshot_sha=payload["source_snapshot_sha"],
                counts=plan.get("counts") or dict(
                    categories=len({row["category_path"][0] for row in payload["categories"] if row.get("category_path")}),
                    positions=len(payload["categories"])))


def initialize_graph_oem(db, vehicle, saved):
    from sqlalchemy import select
    from app.api.unified_catalogue import saved_articles
    from app.models import DismantlingItem
    from app.services import auto_oem, plan_item_binding

    payload = saved["payload"]
    state = vehicle.dismantling_v3
    products = {p["product_id"]: p for p in payload["categories"]}
    refs = dict(auto_oem.references(vehicle))
    bindings = dict(state.get(plan_item_binding.KEY, {}))
    for row in db.scalars(select(DismantlingItem).where(
            DismantlingItem.account_id == vehicle.account_id,
            DismantlingItem.vehicle_id == vehicle.id,
            DismantlingItem.source == "carpot.catalogue.v1")):
        product = products.get(catalogue.row_product_id(row))
        previous = refs.get(row.id)
        if (not product or not auto_oem.eligible_row(row)
                or previous and (previous.get("status") != auto_oem.AUTO_STATUS
                                 or auto_oem.valid_reference(vehicle, row, previous))):
            continue
        offers = saved_articles(product, saved, oem_manufacturer_id=payload["manufacturer_id"])
        alternatives = auto_oem.choices(offers, row=row, product=product)
        reference = auto_oem.ref_for(vehicle, row, payload, product, alternatives) if alternatives else None
        if reference:
            refs[row.id] = reference
        plan_item_binding.record_evidence(bindings, row.id, offers, reference)
    vehicle.dismantling_v3 = {**state, auto_oem.REF_KEY: refs, plan_item_binding.KEY: bindings}
