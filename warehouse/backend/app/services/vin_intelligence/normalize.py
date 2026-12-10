"""Canonical values for vehicle characteristics from any source or catalogue.

Rules: never infer a value that is not stated; keep combustion power apart from
system (hybrid) power; engine *family* compatibility is not engine identity.
"""
import re
import unicodedata

FUELS = ("petrol", "diesel", "electric", "lpg", "cng", "ethanol", "hydrogen")
ELECTRIFICATION = ("none", "mhev", "hev", "hev_or_mhev", "phev", "bev", "fcev", "rex", "electrified")


def key(value):
    """Casefolded alphanumerics after NFKD: 'й' -> 'и' (the breve is dropped). Compare keys with keys."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(value or "")).casefold() if c.isalnum())


def blank(value):
    return key(value) in {"", "na", "none", "null", "notapplicable", "unknown", "notavailable", "nan", "0"}


_FUEL_WORDS = [
    ("hydrogen", "hydrogen"), ("fuelcell", "hydrogen"), ("водень", "hydrogen"),
    ("diesel", "diesel"), ("дизел", "diesel"),
    ("gasoline", "petrol"), ("petrol", "petrol"), ("benzin", "petrol"), ("бензин", "petrol"),
    ("flexiblefuel", "ethanol"), ("ethanol", "ethanol"), ("e85", "ethanol"),
    ("cng", "cng"), ("compressednatural", "cng"), ("naturalgas", "cng"), ("erdgas", "cng"), ("природ", "cng"),
    ("метан", "cng"), ("lpg", "lpg"), ("liquefiedpetroleum", "lpg"), ("пропан", "lpg"), ("газ", "lpg"),
    ("electric", "electric"), ("електро", "electric"), ("электро", "electric"),
]


def fuel(value):
    """Primary fuel. 'Hybrid' alone names no fuel and returns None."""
    k = key(value)
    if not k:
        return None
    for word, canonical in _FUEL_WORDS:
        if word in k:
            return canonical
    return None


def electrification(value):
    k = key(value)
    if not k:
        return None
    if "notelectrified" in k or k in {"none", "no"}:
        return "none"
    if "mild" in k or "mhev" in k or "48v" in k:
        return "mhev"
    if "plugin" in k or "phev" in k:
        return "phev"
    if "bev" in k or "batteryelectric" in k:
        return "bev"
    if "fcev" in k or "fuelcell" in k:
        return "fcev"
    if "hev" in k or "hybrid" in k or "гібрид" in k or "гибрид" in k:
        return "hev_or_mhev"                    # level not stated
    return None


def drive(value):
    raw = unicodedata.normalize("NFKC", str(value or "")).upper()
    m = re.search(r"\b(FWD|RWD|AWD|4WD|4X4|4X2)\b", raw.replace("/", " ").replace("-", " "))
    if m:
        return {"4WD": "AWD", "4X4": "AWD", "4X2": None}.get(m[1], m[1])
    k = key(value)
    for words, code in ((("allwheel", "fourwheel", "4wheel", "allrad", "повнии", "навсеколеса", "полныи", "quattro", "4motion", "xdrive"), "AWD"),
                        (("frontwheel", "передн", "front"), "FWD"),
                        (("rearwheel", "задн", "rear"), "RWD")):
        if any(w in k for w in words):
            return code
    return None


def drive_compatible(a, b):
    return a == b or {a, b} <= {"AWD", "4WD"}


_POWER = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kw|квт|ps|hp|bhp|cv|к\.?с\.?|л\.?с\.?)?", re.I)


def power_kw(value, unit=None):
    """kW from '340 kW', '462 PS', '316 hp' or a number with an explicit unit."""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    m = _POWER.search(text)
    if not m:
        return None
    amount = float(m[1].replace(",", "."))
    if amount <= 0:
        return None
    u = (unit or m[2] or "kw").casefold().replace(".", "")
    if u in {"ps", "кс", "лс", "cv"}:
        return round(amount * 0.73549875, 1)
    if u in {"hp", "bhp"}:
        return round(amount * 0.745699872, 1)
    return round(amount, 1)


def power_compatible(a, b, tolerance=None):
    """Rounding of kW/PS/hp conversions: about 2 kW or 1.5 %."""
    if a is None or b is None:
        return None
    tol = tolerance if tolerance is not None else max(2.0, 0.015 * max(a, b))
    return abs(a - b) <= tol


def displacement_cc(value, unit=None):
    text = unicodedata.normalize("NFKC", str(value or "")).strip().replace(",", ".")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(ccm|cc|cm3|см3|см³|l|л|liter|litre)?", text, re.I)
    if not m:
        return None
    amount = float(m[1])
    u = (unit or m[2] or "").casefold()
    if u in {"l", "л", "liter", "litre"} or (not u and amount < 30):
        amount *= 1000
    return int(round(amount)) if 50 <= amount <= 30000 else None


def cc_precision(cc, stated=None):
    """Precision of a stated volume in cc, from its own notation: '2000' -> 100 cc,
    '1990' -> 10 cc, '1969' -> 1 cc; a litre value '2.0' -> 100 cc, '1.97' -> 10 cc."""
    if stated is not None:
        text = str(stated).strip().replace(",", ".")
        m = re.fullmatch(r"(\d+)(?:\.(\d+))?\s*(l|л|liter|litre)", text, re.I)
        if m:
            return {0: 1000, 1: 100, 2: 10}.get(len(m[2] or ""), 1)
    if cc is None:
        return None
    return 100 if cc % 100 == 0 else 10 if cc % 10 == 0 else 1


def displacement_compatible(a, b, pa=None, pb=None):
    """Equal within half of the coarser stated precision (+1 cc rounding).
    1969 vs '2000' (nominal) is compatible; 1969 vs 1984 (both exact) is not."""
    if a is None or b is None:
        return None
    precision = max(pa or cc_precision(a), pb or cc_precision(b))
    return abs(a - b) <= precision / 2 + 1


# Words that appear in engine fields but are not engine codes.
_NOT_CODES = {"TDI", "TSI", "FSI", "GTI", "TFSI", "SDI", "MPI", "TGI", "GTE", "GTD", "DSG", "AWD", "FWD", "RWD",
              "CNG", "LPG", "HYB", "EV", "BEV", "PHEV", "MHEV", "HEV", "TURBO", "DIESEL", "BENZIN", "VAR", "DIV"}


def engine_code(value, designated=False):
    """Normalized engine code. Letters-only codes (VAG 'BKD', 'CAYC') are accepted only from a
    field that is designated as an engine code (ASTRA engine type, Oracle EngineCode)."""
    text = re.sub(r"\([^)]*\)", " ", unicodedata.normalize("NFKC", str(value or "")).upper())
    k = re.sub(r"[^A-Z0-9]", "", text)
    if k in _NOT_CODES:
        return None
    if 3 <= len(k) <= 20 and re.search(r"\d", k) and re.search(r"[A-Z]", k):
        return k
    if designated and re.fullmatch(r"[A-Z]{3,4}", k):
        return k
    return None


def engine_codes(value, designated=False):
    """A field may hold several codes: 'CJZA, CJZB' or 'MX340S2/MX340U1'."""
    parts = re.split(r"[,;/|]+|\s{2,}|\s(?=[A-Z]{3,4})", str(value or ""))
    out = []
    for part in parts:
        code = engine_code(part, designated)
        if code and code not in out:
            out.append(code)
    return out


def engine_relation(observed, catalogue):
    """'exact', 'family' or 'mismatch'.

    Family only when the catalogue code is a prefix ending in a digit and the
    observed code continues with a letter (MX340 -> MX340S2). B4204T2 is NOT a
    family of B4204T27, and B4204T is not a family of B4204T27.
    """
    if not observed or not catalogue:
        return None
    if observed == catalogue:
        return "exact"
    shorter, longer = sorted((observed, catalogue), key=len)
    if longer.startswith(shorter) and shorter[-1].isdigit() and longer[len(shorter)].isalpha():
        return "family"
    return "mismatch"


def axle_configuration(value):
    m = re.search(r"(\d{1,2})\s*[x×х*]\s*(\d{1,2})", unicodedata.normalize("NFKC", str(value or "")), re.I)
    return f"{int(m[1])}x{int(m[2])}" if m else None


def transmission(value):
    k = key(value)
    if not k:
        return None
    if any(w in k for w in ("manual", "механ", "schalt")) or re.fullmatch(r"m\d+", k):
        return "manual"
    if any(w in k for w in ("automatic", "автомат", "cvt", "dct", "dsg", "varia", "automat")) or re.fullmatch(r"a\d+", k):
        return "automatic"
    return None


_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}


def model_family(value):
    """'XF105.460 4x2' -> 'xf105'; 'Golf Variant 2.0 TDI' -> 'golf'; 'XC90' -> 'xc90'."""
    text = unicodedata.normalize("NFKC", str(value or "")).strip().casefold()
    if not text:
        return None
    text = re.sub(r"\([^)]*\)", " ", text)
    first = re.split(r"[\s/,]+", text.strip())[0]
    first = re.sub(r"\.\d+.*$", "", first)          # XF105.460 -> xf105
    return key(first) or None


def model_key(value):
    return key(re.sub(r"\([^)]*\)", " ", str(value or "")))
