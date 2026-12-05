"""Data Studio housekeeping on Debian: disk guard, cache limit and retention. Runs as carpot-deploy, never as root.

    python maintenance.py check-disk --path /srv --min-free-gb 15 --min-free-percent 10   (exit 1 when low)
    python maintenance.py run --config /opt/carpot/etc/data-studio-agent.json             (one pass, prints JSON)

Retention (``maintenance`` section of the agent config, defaults below):
  cache    answers of the price engine (``results``) older than ``results_days`` (90 = TTL of a new-part price) and the
           page log (``pages``) older than ``pages_days`` (30) are deleted from every price_cache.sqlite3 under
           ``cache_dir``. While the folder is above ``cache_limit_gb`` the oldest answers go first. Observed offers
           (``live_offers``) are price history and are never deleted, nor is anything in the Aleto database.
  exports  files in ``exports_dir`` older than ``exports_days`` (30).
  backups  copies in /srv/carpot-backup are rotated by backup_db.py (--keep 14); the archive of originals is never touched.
  disk     below ``min_free_gb`` or ``min_free_percent`` on any watched disk the queue must not run: the queue unit
           checks this before it starts, and the agent stops a running queue (sudo rule of the owner).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULTS = dict(cache_dir="/srv/carpot/cache", cache_limit_gb=20, results_days=90, pages_days=30, exports_dir="/srv/carpot/exports",
                exports_days=30, watch=["/srv"], min_free_gb=15, min_free_percent=10)
GB = 1024 ** 3


def settings(config):
    return {**DEFAULTS, **(config.get("maintenance") or {})}


def disks(paths, min_free_gb, min_free_percent):
    out = []
    for path in paths:
        try:
            usage = shutil.disk_usage(path)
        except OSError as error:
            out.append(dict(path=str(path), low=True, error=type(error).__name__))
            continue
        percent = usage.free * 100 / usage.total if usage.total else 0
        out.append(dict(path=str(path), free=usage.free, total=usage.total, free_percent=round(percent, 1),
                        low=usage.free < min_free_gb * GB or percent < min_free_percent))
    return out


def folder_size(path):
    return sum(p.stat().st_size for p in Path(path).rglob("*") if p.is_file()) if Path(path).is_dir() else 0


def stamp(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def prune_cache(folder, *, now, results_days, pages_days, limit_bytes):
    report = dict(results=0, pages=0, over_limit=0, files=0)
    caches = sorted(Path(folder).rglob("price_cache.sqlite3")) if Path(folder).is_dir() else []
    for path in caches:
        with closing(sqlite3.connect(path, timeout=30)) as db, db:
            report["files"] += 1
            report["results"] += db.execute("DELETE FROM results WHERE created_at<?", (stamp(now - timedelta(days=results_days)),)).rowcount
            report["pages"] += db.execute("DELETE FROM pages WHERE requested_at<?", (stamp(now - timedelta(days=pages_days)),)).rowcount
    for path in caches:
        while folder_size(folder) > limit_bytes:
            with closing(sqlite3.connect(path, timeout=30)) as db:
                with db:
                    gone = db.execute("DELETE FROM results WHERE fingerprint IN (SELECT fingerprint FROM results ORDER BY created_at LIMIT 500)").rowcount
                db.execute("VACUUM")
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            report["over_limit"] += gone
            if not gone:
                break
    report["bytes"] = folder_size(folder)
    return report


def prune_exports(folder, *, days, clock=time.time):
    removed = 0
    for path in Path(folder).glob("*") if Path(folder).is_dir() else []:
        if path.is_file() and path.stat().st_mtime < clock() - days * 86400:
            path.unlink()
            removed += 1
    return removed


def run(config, now=None):
    s = settings(config)
    now = now or datetime.now(timezone.utc)
    return dict(at=now.isoformat(), disks=disks(s["watch"], s["min_free_gb"], s["min_free_percent"]),
                cache=prune_cache(s["cache_dir"], now=now, results_days=s["results_days"], pages_days=s["pages_days"], limit_bytes=s["cache_limit_gb"] * GB),
                exports_removed=prune_exports(s["exports_dir"], days=s["exports_days"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-disk")
    check.add_argument("--path", action="append", required=True)
    check.add_argument("--min-free-gb", type=float, default=DEFAULTS["min_free_gb"])
    check.add_argument("--min-free-percent", type=float, default=DEFAULTS["min_free_percent"])
    once = sub.add_parser("run")
    once.add_argument("--config", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "check-disk":
        found = disks(args.path, args.min_free_gb, args.min_free_percent)
        print(json.dumps(found))
        return 1 if any(d["low"] for d in found) else 0
    print(json.dumps(run(json.loads(args.config.read_text(encoding="utf-8"))), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
