"""Provider names -> the current CarPot Master. No new Master, no new type: what has no type stays visibly unresolved.

A translated name alone never confirms a function. "confirmed" needs an independent source that names the same OEM
number: the CarPot catalogue, Oracle or used offers recognised by the shared classifier. A reviewed name rule gives a
candidate. Rules and licensed names live in the private package, not in the repository.
"""
import re
from collections import Counter, defaultdict

from app.partsbond import PartsBondError
from app.price_engine.matching import parse
from app.services.constructive_engine import master

CONFIRMED, CANDIDATE, UNRESOLVED, EXCLUDED = "confirmed", "candidate", "unresolved", "excluded_from_sale"
# why a row is not something a dismantler receives as a separate part
EXCLUDED_CLASSES = {"fastener": "кріплення", "connector": "роз’єми, клеми та фіксатори проводки", "consumable": "витратні матеріали",
                    "seal": "прокладки та ущільнення", "software": "програмне забезпечення", "service": "службові записи та роботи",
                    "accessory": "аксесуари, яких немає в заводській комплектації"}
KIND_CLASS = {"fastener": "fastener", "seal": "seal", "service_kit": "kit"}
BODY_SEALS = re.compile(r"^Ущільнювач ")  # door, bonnet and glass weatherstrips are sold used; gaskets and rings are not


def read_rows(text, separator, columns):
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip() and not line.startswith("#"):
            row = line.split(separator)
            if len(row) != columns:
                raise PartsBondError(f"Правила зіставлення: рядок {number} має {len(row)} полів замість {columns}")
            yield row


class Rules:
    def __init__(self, names_text="", offers_text=""):
        self.types = master()["types"]
        self.by_name = {t["name"]: i for i, t in self.types.items() if t["status"] == "accepted"}
        self.names = [(re.compile(a), re.compile(b, re.I), self._target(c)) for a, b, c in read_rows(names_text, "~", 3)]
        self.offers = [(re.compile(line.rsplit("|", 1)[0]), self._target(line.rsplit("|", 1)[1])) for line in offers_text.splitlines()
                       if line.strip() and not line.startswith("#")]

    def _target(self, text):
        """('type', id) | ('gap', proposed name) | ('class', excluded class)"""
        text = text.strip()
        if text[:1] == "+":
            return "gap", text[1:]
        if text[:1] == "!":
            if text[1:] not in EXCLUDED_CLASSES:
                raise PartsBondError(f"Невідомий клас {text}")
            return "class", text[1:]
        if text not in self.by_name:
            raise PartsBondError(f"У чинному Master немає типу «{text}»")
        return "type", self.by_name[text]

    def by_label(self, base, context):
        base = re.sub(r"\s+", " ", base).strip().casefold()
        return next((target for name, where, target in self.names if name.fullmatch(base) and (not where.pattern or where.match(context))), None)

    def by_title(self, title):
        title = re.sub(r"\s+", " ", title).strip().casefold()
        return next((target for start, target in self.offers if start.match(title)), None)


class Evidence:
    """OEM -> functions named by independent sources."""

    def __init__(self):
        self.targets = defaultdict(Counter)
        self.sources = defaultdict(set)

    def add(self, code, target, source):
        if code and target:
            self.targets[code][target] += 1
            self.sources[code].add(source)

    def add_type(self, code, type_id, source):
        m = master()
        type_id = m["resolve"].get(type_id, type_id)
        if type_id in m["types"]:
            self.add(code, ("type", type_id), source)

    def add_offers(self, offers, rules, *, manufacturer, model, codes):
        """offers: title, oem, article, paths. Only the numbers of this catalogue are looked at."""
        for offer in offers:
            own = {re.sub(r"\W", "", c).upper() for c in re.split(r"[,;/\s]+", str(offer.get("oem") or ""))} & codes
            if not own:
                continue
            parsed = parse(dict(title=offer["title"], oem=offer["oem"], article=offer.get("article", ""), paths=offer.get("paths") or []),
                           manufacturer, model)
            found = parsed["head"] or (next(iter(parsed["types"])) if len(parsed["types"]) == 1 else None)
            for code in own:
                if found and master()["resolve"].get(found, found) in rules.types:
                    self.add_type(code, found, "used_offer")
                else:
                    self.add(code, rules.by_title(offer["title"]), "used_offer")


def as_mapping(target, status, basis, rules, sources=()):
    kind, value = target
    out = dict(status=status, basis=basis, type_id=None, name=None, proposed=None, part_class=None, sources=sorted(sources))
    if kind == "class":
        return {**out, "status": EXCLUDED, "part_class": value}
    if kind == "gap":
        # the function is known, the Master has no type for it: an administrator decides, nothing is created here
        return {**out, "status": UNRESOLVED, "proposed": value, "name": value, "part_class": "component"}
    entry = rules.types[value]
    part_class = KIND_CLASS.get(entry["kind"], entry["kind"])
    if part_class == "seal" and BODY_SEALS.match(entry["name"]):
        part_class = "component"
    out.update(type_id=value, name=entry["name"], part_class=part_class)
    return {**out, "status": EXCLUDED} if part_class in EXCLUDED_CLASSES else out


def map_occurrence(row, context, evidence, rules):
    """Function of one catalogue row."""
    found = evidence.targets.get(row["oem"]) if row["oem"] else None
    label = rules.by_label(row["base"], context)
    if found:
        sources = evidence.sources[row["oem"]]
        if len(found) == 1:
            return as_mapping(next(iter(found)), CONFIRMED, "oem", rules, sources)
        if label in found:
            return as_mapping(label, CONFIRMED, "oem_and_name", rules, sources)
        return {**as_mapping(found.most_common(1)[0][0], CANDIDATE, "conflicting_sources", rules, sources), "conflict": True}
    if label:
        return as_mapping(label, CANDIDATE, "name", rules)
    return dict(status=UNRESOLVED, basis=None, type_id=None, name=None, proposed=None, part_class=None, sources=[])


def agreement(rows, evidence, rules, contexts):
    """How often a name rule alone gives the function that an independent source confirms: the price of trusting names."""
    same = other = 0
    for code, row in {r["oem"]: r for r in rows if r["oem"]}.items():
        found, label = evidence.targets.get(code), rules.by_label(row["base"], contexts[row["node"]])
        if found and label:
            same, other = same + (label in found), other + (label not in found)
    return dict(checked=same + other, same=same, share=round(same / (same + other), 3) if same + other else None)
