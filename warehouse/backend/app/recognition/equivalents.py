"""Type equivalence groups (duplicates in the canonical vocabulary). Comparison only; ids are never merged here."""
from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "data" / "recognition" / "type_equivalents_v1.tsv"


@lru_cache(maxsize=2)
def load(path=str(FILE)):
    text = Path(path).read_text(encoding="utf-8")
    rep = {}
    groups = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        names = [x.strip() for x in line.split("|") if x.strip()]
        for name in names:
            if name in rep:
                raise ValueError(f"type in two equivalence groups (line {n}): {name}")
            rep[name] = names[0]
        groups.append(names)
    return rep, groups, hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(name: str) -> str:
    return load()[0].get(name, name)


def validate(type_names):
    return sorted({n for g in load()[1] for n in g if n not in type_names})
