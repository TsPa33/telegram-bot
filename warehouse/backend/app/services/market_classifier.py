"""Function of a market offer title (Aleto and similar listings), for any make. Layer 3, pure.

A listing title is "function + installation + description of this one item": «Рейка кермова електро без тяг ржавий вал».
The shared rules (canonical_rules.classify) need the whole phrase to be a known function, so the description defeats
them. This classifier keeps the shared rules first and adds two reviewed steps; Plan.parts and Oracle rows are not
classified here, so their catalogues do not change.

1. shared_rules: canonical_rules.classify on the whole title.
2. functional_prefix: the longest beginning of the normalised phrase that the shared rules resolve to exactly one type
   (the rest is description). One word is accepted only when that word alone is a known function.
3. reviewed_market_alias: market_title_aliases_v1.tsv, beginnings reviewed against the Master types. Universal:
   Ukrainian and Russian wording, no make or model words. A target "-" marks a beginning that names no single
   function (a front "чверть", a starter-generator); it stops a shorter guess.

Steps 2 and 3 compete by length: the longer reviewed beginning wins («амортизатор дверей багажника» over «амортизатор»).

Installation (side, axle, upper/lower/inner/outer) always comes from the full title; contradictory words leave it
unknown. Nothing here proves fitment to a modification.
"""
from functools import lru_cache
from pathlib import Path

from app.services.canonical_rules import DIRECTIONS, TYPES, classify, norm, surface

VERSION = "carpot.market-classifier.v1"
ALIASES_FILE = Path(__file__).resolve().parents[1] / "data" / "market_title_aliases_v1.tsv"
NAMES = {}
for _id, _t in TYPES.items():
    NAMES.setdefault(_t["name"], []).append(_id)


def load_aliases(path=ALIASES_FILE):
    """phrase beginning (normalised words) -> type id. Every target must be one existing Master type name."""
    out = {}
    if not Path(path).exists():
        return out
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        phrase, name = (part.strip() for part in line.split("|")[:2])
        key = tuple(surface(dict(title=phrase))["phrase"].split())
        ids = [None] if name == "-" else NAMES.get(name, [])
        if not key or len(ids) != 1:
            raise ValueError(f"market alias must name exactly one Master type: {line}")
        if key in out and out[key] != ids[0]:
            raise ValueError("repeated market alias with another type: " + phrase)
        out[key] = ids[0]
    return out


ALIASES = load_aliases()
MAX_ALIAS = max((len(k) for k in ALIASES), default=0)


# One plain word per installation fact, so a shortened title keeps the place the full title states.
PLACE_WORD = {k: sorted(words, key=lambda w: (not w.isascii(), len(w), w))[0] for k, words in DIRECTIONS.items()}


@lru_cache(maxsize=65536)
def _prefix_type(phrase, category, subcategory, place_words=""):
    tokens = phrase.split()
    for size in range(len(tokens) - 1, 0, -1):
        head = " ".join(tokens[:size])
        if size == 1 and len(head) < 4:
            break
        r = classify(dict(title=(head + " " + place_words).strip(), category=category, subcategory=subcategory, key="", sha=""))
        if r.get("type_id") and r["quality"] == "verified_rule":
            return r["type_id"], size
        if r["quality"] == "review" and r.get("reason") == "Function/context disagreement":
            return None, size  # a known function contradicted by the listing section: do not guess further
    return None, 0


def _alias_type(phrase):
    tokens = tuple(phrase.split())
    for size in range(min(len(tokens), MAX_ALIAS), 0, -1):
        if tokens[:size] in ALIASES:
            return ALIASES[tokens[:size]], size
    return None, 0


def classify_offer(title, *, manufacturer="", model="", category="", subcategory="", oem=""):
    """dict(type_id|None, basis, place{position, side, mount}, phrase, features)."""
    source = dict(title=title, manufacturer=manufacturer, model=model, oem=oem, category=category, subcategory=subcategory, key="", sha="")
    parsed = surface(source)
    place = dict(position="unknown", side="unknown", mount=[]) if parsed["conflicts"] else dict(
        position=parsed["position"], side=parsed["side"], mount=parsed["mount"])
    result = dict(type_id=None, basis=None, place=place, phrase=parsed["phrase"], features=parsed["features"])
    r = classify(source)
    if r.get("type_id"):
        return dict(result, type_id=r["type_id"], basis="shared_rules")
    if not parsed["phrase"]:
        return result
    words = " ".join(PLACE_WORD[k] for k in (place["side"], place["position"], *place["mount"]) if k in PLACE_WORD)
    prefix, prefix_size = _prefix_type(parsed["phrase"], norm(category), norm(subcategory), words)
    alias, alias_size = _alias_type(parsed["phrase"])
    if alias_size > prefix_size or (alias_size and not prefix):
        return dict(result, type_id=alias, basis="reviewed_market_alias" if alias else "reviewed_no_single_function")
    if prefix:
        return dict(result, type_id=prefix, basis="functional_prefix")
    return result
