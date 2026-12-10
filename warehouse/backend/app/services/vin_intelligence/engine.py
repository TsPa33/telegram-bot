"""VIN Intelligence pipeline, stages A-H (issue #634 §8). No paid provider, no writes
except the optional registry, no vehicle creation."""
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from app.services.vin_intelligence import CONTRACT_VERSION, catalogue as cat, evidence as ev
from app.services.vin_intelligence import normalize as nz, questions as qs, resolver, vin as vinmod
from app.services.vin_intelligence.providers.base import OK, UNAVAILABLE

# Statuses of the stable contract.
INVALID = "invalid_vin"
RESOLVED = "resolved"                   # one validated candidate, may be pre-selected
AMBIGUOUS = "ambiguous"                 # several compatible candidates (+ question)
CATALOGUE_GAP = "catalogue_gap"         # vehicle recognised, modification absent in Oracle
PARTIAL = "partial"                     # make (maybe model) known: continue in the catalogue
NOT_FOUND = "not_found"                 # no usable evidence from any source
UNAVAILABLE_STATUS = "unavailable"      # sources/catalogue failed: not the same as not found

MESSAGES = {
    INVALID: "VIN має містити 17 символів (латиниця та цифри, без I, O, Q).",
    RESOLVED: "Автомобіль розпізнано.",
    AMBIGUOUS: "Автомобіль розпізнано. Уточніть модифікацію.",
    CATALOGUE_GAP: "Автомобіль розпізнано, але точну модифікацію не знайдено в каталозі.",
    PARTIAL: "Вибачте, ми не знайшли дані за цим VIN. Виберіть автомобіль із каталогу.",
    NOT_FOUND: "Вибачте, ми не знайшли дані за цим VIN. Виберіть автомобіль із каталогу.",
    UNAVAILABLE_STATUS: "Не вдалося завершити пошук автомобіля. Спробуйте повторити або виберіть автомобіль із каталогу.",
}

_ANSWER_FIELDS = {"power_kw": float, "fuel": str, "drive": str, "displacement_cc": int, "axle_configuration": str,
                  "body": str, "engine_code": str, "electrification": str, "year": str}


def answer_observations(answers):
    out = []
    for field, value in (answers or {}).items():
        if field not in _ANSWER_FIELDS or value in (None, ""):
            continue
        if field == "electrification":
            value = {"yes": "electrified", "no": "none"}.get(value, value)
        if field == "year":
            if str(value).isdigit() and 1886 <= int(value) <= 2100:
                out.append(ev.Observation("year", int(value), "user", ev.USER_CONFIRMED, 100, group="user"))
            continue                                   # a period label is not a model year
        out.append(ev.Observation(field, _ANSWER_FIELDS[field](value), "user", ev.USER_CONFIRMED, 100, group="user"))
    return out


class Engine:
    def __init__(self, providers, catalogue=None, *, timeout=4.0, registry=None, workers=6):
        self.providers = list(providers)
        self.catalogue = catalogue
        self.timeout = timeout
        self.registry = registry
        self.pool = ThreadPoolExecutor(max_workers=max(2, workers), thread_name_prefix="vin-intel")

    # -- stages A-E --------------------------------------------------------
    def decode(self, raw_vin, *, extra_observations=()):
        started = time.perf_counter()
        v = vinmod.validate(raw_vin)
        if not v["valid"]:
            return {"vin": v["vin"], "validation": v, "status": INVALID, "facts": {}, "providers": {},
                    "configurations": [], "elapsed_ms": 0}
        futures = {p.info.name: self.pool.submit(p.lookup, v) for p in self.providers}
        results, observations, configurations = {}, list(extra_observations), []
        deadline = time.monotonic() + self.timeout
        for name, future in futures.items():
            try:
                r = future.result(timeout=max(0.05, deadline - time.monotonic()))
            except FutureTimeout:
                results[name] = {"status": UNAVAILABLE, "error": "timeout"}
                continue
            except Exception as error:                 # a provider bug is an outage, never a crash
                results[name] = {"status": UNAVAILABLE, "error": type(error).__name__}
                continue
            results[name] = {"status": r.status, "elapsed_ms": round(r.elapsed_ms, 1), "detail": r.detail,
                             **({"error": r.error} if r.error else {})}
            observations += r.observations
            configurations += r.configurations
        facts = ev.merge(observations)
        return {"vin": v["vin"], "validation": v, "facts": facts, "providers": results,
                "configurations": configurations, "observations": observations,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}

    # -- stages F-H ----------------------------------------------------------
    def identify(self, raw_vin, *, answers=None, extra_observations=()):
        started = time.perf_counter()
        decoded = self.decode(raw_vin, extra_observations=[*extra_observations, *answer_observations(answers)])
        return self.resolve(decoded, answers=answers, started=started)

    def resolve(self, decoded, *, answers=None, catalogue=None, started=None):
        """Stages F-H on an already decoded VIN (answers must already be in its facts)."""
        started = started or time.perf_counter()
        catalogue = catalogue or self.catalogue
        if decoded.get("status") == INVALID:
            return self._result(decoded, INVALID, [], [], [], None, {}, started)
        facts = decoded["facts"]
        make = facts.get("manufacturer")
        sources_down = [n for n, r in decoded["providers"].items() if r["status"] == UNAVAILABLE]
        if not make or make.status == "hint":
            status = UNAVAILABLE_STATUS if sources_down and len(sources_down) == len(decoded["providers"]) else NOT_FOUND
            return self._result(decoded, status, [], [], [], None, {}, started)
        families = {f.value for k in ("model_family",) for f in [facts.get(k)] if f and f.status != "conflict"}
        model = facts.get("model")
        if model and model.status != "conflict":
            families.add(nz.model_family(model.value))
        pattern_families = False
        if not families and decoded["configurations"]:
            # No consensus: the families of the matched approvals scope the search (candidates, not facts).
            top = [c for c in decoded["configurations"] if c.get("tier") == "top"] or decoded["configurations"]
            families = {c.get("model_family") for c in top if c.get("model_family")}
            pattern_families = bool(families)
        from app.services.vin_intelligence.providers.rules import model_aliases
        aliases = model_aliases().get(str(make.value).upper(), {})
        families |= {a for f in list(families) for a in aliases.get(f, ())}
        kind = ev.hard_value(facts, "vehicle_kind")
        year = facts.get("year")
        scope = {}
        try:
            candidates, scope = cat.gather(catalogue, makers_hint=[make.value], families=families, kind=kind,
                                           year=year.value if year else None, year_hard=bool(year and year.hard))
        except cat.CatalogueUnavailable as error:
            return self._result(decoded, UNAVAILABLE_STATUS, [], [], [], None, {"error": str(error)}, started)
        if not families:
            return self._result(decoded, PARTIAL, [], [], [], None, scope, started)
        configurations = decoded["configurations"]
        primary, other, excluded = resolver.resolve(facts, candidates, configurations)
        by_id = {c["source_modification_id"]: c for c in candidates}
        for field, value in (answers or {}).items():
            if field in qs.QUESTIONS and field != "year" and value not in (None, ""):
                keep = {c["source_modification_id"] for c in qs.apply_answer(field, value, [by_id[i["source_modification_id"]] for i in primary])}
                primary = [i for i in primary if i["source_modification_id"] in keep]
        pool = primary or other
        question = qs.next_question([by_id[i["source_modification_id"]] for i in pool], facts, answered=set(answers or {}))
        if primary or other:
            auto = resolver.automatic(facts, primary, other, True)
            status = RESOLVED if len(primary) == 1 and not other else AMBIGUOUS
            return self._result(decoded, status, primary, other, excluded, question, scope, started, automatic=auto)
        # Make and model recognised but nothing usable in Oracle: a catalogue gap, not "not found".
        status = CATALOGUE_GAP if (scope.get("models") or families) else PARTIAL
        return self._result(decoded, status, [], [], excluded, None, scope, started)

    def _result(self, decoded, status, primary, other, excluded, question, scope, started, automatic=False):
        facts = decoded.get("facts") or {}
        known = {k: f.to_dict() for k, f in facts.items()}
        conflicts = [f.to_dict() for f in facts.values() if f.status == "conflict"]
        missing = [k for k in ("manufacturer", "model_family", "year", "engine_code", "fuel", "power_kw", "drive",
                               "displacement_cc") if k not in facts]
        return {
            "contract": CONTRACT_VERSION, "vin": decoded["vin"], "status": status, "message": MESSAGES[status],
            "validation": decoded.get("validation"), "facts": known, "conflicts": conflicts, "missing": missing,
            "candidates": primary, "other_candidates": other, "excluded_count": len(excluded),
            "excluded": excluded[:200], "question": question, "automatic": bool(automatic),
            "can_add": status == RESOLVED and len(primary) == 1,
            "catalogue": {"models": scope.get("models", []), "modifications_scanned": scope.get("modifications", 0),
                          "complete": status not in (UNAVAILABLE_STATUS,), "error": scope.get("error")},
            "providers": decoded.get("providers", {}),
            "pattern_configurations": len(decoded.get("configurations") or []),
            "prefill": {"manufacturer": facts["manufacturer"].value if facts.get("manufacturer") and facts["manufacturer"].hard else None,
                        "model": (facts.get("model") or facts.get("model_family")).value
                        if (facts.get("model") or facts.get("model_family")) else None},
            "paid_requests": 0, "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        }
