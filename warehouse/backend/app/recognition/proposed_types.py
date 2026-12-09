"""Proposed canonical types (CP-01.8): functions the lexicon recognises as "∅<function>" that have no Master type.

The engine names such a function with a PROPOSED type (same id scheme as canonical_rules.type_record, so an approved type keeps
its id); the Master mapping of the result says PROPOSED until the owner approves the type through a change batch. Switching the
table off (Sources/engine flag) restores the previous behaviour exactly. The table is versioned: it is part of the version key.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "data" / "recognition" / "proposed_types_v1.tsv"
VERSION = "carpot.recognition.proposed_types.v1"


def load(path=FILE):
    from app.services.canonical_rules import type_record

    text = Path(path).read_text(encoding="utf-8")
    by_function, types = {}, {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        function, name, category, sub = line.split("|")[:4]
        rec = type_record(name, category, sub, {"source": VERSION, "evidence": "recognised constructive function without a Master type; "
                                                                             "proposed, not approved"})
        rec["proposed"] = True
        types[rec["id"]] = rec
        by_function[function] = rec["id"]
    return by_function, types, hashlib.sha256(text.encode("utf-8")).hexdigest()
