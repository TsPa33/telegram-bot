"""Stage G: smart questions.

The next question is the characteristic with the best expected reduction of the
candidate list, weighted by how easy it is for a person to answer. A question is
never asked if its answer is already reliably known, or if it does not split the
candidates. Every question offers «Не знаю».
"""
from collections import defaultdict

from app.services.vin_intelligence import normalize as nz
from app.services.vin_intelligence.resolver import parse

# field: (label, ease 0..1). Engine codes are precise but harder for a person.
QUESTIONS = {
    "power_kw": ("Уточніть потужність двигуна", 1.0),
    "fuel": ("Уточніть тип пального", 1.0),
    "electrification": ("Чи є автомобіль гібридом?", 0.95),
    "drive": ("Уточніть привід", 0.9),
    "displacement_cc": ("Уточніть об'єм двигуна", 0.85),
    "axle_configuration": ("Уточніть колісну формулу", 0.8),
    "body": ("Уточніть тип кузова / шасі", 0.8),
    "year": ("Уточніть рік випуску", 0.75),
    "engine_code": ("Уточніть код двигуна", 0.6),
}
_FUEL_UA = {"petrol": "Бензин", "diesel": "Дизель", "electric": "Електро", "lpg": "Газ (LPG)", "cng": "Метан (CNG)"}
_DRIVE_UA = {"FWD": "Передній (FWD)", "RWD": "Задній (RWD)", "AWD": "Повний (AWD/4WD)"}
_BODY_UA = {"tractor": "Сідельний тягач", "chassis": "Шасі", "tipper": "Самоскид", "flatbed": "Бортовий"}


def _values(field, candidate):
    s = parse(candidate)
    if field == "power_kw":
        return [round(p) for p in s["power_kw"]] or [None]
    if field == "engine_code":
        return sorted(s["engine_codes"]) or [None]
    if field == "displacement_cc":
        return [int(round(s["displacement"][0] / 100.0)) * 100] if s["displacement"] else [None]
    if field == "electrification":
        return ["yes" if s["electrified"] else "no"]
    if field == "year":
        start, end = s["period"]
        return [f"{start}–{end or ''}"] if start else [None]
    key = {"fuel": "fuel", "drive": "drive", "axle_configuration": "axle_configuration", "body": "body"}[field]
    return [s[key]]


def label(field, value):
    if value is None:
        return "Не вказано в каталозі"
    if field == "power_kw":
        return f"{value} кВт / {round(value / 0.73549875)} к.с."
    if field == "displacement_cc":
        return f"{value / 1000:.1f} л"
    if field == "fuel":
        return _FUEL_UA.get(value, value)
    if field == "drive":
        return _DRIVE_UA.get(value, value)
    if field == "body":
        return _BODY_UA.get(value, value)
    if field == "electrification":
        return "Так, гібрид" if value == "yes" else "Ні"
    return str(value)


def next_question(candidates, facts, answered=()):
    """Return the best question or None (0-1 candidate, or nothing splits)."""
    if len(candidates) < 2:
        return None
    best, best_score = None, 0.0
    n = len(candidates)
    for field, (text, ease) in QUESTIONS.items():
        if field in answered:
            continue
        f = facts.get(field)
        if f and f.hard and f.status != "conflict":
            continue                                  # already reliably known: never ask again
        groups = defaultdict(list)
        for c in candidates:
            for v in set(_values(field, c)):
                groups[v].append(c["source_modification_id"])
        known = {v: ids for v, ids in groups.items() if v is not None}
        if len(known) < 2:
            continue                                  # does not split: pointless question
        unknown = len(groups.get(None, []))
        # expected remaining candidates after the answer (unknown values stay in every group)
        expected = sum(len(ids) * (len(ids) + unknown) for ids in known.values()) / max(1, sum(len(i) for i in known.values()))
        reduction = 1 - expected / n
        score = reduction * ease
        if score > best_score + 1e-9:
            options = [{"value": v, "label": label(field, v), "candidates": sorted(ids)}
                       for v, ids in sorted(known.items(), key=lambda kv: str(kv[0]))]
            options.append({"value": None, "label": "Не знаю", "candidates": sorted(c["source_modification_id"] for c in candidates)})
            best, best_score = {"field": field, "question": text, "options": options,
                                "expected_remaining": round(expected, 2)}, score
    return best


def apply_answer(field, value, candidates):
    """Keep candidates compatible with the user's answer (None = «Не знаю»: no change)."""
    if value is None:
        return candidates
    kept = []
    for c in candidates:
        values = _values(field, c)
        if None in values or any(_match(field, value, v) for v in values):
            kept.append(c)
    return kept


def _match(field, answer, value):
    if field == "power_kw":
        return nz.power_compatible(float(answer), float(value))
    if field == "displacement_cc":
        return abs(int(answer) - int(value)) <= 50
    return str(answer) == str(value)
