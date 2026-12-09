"""CarPot OEM Registry (OEM First): one record per manufacturer-scoped OEM, reused by every offer and every client.

A record keeps what catalogues say about the number itself, never what one seller wrote in a title:
  * identity: scope (VOLVO, VAG, HONDA ...), the code as normalised by oem.code_of, the raw spellings seen;
  * catalogue facts: original catalogue name (language kept), Ukrainian canonical type, category, construction attributes,
    catalogue replacements (directed: this number -> current number), known applications (as the source states them),
    image metadata (never image bytes, never displayed before rights are confirmed);
  * evidence: every source that contributed, with its own reference, version and retrieval date;
  * status: CONFIRMED (a person or two independent catalogue sources agree), CATALOGUE (one catalogue source names the
    function), CANDIDATE (a catalogue name exists but no type mapping), CONFLICT (catalogue sources disagree),
    UNRESOLVED (no catalogue fact yet: the lookup queue), REJECTED (not a part number of this make).

Rules:
  * a registry type is evidence about the NUMBER; a confirmed number is not a confirmed fitment for a VIN or modification;
  * sources are kept apart: an Oracle PRD, an EPC node and a shop catalogue name are different evidence, never merged;
  * data fetched once and allowed to be reused is stored here and never fetched again per offer or per client;
  * the registry is pure data: building it from the database (knowledge.py) or from files (oem_first.py) is separate.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

VERSION = "carpot.oem.registry.v1"
STATUSES = ("CONFIRMED", "CATALOGUE", "CANDIDATE", "CONFLICT", "UNRESOLVED", "REJECTED")
TYPE_STATUSES = ("CONFIRMED", "CATALOGUE")       # statuses whose type may decide an offer


@dataclass
class Evidence:
    source: str                 # aleto_card | oracle_tecdoc | partsbond_epc | master_catalogue | human | ...
    ref: str                    # source-specific reference (article id, car_id+PRD, EPC node, decision id)
    name: str | None = None     # what the source calls the part, in the source's language
    lang: str | None = None
    type_name: str | None = None    # canonical type this evidence maps to (None = mapping unknown)
    mapping: str | None = None      # how the name was mapped (rule id), for audit
    replacement: str | None = None  # the number the source shows as current, if different
    retrieved_at: str | None = None
    source_version: str | None = None
    reusable: bool = True
    function: str | None = None     # what the part IS per this source: a canonical type, or "∅<function>" without a Master
                                    # type; set only when the source names it reliably (never for generic names)
    support: int = 1                # independent supporters inside the source (e.g. distinct Oracle suppliers)


@dataclass
class RegistryEntry:
    key: str                     # SCOPE:CODE
    scope: str
    code: str
    raw: list = field(default_factory=list)
    catalog_name: str | None = None
    uk_name: str | None = None
    type_name: str | None = None
    type_id: str | None = None
    category: str | None = None
    subcategory: str | None = None
    attributes: dict = field(default_factory=dict)
    replacements: list = field(default_factory=list)     # [{"code", "relation", "source"}]
    applications: list = field(default_factory=list)     # [{"source", "models", "years", "level"}] - never VIN fitment
    images: list = field(default_factory=list)           # metadata only
    evidence: list = field(default_factory=list)         # [Evidence]
    status: str = "UNRESOLVED"
    reason: str = ""

    def to_dict(self):
        d = asdict(self)
        return d


def decide(entry: RegistryEntry) -> RegistryEntry:
    """Status and type of an entry from its evidence. Deterministic; a human decision outranks every catalogue."""
    human = [e for e in entry.evidence if e.source == "human"]
    if human:
        last = human[-1]
        if last.type_name:
            entry.type_name, entry.status, entry.reason = last.type_name, "CONFIRMED", f"confirmed by a person ({last.ref})"
        else:
            entry.type_name, entry.status, entry.reason = None, "REJECTED", f"rejected by a person ({last.ref})"
        return entry
    named = [e for e in entry.evidence if e.type_name]
    types = {}
    for e in named:
        types.setdefault(_canon(e.type_name), set()).add(e.source)
    if len(types) > 1:
        entry.type_name, entry.status = None, "CONFLICT"
        entry.reason = "catalogue sources name different functions: " + "; ".join(f"{t} ({', '.join(sorted(s))})" for t, s in sorted(types.items()))
        return entry
    if types:
        (t, srcs), = types.items()
        entry.type_name = next(e.type_name for e in named if _canon(e.type_name) == t)
        entry.status = "CONFIRMED" if len(srcs) >= 2 else "CATALOGUE"
        entry.reason = f"{len(srcs)} independent catalogue source(s): {', '.join(sorted(srcs))}"
        return entry
    if any(e.name for e in entry.evidence):
        entry.status, entry.reason = "CANDIDATE", "a catalogue names the part, no canonical type mapping yet"
        return entry
    entry.status, entry.reason = "UNRESOLVED", "no catalogue fact yet"
    return entry


def _canon(name):
    from app.recognition import equivalents
    return equivalents.canonical(name)


class OemRegistry:
    """Read-only snapshot used by the engine. Built from the database or from files; keyed by SCOPE:CODE."""

    def __init__(self, entries=(), *, version=VERSION, source_versions=None):
        self.entries = {e.key: e for e in entries}
        self.version = version
        self.source_versions = dict(source_versions or {})
        self._fp = None

    def get(self, key):
        return self.entries.get(key)

    def function_of(self, entry):
        """The function the catalogue sources name for the number (type or ∅<function>), or None when unclear/contested."""
        funcs = {}
        for ev in entry.evidence:
            f = ev.function or ev.type_name
            if f and ev.source != "human":
                funcs.setdefault(_canon(f) if not f.startswith("∅") else f.lower(), f)
        return next(iter(funcs.values())) if len(funcs) == 1 else None

    def lookup(self, keys):
        """The single entry that decides, or a conflict when several numbers of one offer name different functions."""
        found = [self.entries[k] for k in keys if k in self.entries]
        typed = [e for e in found if e.status in TYPE_STATUSES and e.type_name]
        names = {_canon(e.type_name) for e in typed}
        if len(names) > 1:
            return dict(status="CONFLICT", entries=[e.key for e in typed], reason="numbers of one offer name different functions")
        if typed:
            best = sorted(typed, key=lambda e: TYPE_STATUSES.index(e.status))[0]
            return dict(status=best.status, key=best.key, type_name=best.type_name, catalog_name=best.catalog_name,
                        function=best.type_name, replacements=best.replacements, sources=sorted({ev.source for ev in best.evidence}),
                        reason=best.reason)
        if found:
            funcs = {self.function_of(e) for e in found} - {None}
            e = found[0]
            return dict(status=e.status, key=e.key, type_name=None, catalog_name=e.catalog_name,
                        function=next(iter(funcs)) if len(funcs) == 1 else None, replacements=e.replacements,
                        sources=sorted({ev.source for ev in e.evidence}), reason=e.reason)
        return {}

    def fingerprint(self):
        if self._fp is None:
            payload = sorted((k, e.status, e.type_name or "", e.catalog_name or "") for k, e in self.entries.items())
            self._fp = hashlib.sha256(json.dumps([self.version, self.source_versions, payload], ensure_ascii=False).encode()).hexdigest()[:16]
        return self._fp

    def __len__(self):
        return len(self.entries)
