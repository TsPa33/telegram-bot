"""Stage A: VIN normalization and region-aware validation (ISO 3779/3780, 49 CFR 565).

The North American check digit and the position-10 model year are mandatory only
for vehicles built for North America. A European VIN with a "wrong" check digit or
without a year code is valid; position 10 is never read as a year universally.
"""
import re

ALPHABET = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
_TRANSLIT = {**{str(d): d for d in range(10)},
             **dict(zip("ABCDEFGH", range(1, 9))), **dict(zip("JKLMN", range(1, 6))), "P": 7, "R": 9,
             **dict(zip("STUVWXYZ", range(2, 10)))}
_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
# ISO 3779 year code cycle (30 characters; I, O, Q, U, Z and 0 are not used).
_YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY123456789"


def normalize(raw):
    return re.sub(r"[\s\-_.]", "", str(raw or "")).upper()


def region(vin):
    """ISO 3780 region of the first WMI character (broad, informative only)."""
    first = vin[:1]
    if first in "12345":
        return "north_america"
    if first in "67":
        return "oceania"
    if first in "89":
        return "south_america"
    if first and "A" <= first <= "H":
        return "africa"
    if first and "J" <= first <= "R":
        return "asia"
    if first and "S" <= first <= "Z":
        return "europe"
    return "unknown"


def wmi(vin):
    """3 characters, or 3 + positions 12-14 for small manufacturers (third character 9)."""
    return vin[:3] + vin[11:14] if vin[2:3] == "9" else vin[:3]


def check_digit(vin):
    total = sum(_TRANSLIT[c] * w for c, w in zip(vin, _WEIGHTS))
    remainder = total % 11
    return "X" if remainder == 10 else str(remainder)


def model_year_candidates(vin):
    """Possible years encoded at position 10 under ISO 3779 / 49 CFR 565.15.

    For a passenger car/MPV/light truck made for North America, a letter at
    position 7 selects the 2010-2039 cycle and a digit the 1980-2009 cycle.
    Returned values are *candidates*; callers decide if the rule applies.
    """
    code = vin[9:10]
    if code not in _YEAR_CODES:
        return []
    offset = _YEAR_CODES.index(code)
    return [1980 + offset, 2010 + offset]


def validate(raw):
    vin = normalize(raw)
    errors = []
    if len(vin) != 17:
        errors.append("length")
    elif not ALPHABET.fullmatch(vin):
        errors.append("characters")
    if errors:
        return {"vin": vin, "valid": False, "errors": errors}
    area = region(vin)
    expected = check_digit(vin)
    check = "valid" if vin[8] == expected else ("invalid" if area == "north_america" else "not_applicable")
    years = model_year_candidates(vin)
    na_year = None
    if area == "north_america" and years:
        na_year = years[1] if vin[6].isalpha() else years[0]
    return {
        "vin": vin, "valid": True, "errors": [], "wmi": wmi(vin), "region": area,
        "vds": vin[3:9], "vis": vin[9:17],
        "check_digit": check,                       # invalid only matters for North America
        "north_america_model_year": na_year,        # only meaningful under US/CA rules
        "position10_year_candidates": years,
        "warnings": (["north_america_check_digit_mismatch"] if check == "invalid" else []),
    }
