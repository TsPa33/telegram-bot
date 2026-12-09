"""Proposed canonical types (CP-01.8): functions the lexicon recognises as "∅<function>" that have no Master type.

The engine names such a function with a PROPOSED type (same id scheme as canonical_rules.type_record, so an approved type keeps
its id); the Master mapping of the result says PROPOSED until the owner approves the type through a change batch. Switching the
table off (Sources/engine flag) restores the previous behaviour exactly. The table is versioned: it is part of the version key.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "data" / "recognition" / "proposed_types_v2.tsv"
VERSION = "carpot.recognition.proposed_types.v2"


def load(path=FILE):
    from app.services.canonical_rules import type_record

    text = Path(path).read_text(encoding="utf-8")
    by_function, types = {}, {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("|")
        function, name, en, category, sub, family, role = (parts + [""] * 7)[:7]
        rec = type_record(name, category, sub, {"source": VERSION, "evidence": "recognised constructive function without a Master type; "
                                                                             "proposed, approved in principle, final approval pending"})
        rec.update(proposed=True, name_en=en, family=family, role=role)
        types[rec["id"]] = rec
        by_function[function] = rec["id"]
    return by_function, types, hashlib.sha256(text.encode("utf-8")).hexdigest()
