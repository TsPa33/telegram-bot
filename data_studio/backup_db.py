"""Consistent copy of a live SQLite database (SQLite backup API), checked and rotated.

    python backup_db.py SOURCE.sqlite3 DIRECTORY [--keep N]

The source is opened read-only. The copy must pass ``PRAGMA integrity_check`` before it is kept; a SHA-256 file and
a manifest with the row counts of every table are written next to it. Only files made by this script are rotated.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

PREFIX = "local_aleto-"


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def copy(source: Path, directory: Path) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = directory / f"{PREFIX}{stamp}.sqlite3"
    partial = target.with_suffix(".partial")
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=60)
    dst = sqlite3.connect(partial)
    try:
        src.backup(dst, pages=4096)
    finally:
        dst.close()
        src.close()
    check = sqlite3.connect(f"file:{partial}?mode=ro", uri=True)
    try:
        status = check.execute("PRAGMA integrity_check").fetchone()[0]
        tables = [row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1")]
        counts = {table: check.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] for table in tables}
    finally:
        check.close()
    if status != "ok":
        partial.unlink()
        raise SystemExit(f"integrity_check failed: {status}")
    os.replace(partial, target)
    manifest = dict(source=str(source), file=target.name, created=stamp, bytes=target.stat().st_size,
                    sha256=sha256(target), integrity=status, counts=counts)
    target.with_suffix(".json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def rotate(directory: Path, keep: int):
    copies = sorted(directory.glob(PREFIX + "*.sqlite3"))
    for old in copies[:-keep] if keep > 0 else []:
        old.unlink()
        old.with_suffix(".json").unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--keep", type=int, default=14)
    args = parser.parse_args(argv)
    manifest = copy(args.source.resolve(), args.directory)
    rotate(args.directory, args.keep)
    print(json.dumps({k: manifest[k] for k in ("file", "bytes", "sha256", "integrity")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
