"""OEM number normalisation. The original value is always kept next to it."""
from __future__ import annotations

import re
import unicodedata

_SEPARATORS = re.compile(r"[\s\-./_,:;+*'`]+")


def normalize(raw) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    text = unicodedata.normalize("NFKC", str(raw)).strip().upper()
    key = _SEPARATORS.sub("", text)
    return key or None


def zero_insensitive(key: str | None) -> str | None:
    """Detection-only key: leading zeros removed. Never used to merge data."""
    if not key:
        return key
    stripped = key.lstrip("0")
    return stripped or "0"


def describe(values) -> dict:
    """Group raw spellings by normalized key and flag possible format duplicates."""
    items, groups, zero_groups = [], {}, {}
    for raw in values:
        key = normalize(raw)
        items.append(dict(original=raw, normalized=key, zero_insensitive=zero_insensitive(key)))
        if key:
            groups.setdefault(key, set()).add(raw)
            zero_groups.setdefault(zero_insensitive(key), set()).add(key)
    format_duplicates = [dict(normalized=k, originals=sorted(v)) for k, v in sorted(groups.items()) if len(v) > 1]
    zero_candidates = [dict(zero_insensitive=k, normalized=sorted(v)) for k, v in sorted(zero_groups.items()) if len(v) > 1]
    return dict(items=items, format_duplicates=format_duplicates,
                leading_zero_candidates=zero_candidates,
                note="normalized = NFKC, upper case, separators removed; leading-zero groups are "
                     "candidates only and are never merged automatically")
