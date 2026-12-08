"""Attribute Extractor: constructive attributes stated in the title. Missing = "unknown", contradictory = conflict.

Nothing is inferred from vehicle equipment: "водійське" is recorded as a role, never turned into a side (left- and
right-hand drive markets exist); a rear pillar is "rear", never C or D unless the letter is written.
"""
from __future__ import annotations

import re

from app.recognition.normalize import fold, tokens

VERSION = "carpot.recognition.attributes.v1"
UNKNOWN = "unknown"


def _f(words):
    return tuple(fold(w) for w in words.split())


# Stems (prefix match on folded tokens). Ukrainian and Russian forms meet after folding.
SIDE = {"left": _f("лів лев left lh"), "right": _f("прав right rh")}
POSITION = {"front": _f("передн =перед front"), "rear": _f("задн =зад rear")}
VERTICAL = {"upper": _f("верхн upper"), "lower": _f("нижн lower")}
DEPTH = {"inner": _f("внутрішн внутрен inner"), "outer": _f("зовнішн наружн outer")}
CENTER_RE = re.compile(fold(r"(?:центральн|center)\w*\b(?!\s+(?:замк|замок|консол|стійк|стойк|тунел|блок|ковпач|дисплей|монитор|монітор|підлокіт))"))
SIDE_EXACT_SKIP = {fold("правка")}
PILLAR = _f("стійк стойк pillar")
DOOR = _f("двер")
TAILGATE = _f("багажн")
DRIVER = _f("водійськ водительск водія водител")
PASSENGER = _f("пасажирськ пассажирск пасажира пассажира")
ASSEMBLY = ("у зборі", "в зборі", "в сборе", "у сборе", "зібран", "assembly", "assy", "complete")
BARE = _f("голий голая голый")
KIT = re.compile(r"\b(комплект|к-т|набір|набор|kit|set)\b|\b\d+\s*(шт|pcs)\b", re.I)
ENGINE_CODE = re.compile(r"\b((?:b|d)\d{4}[a-z]\d{0,3}|[a-z]{3,4}\d?|[a-z]\d{2}[a-z]\d{2}[a-z0-9]{0,3})\b", re.I)
FUEL = {"petrol": _f("бензин petrol tfsi tsi gasoline"), "diesel": _f("дизел diesel tdi crdi"),
        "hybrid": _f("hybrid гібрид гибрид phev hev mhev")}
DRIVE = {"awd": _f("awd 4wd 4x4 quattro 4matic xdrive повнопривід полный"), "fwd": _f("fwd передньопривід"), "rwd": _f("rwd")}
TRANSMISSION = {"automatic": _f("акпп автомат dsg tiptronic at tg81sc tg81fc"), "manual": _f("мкпп механік механик mt")}
BODY = {"sedan": _f("седан sedan"), "wagon": _f("універсал универсал wagon estate"), "hatchback": _f("хетчбек хэтчбек hatchback"),
        "suv": _f("кросовер кроссовер suv позашляховик")}
RESTYLE = {"facelift": _f("рест рестайл рестайлінг facelift"), "pre_facelift": _f("дорест дорестайл")}
MARKET = {"usa": _f("usa сша америк"), "europe": _f("europe європ европ eu"), "canada": _f("canada канад"),
          "china": _f("china китай"), "korea": _f("korea корея")}
YEARS = re.compile(r"(?<!\d)(\d{2})\s*[-–]\s*(\d{2})(?!\d)")
SEAT_ROW = re.compile(r"(\d)\s*(?:-?\s*(?:й|го|ий))?\s*ряд", re.I)


def _has(toks, stems):
    return any((t == s[1:]) if s[0] == "=" else t.startswith(s) for t in toks for s in stems)


def _one(toks, table):
    found = [k for k, stems in table.items() if _has(toks, stems)]
    if not found:
        return UNKNOWN, None
    if len(found) > 1:
        return UNKNOWN, "/".join(sorted(found))
    return found[0], None


def extract(title: str) -> dict:
    text = fold(title)
    toks = [t for t in tokens(title) if t not in SIDE_EXACT_SKIP]
    conflicts = []
    side, c = _one(toks, SIDE)
    if c:
        conflicts.append("side:" + c)
    position, c = _one(toks, POSITION)
    if c:
        conflicts.append("position:" + c)
    vertical, c = _one(toks, VERTICAL)
    if c:
        conflicts.append("vertical:" + c)
    depth, c = _one(toks, DEPTH)
    if c:
        conflicts.append("depth:" + c)
    center = bool(CENTER_RE.search(text))
    pillar = UNKNOWN
    if _has(toks, PILLAR):
        letter = re.search(r"\b([abcd])\s*-?\s*(?:pillar|column|стійк|стойк)", text) or re.search(r"(?:стійк\w*|стойк\w*)\s+([abcd])\b", text)
        if letter:
            pillar = letter.group(1).upper()
        elif re.search(fold(r"(передн\w*|лобов\w*)\s+(стійк|стойк)"), text):
            pillar = "A"
        elif re.search(fold(r"(центральн\w*|середн\w*)\s+(стійк|стойк)"), text):
            pillar = "B"
        elif re.search(fold(r"(задн\w*)\s+(стійк|стойк)"), text):
            pillar = "rear (C/D not stated)"
    door = UNKNOWN
    if _has(toks, TAILGATE) and (_has(toks, DOOR) or "кришк" in text):
        door = "tailgate"
    elif _has(toks, DOOR):
        m = re.search(fold(r"двер\w*\s+(передн|задн)"), text) or re.search(fold(r"(передн|задн)\w*\s+двер"), text)
        door = {"передн": "front", "задн": "rear"}.get(m.group(1)[:5] if m else "", UNKNOWN) if m else UNKNOWN
    role = "driver" if _has(toks, DRIVER) else "passenger" if _has(toks, PASSENGER) else UNKNOWN
    assembly = "assembly" if any(fold(a) in text for a in ASSEMBLY) else "bare" if _has(toks, BARE) else UNKNOWN
    kit = bool(KIT.search(text))
    years = YEARS.search(text)
    row = SEAT_ROW.search(text)
    engine_codes = sorted({m.upper() for m in re.findall(r"\b(b\d{4}t\d{0,2}|d\d{4}t\d{0,2})\b", text)})
    fuel, _ = _one(toks, FUEL)
    drive, _ = _one(toks, DRIVE)
    transmission, _ = _one(toks, TRANSMISSION)
    body, _ = _one(toks, BODY)
    restyle, _ = _one(toks, RESTYLE)
    market, _ = _one(toks, MARKET)
    return dict(side="center" if center and side == UNKNOWN else side, position=position, vertical=vertical,
                depth=depth, center=center, pillar=pillar, door=door, role=role, seat_row=row.group(1) if row else UNKNOWN,
                unit=assembly, kit=kit, engine_codes=engine_codes, fuel=fuel, drive=drive, transmission=transmission, body=body,
                restyling=restyle, market=market, title_years=f"{years.group(1)}-{years.group(2)}" if years else UNKNOWN,
                conflicts=conflicts, version=VERSION)
