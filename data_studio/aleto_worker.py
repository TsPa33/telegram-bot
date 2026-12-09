"""Headless queue runner for the Aleto parser of CarPot Catalogue Studio.

The desktop Studio drives collector.Collector from a GUI event loop. This runner gives the same class a minimal loop,
so the queue, the pages, the price history and the rules stay exactly as Studio writes them. Nothing in the parser is
changed: robots.txt, 3 s between requests, the source's own pages only, and a stop on 401/403/429 (``blocked``).

    python aleto_worker.py --studio DIR --db PATH status
    python aleto_worker.py --studio DIR --db PATH run [--resume] [--max-catalogues N]

``status`` never touches the network and opens the database read-only. ``run`` takes the Studio worker lock, so a
second runner (or a Studio on the same file) cannot start. SIGTERM/SIGINT pause after the current request; the
catalogue becomes ``paused`` and continues with ``run --resume``.
"""
from __future__ import annotations

import argparse
import heapq
import itertools
import json
import logging
import os
import queue
import signal
import sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("aleto-worker")
CONTRACT = "carpot.data-studio.worker-state.v1"


def load_collector(studio: Path, db: Path):
    sys.path.insert(0, str(studio))
    import collector  # noqa: E402  (unchanged Catalogue Studio module)

    collector.DATA_DIR = db.parent
    collector.DB_PATH = db
    return collector


def snapshot(db: Path) -> dict:
    """Queue and data counters, read-only."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=15)
    con.row_factory = sqlite3.Row
    with closing(con):
        one = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
        queue_state = {row[0]: row[1] for row in con.execute("SELECT status,count(*) FROM batch_queue GROUP BY 1")}
        prefs = {row[0]: row[1] for row in con.execute("SELECT key,value FROM batch_preferences")}
        current = con.execute("SELECT id,manufacturer,model,generation,pages,offers,started_at FROM batch_queue "
                              "WHERE status='running'").fetchone()
        return dict(
            contract=CONTRACT,
            at=datetime.now(timezone.utc).isoformat(),
            queue=queue_state,
            blocked=prefs.get("blocked") or None,
            order=prefs.get("sort", "selected"),
            mode=prefs.get("mode", "collect"),
            running=dict(current) if current else None,
            catalogues=one("SELECT count(*) FROM aleto_directory"),
            offers=one("SELECT count(*) FROM crawl_offers"),
            price_history=one("SELECT count(*) FROM price_history"),
            last_observation=one("SELECT max(observed_at) FROM price_history"),
        )


class Var:
    def __init__(self, on_set=None):
        self.value, self.on_set = "", on_set

    def set(self, value):
        if value != self.value and self.on_set:
            self.on_set(value)
        self.value = value

    def get(self):
        return self.value


class Root:
    """The single ``after`` the Collector needs from a GUI toolkit."""

    def __init__(self):
        self.due, self.order = [], itertools.count()

    def after(self, ms, callback, *args):
        heapq.heappush(self.due, (time.monotonic() + ms / 1000, next(self.order), callback, args))

    def run_due(self):
        while self.due and self.due[0][0] <= time.monotonic():
            _, _, callback, args = heapq.heappop(self.due)
            callback(*args)


class NoCatalogue:
    connected = False
    actor_id = None


def make_runner(collector):
    class Headless(collector.Collector):
        def __init__(self):
            self.events = queue.Queue()
            self.stop = threading.Event()
            self.root = Root()
            self.status = Var(lambda text: log.info("status: %s", text))
            self.workflow_hint = Var()
            self.catalogue_client = NoCatalogue()
            self.busy = self.batch_active = self.cancel_requested = False
            self.batch_lock = self.batch_entry = self.batch_source = None
            self.job_id = self.vehicle_id = None
            self.vehicles = []

        def _set_busy(self, busy):
            self.busy = bool(busy)

    return Headless()


def write_state(path: Path | None, db: Path, extra: dict):
    if not path:
        return
    try:
        state = {**snapshot(db), **extra}
    except sqlite3.Error as error:
        state = dict(contract=CONTRACT, at=datetime.now(timezone.utc).isoformat(), error=str(error)[:200], **extra)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def run(collector, db: Path, *, resume: bool, limit: int | None, state: Path | None) -> int:
    worker = make_runner(collector)
    done, outcome = 0, dict(worker="starting", stop_reason=None)

    def stop(signum, _frame):
        outcome["stop_reason"] = signal.Signals(signum).name
        log.info("stop requested (%s): pausing after the current request", outcome["stop_reason"])
        worker.stop_batch()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    worker.begin_batch(resume=resume)
    if not worker.batch_active:
        outcome.update(worker="not_started", stop_reason=worker.status.get())
        write_state(state, db, outcome)
        log.warning("queue not started: %s", worker.status.get())
        return 3 if "Aleto" in worker.status.get() else 0 if "Немає завдань" in worker.status.get() else 2
    outcome["worker"] = "running"
    last_state = 0.0
    while worker.batch_active or worker.busy or worker.root.due:
        worker.root.run_due()
        try:
            event, value = worker.events.get(timeout=0.5)
        except queue.Empty:
            event = None
        if event in ("log", "status"):
            log.info("%s", value)
        elif event == "error":
            log.error("%s", value)
        elif event == "busy":
            worker._set_busy(value)
        elif event == "batch_done":
            done += 1
            if value:
                outcome["stop_reason"] = "source_blocked"
                log.error("source refused access; queue blocked until an operator resumes it")
            elif limit and done >= limit and worker.batch_active:
                outcome["stop_reason"] = f"limit {limit}"
                worker.batch_active = False
            worker._batch_done(value)
        if time.monotonic() - last_state > 15 or event == "batch_done":
            write_state(state, db, dict(outcome, finished_in_run=done))
            last_state = time.monotonic()
    outcome["worker"] = "stopped"
    write_state(state, db, dict(outcome, finished_in_run=done))
    log.info("queue runner stopped after %s catalogue(s): %s", done, outcome["stop_reason"] or worker.status.get())
    return 3 if outcome["stop_reason"] == "source_blocked" else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--studio", type=Path, required=True, help="directory of the Catalogue Studio modules")
    parser.add_argument("--db", type=Path, required=True, help="Studio SQLite database")
    parser.add_argument("--state", type=Path, help="JSON file with the current state for the CRM agent")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    go = sub.add_parser("run")
    go.add_argument("--resume", action="store_true", help="re-queue paused catalogues and clear a source block")
    go.add_argument("--max-catalogues", type=int, help="stop after this many catalogues")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    db = args.db.resolve()
    if not db.is_file():
        parser.error(f"database not found: {db}")
    if args.command == "status":
        print(json.dumps(snapshot(db), ensure_ascii=False, indent=1))
        return 0
    collector = load_collector(args.studio.resolve(), db)
    return run(collector, db, resume=args.resume, limit=args.max_catalogues, state=args.state)


if __name__ == "__main__":
    sys.exit(main())
