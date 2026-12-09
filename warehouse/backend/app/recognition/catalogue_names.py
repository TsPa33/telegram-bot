"""Catalogue part names (English OEM catalogue vocabulary, e.g. Aleto card field «Назва в каталозі») -> canonical type.

English part names are head-final ("Temperature Controlled Seat Blower Motor" is a motor), so a name is matched by the
LONGEST phrase of the table that ends the name (whole words). A phrase maps to a canonical type, to "∅<name>" (a known
function without a Master type: never automatic) or to "-" (too generic to name a function: Switch, Bracket, Seal ...).
The table (data/recognition/catalogue_names_en_v1.tsv) was written from a development sample only; the benchmark sample
never contributed a phrase. The source name is always kept; the mapping is evidence with its rule, never a replacement.
"""
from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "data" / "recognition" / "catalogue_names_en_v1.tsv"
VERSION = "carpot.catalogue_names.en.v1.1"
# A one-word phrase ("bumper", "caliper", "antenna") names the part only when no word before it names ANOTHER object:
# "Lift Gate Bumper" is a rubber stop of the tailgate, not a bumper; "Front Bumper" and "Brake Caliper" stay what they say.
OBJECT_MODIFIERS = frozenset("""door doors gate liftgate lift tailgate hatch hood trunk deck lid seat mirror roof window glass engine
transmission bumper fender pillar console dash dashboard panel headlight headlamp lamp light wheel steering radiator battery tank
sunroof cowl sill license tow column visor belt pedal shift fuel oil coolant washer wiper exhaust intake axle hub knuckle grille
spoiler speaker antenna camera sensor switch harness bracket cover cap""".split())
POSITION_WORDS = frozenset("front rear left right upper lower inner outer lh rh fr rr l r center centre".split())
SUFFIX = re.compile(r"\s+-\s+[A-Za-z][A-Za-z \-]*\(([^)]*)\)\s*$")   # " - Volvo (31478556)"
WORD = re.compile(r"[a-z0-9]+")


def split_name(raw: str):
    """'Fuel Rail - Volvo (31478556)' -> ('Fuel Rail', 'Volvo', '31478556')."""
    raw = html.unescape(raw or "").strip()
    m = re.match(r"^(.*?)\s+-\s+([A-Za-z][A-Za-z \-]*?)\s*\(([^)]*)\)\s*$", raw)
    if m:
        return m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
    return raw, None, None


def words(text: str):
    t = (text or "").lower().replace("&", " and ").replace("-", " ").replace(".", " ")
    return tuple(WORD.findall(t))


class CatalogueNames:
    def __init__(self, path=FILE):
        text = Path(path).read_text(encoding="utf-8")
        self.sha256 = hashlib.sha256(text.encode()).hexdigest()
        self.rules = {}
        for line in text.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            phrase, target = line.split("\t")[:2]
            self.rules[words(phrase)] = target.strip()
        self.maxlen = max((len(k) for k in self.rules), default=0)

    def map(self, name: str):
        """-> dict(target, phrase, status) ; status: type | no_master_type | generic | unknown."""
        w = words(split_name(name)[0])
        while len(w) > 1 and w[-1] in POSITION_WORDS:
            w = w[:-1]            # "Splash Guards - Rear": a trailing position word is never the head
        for n in range(min(len(w), self.maxlen), 0, -1):
            tail = w[-n:]
            if n == 1 and set(w[:-1]) & OBJECT_MODIFIERS:
                continue          # compound name: the single head word belongs to another object
            if tail in self.rules:
                t = self.rules[tail]
                status = "generic" if t == "-" else "no_master_type" if t.startswith("∅") else "type"
                return dict(target=None if t == "-" else t, phrase=" ".join(tail), status=status, rule=f"{VERSION}:{' '.join(tail)}")
        return dict(target=None, phrase=None, status="unknown", rule=None)

    def fingerprint(self):
        return hashlib.sha256((VERSION + self.sha256).encode()).hexdigest()[:16]
