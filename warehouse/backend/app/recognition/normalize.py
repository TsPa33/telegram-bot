"""Input Normalizer: one representation of a seller title for matching, without changing the source text.

The raw title is always kept by the caller. Folding is for comparison only: Ukrainian and Russian spellings meet
(і/ї/и/ы -> и, е/є/э/ё -> е, ґ -> г, soft/hard signs and apostrophes dropped), Latin stays Latin. No transliteration of
part numbers: OEM handling lives in app.recognition.oem.
"""
from __future__ import annotations

import re
import unicodedata

VERSION = "carpot.recognition.normalize.v1"
_FOLD = str.maketrans({"і": "и", "ї": "и", "ы": "и", "є": "е", "э": "е", "ё": "е", "ґ": "г", "ь": None, "ъ": None,
                       "'": None, "’": None, "ʼ": None, "`": None, "´": None})
# Latin letters that sellers type inside Cyrillic words (а, е, о, р, с, х, і): only folded when the word is otherwise Cyrillic.
_HOMOGLYPH = str.maketrans({"a": "а", "e": "е", "o": "о", "p": "р", "c": "с", "x": "х", "i": "и", "k": "к", "m": "м", "t": "т", "h": "н", "b": "в"})
_TOKEN = re.compile(r"[0-9a-zа-я]+")
_CYR = re.compile(r"[а-я]")
_LAT = re.compile(r"[a-z]")


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = re.sub(r"[ʼ’'`´]", "", text)
    return text.translate(_FOLD)


def tokens(text: str) -> list[str]:
    out = []
    for t in _TOKEN.findall(fold(text)):
        if _CYR.search(t) and _LAT.search(t) and not re.search(r"\d", t):
            t = t.translate(_HOMOGLYPH)
        out.append(t)
    return out


def phrase_key(text: str) -> str:
    """Duplicate detection key of a listing title: folded tokens without digits-only tokens, order kept."""
    return " ".join(t for t in tokens(text) if not t.isdigit())
