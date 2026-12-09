"""Collective analysis of offers that carry the same manufacturer-scoped OEM.

Independence is explicit:
  * listings with the same folded title are one description (copies, re-lists, the same item in two catalogues);
  * listings of one source are distinct descriptions, not independent sources: Aleto is one seller, so ten Aleto
    listings never become ten sources. `sources` lists which sources contributed;
  * an offer never votes for itself (excluded by article and by its own folded title).
Only automatic title decisions of the first pass (VERIFIED / HIGH_CONFIDENCE) vote. Prices and the original rows are
kept by the caller; nothing here merges physical items.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

VERSION = "carpot.recognition.collective.v1"


class CollectiveIndex:
    def __init__(self):
        self.by_key = defaultdict(list)    # scope:code -> [(source, article, phrase_key, type_name|None, side)]

    def add(self, key, *, source, article, phrase, type_name, side):
        self.by_key[key].append((source, str(article), phrase, type_name, side))

    def summary(self, keys, *, exclude_article=None, exclude_phrase=None):
        seen, votes, sides, sources = set(), Counter(), Counter(), set()
        for key in keys:
            for source, article, phrase, type_name, side in self.by_key.get(key, ()):
                if exclude_article and article == exclude_article and source:
                    continue
                if exclude_phrase and phrase == exclude_phrase:
                    continue
                if phrase in seen:
                    continue
                seen.add(phrase)
                sources.add(source)
                if type_name:
                    votes[type_name] += 1
                if side in ("left", "right"):
                    sides[side] += 1
        if not seen:
            return {}
        top = None
        if votes:
            name, n = votes.most_common(1)[0]
            dissent = sum(v for k, v in votes.items() if k != name)
            top = dict(name=name, independent=n, dissent=dissent)
        return dict(independent_listings=len(seen), votes=dict(votes), sides=dict(sides), sources=sorted(sources), top=top,
                    note="distinct listings of the same scoped OEM; one source is one source however many listings it has")

    def fingerprint(self):
        """Content hash: two indexes with the same listings and decisions give the same version (cache key)."""
        import hashlib
        h = hashlib.sha256(VERSION.encode())
        for k in sorted(self.by_key):
            h.update(json.dumps([k, sorted(json.dumps(list(r), ensure_ascii=False, default=str) for r in self.by_key[k])], ensure_ascii=False).encode())
        return h.hexdigest()[:16]

    # persistence ------------------------------------------------------------
    def dump(self, path):
        Path(path).write_text(json.dumps(dict(version=VERSION, keys=self.by_key), ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        idx = cls()
        for k, rows in data["keys"].items():
            idx.by_key[k] = [tuple(r) for r in rows]
        return idx


def build(offers, engine):
    """First pass: title-only decisions of every offer, grouped by scoped OEM key."""
    from app.recognition import oem as oemlib
    from app.recognition.normalize import phrase_key

    idx = CollectiveIndex()
    for o in offers:
        r = engine.recognise_offer(o, exclude_self=True)
        t = r["type"]
        name = t.get("name") if t["status"] in ("VERIFIED", "HIGH_CONFIDENCE") else None
        for e in oemlib.parse(o.get("oem") or "", o.get("manufacturer") or ""):
            if oemlib.usable(e):
                idx.add(e.key, source=o.get("source") or "aleto", article=o.get("article"), phrase=phrase_key(o.get("title") or ""),
                        type_name=name, side=r["attributes"]["side"])
    return idx
