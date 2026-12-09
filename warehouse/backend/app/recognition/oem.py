"""OEM Resolver: keep what the seller wrote, produce a conservative manufacturer-scoped key, flag doubtful numbers.

Rules (deliberately not the aggressive data_engine.normalize_oem):
  * the raw string is always kept;
  * only formatting characters are removed: spaces, dots, hyphens, slashes between digit groups; case is folded;
  * leading zeros are significant and never stripped (data_engine drops them when >= 6 digits remain, which can
    merge two different numbers);
  * several numbers in one field are split only on explicit separators (",", ";", "|", " / ", newline);
  * the identity of an OEM is (manufacturer scope, code); the same digits under another make are another number;
  * a number in the format of another make, or of a known aftermarket supplier, is flagged, never rejected silently;
  * a cross-reference / supersession is a directed relation with a source; it never merges two codes.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

VERSION = "carpot.recognition.oem.v1"
SPLIT = re.compile(r"\s*[,;|\n]\s*|\s+/\s+")
FORMATTING = re.compile(r"[\s.\-_/]+")

# Formats per OEM scope. A make belongs to a scope (VW group shares part numbers across makes).
SCOPE = {"VOLVO": "VOLVO", "POLESTAR": "VOLVO", "AUDI": "VAG", "VOLKSWAGEN": "VAG", "VW": "VAG", "SKODA": "VAG", "SEAT": "VAG",
         "CUPRA": "VAG", "PORSCHE": "VAG", "BMW": "BMW", "MINI": "BMW", "TOYOTA": "TOYOTA", "LEXUS": "TOYOTA", "HONDA": "HONDA",
         "ACURA": "HONDA", "RENAULT": "RENAULT", "DACIA": "RENAULT", "NISSAN": "NISSAN", "MERCEDES-BENZ": "MB", "MERCEDES": "MB",
         "DAF": "DAF", "ALFA ROMEO": "FCA", "FIAT": "FCA", "JEEP": "FCA"}
FORMATS = {
    "VOLVO": re.compile(r"^(?:\d{8}|\d{7}|3\d{7}[A-Z]?)$"),
    "VAG": re.compile(r"^(?:[0-9][0-9A-Z]{2}\d{6}[A-Z]{0,3}|WHT\d{6}[A-Z]?|N\d{6,8}|G\s?\d{6}[A-Z0-9]{0,3}|[0-9A-Z]{3}\d{3}\d{3}[A-Z]{0,3}[0-9]{0,3})$"),
    "BMW": re.compile(r"^\d{11}$|^\d{7}$"),
    "TOYOTA": re.compile(r"^\d{5}[0-9A-Z]{5}(?:[0-9A-Z]{2})?$"),
    "HONDA": re.compile(r"^\d{5}[A-Z0-9]{3}[A-Z0-9]{3,5}$"),
    "RENAULT": re.compile(r"^(?:\d{9,10}[A-Z]?|82\d{8})$"),
    "NISSAN": re.compile(r"^[0-9A-Z]{5}[0-9A-Z]{5}$"),
    "MB": re.compile(r"^A?\d{10,12}$"),
    "DAF": re.compile(r"^\d{6,7}$"),
    "FCA": re.compile(r"^\d{8,10}$"),
}
# Article formats of aftermarket suppliers (Bosch, Hella, Mann, Mahle, ...): such a number is not an OEM of the car maker.
AFTERMARKET = re.compile(r"^(?:0?986\d{6}|0?280\d{6}|F0\d{2}\d{6}|6P[PTDX]\d{6,9}|1J[0-9A-Z]\d{6}|OX\d{2,4}[A-Z]?|HU\d{3,4}[A-Z]?|"
                         r"LX\d{3,4}|C\d{4,5}|W\d{3,4}|CU\d{4}|KL\d{2,4}|GDB\d{3,4}|DF\d{4}|SKF[A-Z0-9]+|VKM[A-Z0-9]+)$")
NOT_A_NUMBER = re.compile(r"^(?:\d{1,4}|[A-Z]{1,4}|(?:19|20)\d{2}(?:\d{2})?|\+?380\d{9}|0\d{9})$")


@dataclass
class OemEntry:
    raw: str
    code: str
    scope: str
    key: str
    format_ok: bool | None
    flags: list = field(default_factory=list)


def code_of(raw: str) -> str:
    text = unicodedata.normalize("NFKC", raw or "").strip().upper()
    return FORMATTING.sub("", text)


def scope_of(make: str) -> str:
    return SCOPE.get((make or "").strip().upper(), (make or "UNKNOWN").strip().upper() or "UNKNOWN")


def parse(raw: str, make: str = "") -> list[OemEntry]:
    """Every number written in one OEM field, each scoped to the offer's make."""
    raw = "" if raw is None else str(raw)
    scope = scope_of(make)
    out = []
    pieces = [p for p in SPLIT.split(raw.strip()) if p.strip()] if raw.strip() else []
    for piece in pieces:
        code = code_of(piece)
        flags = []
        if not code:
            continue
        if NOT_A_NUMBER.match(code):
            flags.append("not_a_part_number")
        if AFTERMARKET.match(code):
            flags.append("aftermarket_article_format")
        fmt = FORMATS.get(scope)
        ok = bool(fmt.match(code)) if fmt else None
        if fmt and not ok:
            flags.append("format_not_of_make")
            others = sorted(s for s, f in FORMATS.items() if s != scope and f.match(code))
            if others:
                flags.append("format_of:" + ",".join(others))
        if code != code_of(piece.replace(" ", "")):
            flags.append("formatting_removed")
        if len(pieces) > 1:
            flags.append("one_of_several")
        out.append(OemEntry(raw=piece, code=code, scope=scope, key=f"{scope}:{code}", format_ok=ok, flags=flags))
    return out


def usable(entry: OemEntry) -> bool:
    return not {"not_a_part_number", "aftermarket_article_format"} & set(entry.flags)


def relation(source_code: str, target_code: str, *, scope: str, kind: str, source: str, direction: str = "replaced_by",
             applicability: str = "unknown") -> dict:
    """A directed relation (supersession / cross-reference) between two scoped codes. Never an identity."""
    if kind not in ("supersession", "cross_reference", "alternative"):
        raise ValueError(kind)
    return dict(source=f"{scope}:{code_of(source_code)}", target=f"{scope}:{code_of(target_code)}", kind=kind, direction=direction,
                evidence_source=source, applicability=applicability, identity=False)
