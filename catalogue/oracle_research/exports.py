"""Controlled export store for large catalogues.

Exports are written only to ORACLE_RESEARCH_EXPORT_DIR (never to a path given
by the caller), named by a random ID, capped in size and count, expired after
EXPORT_TTL_SECONDS and read back in bounded chunks through the MCP.
Article numbers, suppliers and EAN are never written.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import secrets
import time

EXPORT_TTL_SECONDS = 24 * 3600
MAX_EXPORTS = 50
MAX_EXPORT_BYTES = 25 * 1024 * 1024
MAX_CHUNK = 200_000
_ID = re.compile(r"^[a-f0-9]{24}$")


class ExportError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def export_dir() -> str:
    path = os.environ.get("ORACLE_RESEARCH_EXPORT_DIR", "")
    if not path:
        raise ExportError("not_configured", "Export directory not configured")
    os.makedirs(path, mode=0o750, exist_ok=True)
    return path


def _cleanup(path):
    now = time.time()
    entries = []
    for name in os.listdir(path):
        full = os.path.join(path, name)
        try:
            age = now - os.path.getmtime(full)
        except OSError:
            continue
        if age > EXPORT_TTL_SECONDS:
            try:
                os.remove(full)
            except OSError:
                pass
        else:
            entries.append((os.path.getmtime(full), full))
    entries.sort()
    while len(entries) > MAX_EXPORTS * 3:
        try:
            os.remove(entries.pop(0)[1])
        except OSError:
            pass


def catalogue_csv(catalogue: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["category", "part_name", "product_id", "oem_original", "oem_normalized", "oem_confidence",
                "part_confidence", "in_vehicle_pds", "in_article_links", "evidence_articles"])
    for c in catalogue["categories"]:
        for p in c["parts"]:
            if not p["oem"]:
                w.writerow([c["category"], p["name"], p["product_id"], "", "", "", p["part_confidence"],
                            p["in_vehicle_pds"], p["in_article_links"], p["evidence_articles"]])
            for o in p["oem"]:
                w.writerow([c["category"], p["name"], p["product_id"], o["oem"], o["normalized"], o["confidence"],
                            p["part_confidence"], p["in_vehicle_pds"], p["in_article_links"], o["evidence_articles"]])
    return buf.getvalue()


def create(payload: dict, csv_text: str | None = None) -> dict:
    path = export_dir()
    _cleanup(path)
    export_id = secrets.token_hex(12)
    body = json.dumps(payload, ensure_ascii=False, indent=1, default=str)
    files = {"json": body}
    if csv_text is not None:
        files["csv"] = csv_text
    manifest = dict(export_id=export_id, created_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    expires_in_seconds=EXPORT_TTL_SECONDS, parts={})
    for kind, text in files.items():
        data = text.encode("utf-8")
        if len(data) > MAX_EXPORT_BYTES:
            raise ExportError("too_large", f"Export part {kind} exceeds {MAX_EXPORT_BYTES} bytes")
        full = os.path.join(path, f"{export_id}.{kind}")
        fd = os.open(full, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        manifest["parts"][kind] = dict(bytes=len(data), characters=len(text),
                                       sha256=hashlib.sha256(data).hexdigest(),
                                       chunks=(len(text) + MAX_CHUNK - 1) // MAX_CHUNK)
    return manifest


def read(export_id: str, part: str = "json", offset: int = 0, length: int = MAX_CHUNK) -> dict:
    if not _ID.match(export_id or ""):
        raise ExportError("bad_id", "Invalid export id")
    if part not in ("json", "csv"):
        raise ExportError("bad_part", "part must be json or csv")
    full = os.path.join(export_dir(), f"{export_id}.{part}")
    if not os.path.isfile(full) or time.time() - os.path.getmtime(full) > EXPORT_TTL_SECONDS:
        raise ExportError("not_found", "Export not found or expired")
    length = max(1, min(int(length), MAX_CHUNK))
    offset = max(0, int(offset))
    with open(full, encoding="utf-8", newline="") as handle:  # keep CRLF: content must match the manifest sha256
        text = handle.read()
    chunk = text[offset:offset + length]
    end = offset + len(chunk)
    return dict(export_id=export_id, part=part, offset=offset, length=len(chunk), total_characters=len(text),
                next_offset=end if end < len(text) else None, content=chunk)
