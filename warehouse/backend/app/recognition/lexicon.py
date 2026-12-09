"""Versioned functional lexicon (data/recognition/lexicon_v1.txt) and its matcher.

A rule names one function by stems that must all appear in the title (prefix match on folded tokens), optionally
the first function word, and stems that cancel it. The target is an existing canonical type or an explicit
"no Master type" (∅name), which is a deliberate abstention with a proposal for the Master Catalogue.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.recognition.normalize import fold

FILE = Path(__file__).resolve().parents[1] / "data" / "recognition" / "lexicon_v1.txt"
# Function words that never start a function: skipped when the "first" condition is checked.
LEAD_SKIP = frozenset(fold(w) for w in "б в у з на для під под та и і з із новий новая новый оригинал оригінал".split())


@dataclass(frozen=True)
class Rule:
    id: str
    groups: tuple            # tuple of tuples of stems ("=x" exact)
    first: tuple             # stems for the first function token, () = none
    none: tuple
    target: str              # type name or "∅name"
    kind: str
    line: int

    @property
    def no_type(self):
        return self.target.startswith("∅")

    @property
    def specificity(self):
        return len(self.groups) + (1 if self.first else 0)


@dataclass
class Lexicon:
    version: str
    rules: list = field(default_factory=list)
    sha256: str = ""

    def match(self, toks):
        """All rules that fire on the folded tokens, most specific first."""
        first = next((t for t in toks if t not in LEAD_SKIP and not t.isdigit()), "")
        hits = []
        for r in self.rules:
            if r.first and not _any(first, r.first):
                continue
            if r.none and any(_any(t, r.none) for t in toks):
                continue
            if all(any(_any(t, g) for t in toks) for g in r.groups):
                hits.append(r)
        hits.sort(key=lambda r: (-r.specificity, r.line))
        return hits


def _any(token, stems):
    for s in stems:
        if s[0] == "=":
            if token == s[1:]:
                return True
        elif token.startswith(s):
            return True
    return False


def _stems(text):
    return tuple(fold(s) if not s.startswith("=") else "=" + fold(s[1:]) for s in text.split("/") if s)


def parse(text, version="carpot.recognition.lexicon.v1"):
    rules, ids = [], set()
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 6:
            raise ValueError(f"lexicon line {n}: 6 columns expected")
        rid, groups, first, none, target, kind = parts
        if rid in ids:
            raise ValueError(f"lexicon line {n}: repeated id {rid}")
        if kind not in ("part", "assembly", "kit", "consumable"):
            raise ValueError(f"lexicon line {n}: kind {kind}")
        ids.add(rid)
        rules.append(Rule(rid, tuple(_stems(g) for g in groups.split()), () if first in ("", "-") else _stems(first),
                          () if none in ("", "-") else _stems(none), target, kind, n))
    return Lexicon(version, rules, hashlib.sha256(text.encode("utf-8")).hexdigest())


@lru_cache(maxsize=4)
def load(path=str(FILE)):
    text = Path(path).read_text(encoding="utf-8")
    version = next((l[1:].split("—")[0].strip() for l in text.splitlines() if l.startswith("#")), "carpot.recognition.lexicon.v1")
    return parse(text, version)


def validate(lexicon, type_names):
    """Every typed target must be an existing canonical type name."""
    return sorted({r.target for r in lexicon.rules if not r.no_type and r.target not in type_names})
