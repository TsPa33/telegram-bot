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
VERSION = "carpot.catalogue_names.en.v1"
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
        for n in range(min(len(w), self.maxlen), 0, -1):
            tail = w[-n:]
            if tail in self.rules:
                t = self.rules[tail]
                status = "generic" if t == "-" else "no_master_type" if t.startswith("∅") else "type"
                return dict(target=None if t == "-" else t, phrase=" ".join(tail), status=status, rule=f"{VERSION}:{' '.join(tail)}")
        return dict(target=None, phrase=None, status="unknown", rule=None)

    def fingerprint(self):
        return self.sha256[:16]
