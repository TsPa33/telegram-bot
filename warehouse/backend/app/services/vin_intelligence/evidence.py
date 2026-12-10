"""Stage E: field-level evidence and conservative merging.

Every characteristic is an :class:`Observation` with its source, source version,
evidence type, reliability and independence group. Observations of one group
(e.g. ASTRA TAS + TARGA, which duplicate each other) never corroborate each other.
Facts derived from candidate configurations are never reported as confirmed.
"""
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from app.services.vin_intelligence import normalize as nz

# Evidence types (issue #634 §7.4), strongest first.
USER_CONFIRMED = "user_confirmed"
FACTORY_VIN = "factory_vin_data"           # factory/EPC record of this exact VIN (stored PartsBond, etc.)
EXACT_VIN = "exact_vin_record"             # any stored record of this exact VIN (registry, provider cache)
MANUFACTURER_RULE = "manufacturer_rule"    # documented, verified rule
DECODER = "vin_decoder"                    # NHTSA vPIC and other decoders
PATTERN_CONSENSUS = "pattern_consensus"    # every matched VIN-pattern configuration agrees
POSITIONAL = "positional_inference"        # data-derived position rule (ASTRA statistics)
PATTERN = "pattern_candidate"              # one of several pattern configurations: never a fact
CATALOGUE = "catalogue"                    # catalogue characteristics of a candidate
ASSUMPTION = "assumption"
UNVERIFIED_RULE = "unverified_rule"        # recorded, shown as a hint, never filters

HARD = 55                                  # minimum reliability for excluding a candidate

FIELDS = ("manufacturer", "model", "model_family", "generation", "vehicle_kind", "body", "year",
          "engine_code", "fuel", "electrification", "displacement_cc", "power_kw", "drive",
          "axles", "axle_configuration", "transmission", "cylinders")

LABELS = {"manufacturer": "Марка", "model": "Модель", "model_family": "Модельний ряд", "generation": "Покоління",
          "vehicle_kind": "Категорія", "body": "Тип кузова", "year": "Модельний рік", "engine_code": "Код двигуна",
          "fuel": "Пальне", "electrification": "Електрифікація", "displacement_cc": "Об'єм двигуна",
          "power_kw": "Потужність", "drive": "Привід", "axles": "Кількість осей",
          "axle_configuration": "Колісна формула", "transmission": "КПП", "cylinders": "Циліндри"}


@dataclass
class Observation:
    field: str
    value: object
    source: str
    evidence_type: str
    reliability: int
    group: str = ""                     # independence group; defaults to source
    raw: str = ""
    source_version: str = ""
    precision: float | None = None      # e.g. 100 (cc) for a nominal "2000"
    detail: dict = field(default_factory=dict)
    observed_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def __post_init__(self):
        self.group = self.group or self.source

    def to_dict(self):
        return asdict(self)


def same(field_name, a, b, pa=None, pb=None):
    """Value equivalence used for corroboration/conflict (not catalogue matching)."""
    if a is None or b is None:
        return None
    if field_name == "power_kw":
        return nz.power_compatible(a, b)
    if field_name == "displacement_cc":
        return nz.displacement_compatible(a, b, pa, pb)
    if field_name == "engine_code":
        return nz.engine_relation(a, b) in ("exact", "family")
    if field_name == "drive":
        return nz.drive_compatible(a, b)
    if field_name in ("model", "model_family"):
        return nz.model_key(a) == nz.model_key(b) or nz.model_family(a) == nz.model_family(b)
    if field_name == "electrification":
        if {a, b} <= {"hev_or_mhev", "hev", "mhev", "electrified"} or "electrified" in (a, b):
            return True
    return a == b


@dataclass
class Fact:
    field: str
    value: object
    status: str                          # confirmed | reported | consensus | inferred | conflict | hint
    reliability: int
    sources: list
    observations: list
    alternatives: list = field(default_factory=list)

    @property
    def hard(self):
        return self.status in ("confirmed", "reported", "consensus", "inferred") and self.reliability >= HARD

    def to_dict(self):
        return {"field": self.field, "label": LABELS.get(self.field, self.field), "value": self.value,
                "status": self.status, "reliability": self.reliability, "hard": self.hard,
                "sources": self.sources, "alternatives": self.alternatives,
                "observations": [o.to_dict() for o in self.observations]}


def merge(observations):
    """Facts per field. A conflict needs two values from different groups that are both
    at least decoder-grade; a weaker contradicting value is kept as an alternative."""
    by_field = {}
    for o in observations:
        if o.field in FIELDS and o.value not in (None, "", []):
            by_field.setdefault(o.field, []).append(o)
    facts = {}
    for name, items in by_field.items():
        usable = [o for o in items if o.evidence_type != UNVERIFIED_RULE]
        if not usable:
            best = max(items, key=lambda o: o.reliability)
            facts[name] = Fact(name, best.value, "hint", 0, sorted({o.source for o in items}), items)
            continue
        # cluster equivalent values; best reliability per independence group
        clusters = []
        for o in sorted(usable, key=lambda o: -o.reliability):
            for c in clusters:
                if same(name, c[0].value, o.value, c[0].precision, o.precision):
                    c.append(o)
                    break
            else:
                clusters.append([o])

        def strength(c):
            groups = {}
            for o in c:
                groups[o.group] = max(groups.get(o.group, 0), o.reliability)
            top = max(groups.values())
            return min(100, top + 5 * (len(groups) - 1)), len(groups)
        clusters.sort(key=lambda c: strength(c), reverse=True)
        best = clusters[0]
        score, _ = strength(best)
        lead = max(best, key=lambda o: (o.reliability, o.precision is None))
        rivals = [c for c in clusters[1:] if max(o.reliability for o in c) >= 50
                  and {o.group for o in c} - {o.group for o in best}]
        user = [o for o in best if o.evidence_type == USER_CONFIRMED]
        if user:
            status = "confirmed"
        elif rivals and max(o.reliability for c in rivals for o in c) >= score - 10:
            status = "conflict"
        elif score < 40:
            status = "hint"                      # weak signal (e.g. an internally inconsistent decoder field)
        elif lead.evidence_type in (FACTORY_VIN, EXACT_VIN) and score >= 80:
            status = "confirmed"
        elif lead.evidence_type == PATTERN_CONSENSUS:
            status = "consensus"
        elif lead.evidence_type == POSITIONAL:
            status = "inferred"
        else:
            status = "reported"
        facts[name] = Fact(name, lead.value, status, score, sorted({o.source for o in best}),
                           [o for c in clusters for o in c],
                           alternatives=[{"value": c[0].value, "sources": sorted({o.source for o in c}),
                                          "reliability": max(o.reliability for o in c)} for c in clusters[1:]])
    return facts


def hard_value(facts, name):
    f = facts.get(name)
    return f.value if f and f.hard else None
