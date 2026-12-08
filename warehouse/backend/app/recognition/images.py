"""Future CarPot Image Engine interface. Recognition never waits for pictures and never decides from them.

The engine asks only for metadata (which pictures exist for an article / OEM, from which archive, with which rights
status). Computer vision is out of scope of CP-01. The TecDoc 1Q2018 archive (/srv/carpot-media/tecdoc, ~4.17 M JPG)
may only be shown once commercial display rights are confirmed: until then `display_allowed` stays False.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol


class ImageEngine(Protocol):
    def describe(self, oem_entries, offer) -> dict: ...


class NotConnected:
    def describe(self, oem_entries, offer):
        return dict(status="NOT_CONNECTED")


class ManifestImages:
    """Reads a JSON manifest {"<scope:code>": [{"path": "...", "kind": "photo|drawing", "source": "tecdoc-1q2018"}]} if present."""

    def __init__(self, manifest_path, *, rights_confirmed=False):
        p = Path(manifest_path)
        self.index = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        self.rights_confirmed = rights_confirmed

    def describe(self, oem_entries, offer):
        found = [dict(img, oem_key=e.key) for e in oem_entries for img in self.index.get(e.key, [])]
        return dict(status="AVAILABLE" if found else "NONE", count=len(found), items=found[:20],
                    display_allowed=self.rights_confirmed, note="metadata only; no visual recognition in CP-01")
