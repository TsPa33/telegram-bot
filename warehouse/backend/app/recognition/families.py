"""Constructive families of canonical types (data/recognition/type_families_v1.tsv). See that file for the semantics:
a family relates functions; it never makes two parts the same part, the same OEM or interchangeable."""
from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

from app.recognition import equivalents

FILE = Path(__file__).resolve().parents[1] / "data" / "recognition" / "type_families_v1.tsv"
VERSION = "carpot.recognition.type-families.v1"
SUBORDINATE = ("component", "kit", "repair_kit")


@lru_cache(maxsize=2)
def load(path=str(FILE)):
    text = Path(path).read_text(encoding="utf-8")
    member, prefer = {}, {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        fam, pref, name, role = line.split("|")[:4]
        member[equivalents.canonical(name)] = (fam, role)
        prefer[fam] = pref
    return member, prefer, hashlib.sha256(text.encode("utf-8")).hexdigest()


def relate(title_type, catalogue_type):
    """None when the two are not one family; else dict(family, winner, reason). Same canonical type -> not called."""
    member, prefer, _ = load()
    a, b = member.get(equivalents.canonical(title_type)), member.get(equivalents.canonical(catalogue_type))
    if not a or not b or a[0] != b[0]:
        return None
    fam = a[0]
    title_role, cat_role = a[1], b[1]
    if prefer[fam] == "catalogue" and not (cat_role in SUBORDINATE and title_role not in SUBORDINATE):
        winner, why = catalogue_type, "the catalogue's member wins in this family (exact OEM in a reliable catalogue)"
    else:
        winner, why = title_type, ("the catalogue names a kit / component of the seller's part or assembly" if cat_role in SUBORDINATE
                                   else "the catalogue's naming in this family is coarser; the seller's member is kept")
    return dict(family=fam, winner=winner, reason=why, title_role=title_role, catalogue_role=cat_role)


def fingerprint():
    return load()[2][:16]
