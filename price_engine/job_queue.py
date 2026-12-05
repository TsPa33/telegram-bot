"""Server queue of price jobs. One SQLite file or one PostgreSQL schema; every transition is one serialised transaction.

queued -> running -> completed | no_results | failed | cancelled. A lost lease returns the job to queued while
attempts remain. worker_offline is what a reader sees for a queued job while no worker reports; the job stays in the
queue and continues by itself when a worker returns.

Point jobs (a person waits for one part) are taken before bulk ones. One question asked by several requesters at the
same time is searched once: a queued twin waits while the question runs and receives the same answer.

PostgreSQL (``postgresql://…``) keeps the same tables in the schema ``price_queue`` and serialises transitions with a
transaction-level advisory lock, which is what BEGIN IMMEDIATE does for SQLite.
"""
import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from price_engine.contract import TERMINAL, PriceRequest, PriceResult, canonical, fingerprint

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, seq INTEGER NOT NULL, requester TEXT NOT NULL, idempotency_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
    request TEXT NOT NULL, refresh INTEGER NOT NULL, state TEXT NOT NULL CHECK (state IN ('queued','running','completed','no_results','failed','cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL, not_before REAL NOT NULL, expires_at REAL NOT NULL,
    worker_id TEXT, instance TEXT, lease TEXT, lease_until REAL, deadline REAL, result TEXT, result_hash TEXT, error TEXT NOT NULL DEFAULT '', reused_from TEXT,
    UNIQUE (requester, idempotency_key));
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, seq);
CREATE INDEX IF NOT EXISTS jobs_question ON jobs(fingerprint, state);
CREATE TABLE IF NOT EXISTS workers (id TEXT PRIMARY KEY, instance TEXT NOT NULL, last_seen REAL NOT NULL, info TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, at REAL NOT NULL, event TEXT NOT NULL);
"""


PG_SCHEMA = SCHEMA.replace("id INTEGER PRIMARY KEY, job_id", "id BIGSERIAL PRIMARY KEY, job_id").replace(" REAL", " DOUBLE PRECISION")
LOCK = 7_302_646_515  # advisory lock of the queue: one transition at a time, as in SQLite


class Row(tuple):
    """A result row read by position and by column name, like sqlite3.Row."""

    def __new__(cls, names, values):
        row = super().__new__(cls, values)
        row.names = names
        return row

    def __getitem__(self, key):
        return super().__getitem__(self.names[key] if isinstance(key, str) else key)

    def keys(self):
        return list(self.names)


class Postgres:
    """The few calls JobQueue makes on a sqlite3 connection, on PostgreSQL."""

    def __init__(self, url):
        import psycopg

        def rows(cursor):
            names = {d.name: i for i, d in enumerate(cursor.description or ())}
            return lambda values: Row(names, values)

        self.db = psycopg.connect(url, autocommit=True, row_factory=rows, options="-c search_path=price_queue", connect_timeout=10)

    def execute(self, sql, params=()):
        if sql in ("BEGIN IMMEDIATE",):
            self.db.execute("BEGIN")
            return self.db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        sql = sql.replace("INSERT OR REPLACE INTO workers VALUES (?,?,?,?)",
                          "INSERT INTO workers VALUES (?,?,?,?) ON CONFLICT (id) DO UPDATE SET instance=excluded.instance,last_seen=excluded.last_seen,info=excluded.info")
        sql = sql.replace("max(expires_at,?)", "GREATEST(expires_at,?)").replace("?", "%s")
        return self.db.execute(sql, params)

    def close(self):
        self.db.close()


class QueueError(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(code)


@dataclass(frozen=True)
class Limits:
    max_attempts: int = 3
    lease_seconds: int = 60
    job_seconds: int = 300          # hard limit of one attempt, renewals included
    retry_seconds: int = 15         # doubled after every failed attempt
    queue_seconds: int = 3600       # a job nobody took is closed
    max_running: int = 2
    max_waiting: int = 100
    per_requester_hour: int = 60
    worker_offline_seconds: int = 45
    result_ttl_seconds: int = 72 * 3600
    no_results_ttl_seconds: int = 3600
    keep_seconds: int = 90 * 86400


def iso(moment):
    return datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds") if moment else None


class JobQueue:
    def __init__(self, path, limits=Limits(), clock=time.time):
        self.limits, self.clock = limits, clock
        url = str(path).replace("postgresql+psycopg://", "postgresql://", 1)  # the form the Warehouse settings use
        self.url = url if url.startswith(("postgresql://", "postgres://")) else None
        if self.url:
            self.path = None
            with closing(self._connect_pg(schema=False)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.db.execute("CREATE SCHEMA IF NOT EXISTS price_queue")
                for statement in filter(str.strip, PG_SCHEMA.split(";")):
                    db.db.execute(statement)
                db.db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS priority INTEGER NOT NULL DEFAULT 0")
                db.db.execute("COMMIT")
            return
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            if "priority" not in {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}:
                db.execute("ALTER TABLE jobs ADD COLUMN priority INTEGER NOT NULL DEFAULT 0")  # databases of Price Engine 1.0

    def _connect_pg(self, schema=True):
        return Postgres(self.url)

    def _connect(self):
        if self.url:
            return self._connect_pg()
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def _write(self):
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    @staticmethod
    def _event(db, job_id, at, event):
        db.execute("INSERT INTO events(job_id,at,event) VALUES (?,?,?)", (job_id, at, event))

    def _release(self, db, job, now, reason):
        """A running attempt ended without a result: try again later or give up."""
        if job["attempts"] >= self.limits.max_attempts:
            self._close(db, job["id"], "failed", now, error=reason)
        else:
            wait = self.limits.retry_seconds * 2 ** (job["attempts"] - 1)
            db.execute("UPDATE jobs SET state='queued',lease=NULL,lease_until=NULL,not_before=?,updated_at=?,error=?,expires_at=max(expires_at,?) WHERE id=?",
                       (now + wait, now, reason, now + wait + self.limits.queue_seconds, job["id"]))
            self._event(db, job["id"], now, "requeued:" + reason)

    def _close(self, db, job_id, state, now, *, error="", result=None, result_hash=None):
        db.execute("UPDATE jobs SET state=?,updated_at=?,error=?,result=?,result_hash=?,lease_until=NULL WHERE id=?", (state, now, error, result, result_hash, job_id))
        self._event(db, job_id, now, state + (":" + error if error else ""))

    def _sweep(self, db, now):
        for job in db.execute("SELECT * FROM jobs WHERE state='running' AND (lease_until<? OR deadline<?)", (now, now)).fetchall():
            self._release(db, job, now, "lease_expired" if job["lease_until"] < now else "timeout")
        for job in db.execute("SELECT id FROM jobs WHERE state='queued' AND expires_at<?", (now,)).fetchall():
            self._close(db, job["id"], "failed", now, error="queue_expired" if self._online(db, now) else "worker_offline_too_long")
        db.execute("DELETE FROM events WHERE at<?", (now - self.limits.keep_seconds,))
        db.execute("DELETE FROM jobs WHERE state IN ('completed','no_results','failed','cancelled') AND updated_at<?", (now - self.limits.keep_seconds,))

    def _online(self, db, now):
        return db.execute("SELECT 1 FROM workers WHERE last_seen>=? LIMIT 1", (now - self.limits.worker_offline_seconds,)).fetchone() is not None

    # ---------------------------------------------------------------- client side

    def submit(self, requester, idempotency_key, request: PriceRequest, refresh=False, *, priority="point"):
        """One user action = one logical job. Returns (view, created)."""
        now, limits, key = self.clock(), self.limits, fingerprint(request)
        with self._write() as db:
            self._sweep(db, now)
            known = db.execute("SELECT * FROM jobs WHERE requester=? AND idempotency_key=?", (requester, idempotency_key)).fetchone()
            if known:
                if (known["fingerprint"], known["refresh"]) != (key, int(refresh)):
                    raise QueueError(409, "idempotency_key_reused")
                return self._view(db, known, now), False
            same = db.execute("SELECT * FROM jobs WHERE requester=? AND fingerprint=? AND state IN ('queued','running') ORDER BY seq LIMIT 1", (requester, key)).fetchone()
            if same:
                return self._view(db, same, now), False
            if db.execute("SELECT count(*) FROM jobs WHERE requester=? AND created_at>?", (requester, now - 3600)).fetchone()[0] >= limits.per_requester_hour:
                raise QueueError(429, "too_many_requests")
            ready = None if refresh else db.execute(
                """SELECT * FROM jobs WHERE fingerprint=? AND reused_from IS NULL AND (state='completed' AND updated_at>=? OR state='no_results' AND updated_at>=?)
                   ORDER BY updated_at DESC LIMIT 1""", (key, now - limits.result_ttl_seconds, now - limits.no_results_ttl_seconds)).fetchone()
            if not ready and db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= limits.max_waiting:
                raise QueueError(503, "queue_full")
            job_id = str(uuid.uuid4())
            seq = db.execute("SELECT COALESCE(max(seq),0)+1 FROM jobs").fetchone()[0]
            db.execute("""INSERT INTO jobs(id,seq,requester,idempotency_key,fingerprint,request,refresh,state,created_at,updated_at,not_before,expires_at,
                                           result,result_hash,reused_from,priority) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (job_id, seq, requester, idempotency_key, key, json.dumps(request.model_dump(mode="json"), ensure_ascii=False), int(refresh),
                        ready["state"] if ready else "queued", now, now, now, now + limits.queue_seconds,
                        ready["result"] if ready else None, ready["result_hash"] if ready else None, ready["id"] if ready else None,
                        0 if priority == "point" else 10))
            self._event(db, job_id, now, "reused" if ready else "queued")
            return self._view(db, db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone(), now), True

    def get(self, requester, job_id):
        now = self.clock()
        with self._write() as db:
            self._sweep(db, now)
            return self._view(db, self._owned(db, requester, job_id), now)

    def cancel(self, requester, job_id):
        now = self.clock()
        with self._write() as db:
            self._sweep(db, now)
            job = self._owned(db, requester, job_id)
            if job["state"] == "cancelled":
                return self._view(db, job, now)
            if job["state"] in TERMINAL:
                raise QueueError(409, "already_finished")
            self._close(db, job_id, "cancelled", now)
            return self._view(db, self._owned(db, requester, job_id), now)

    @staticmethod
    def _owned(db, requester, job_id):
        job = db.execute("SELECT * FROM jobs WHERE id=? AND requester=?", (job_id, requester)).fetchone()
        if not job:
            raise QueueError(404, "job_not_found")
        return job

    def _view(self, db, job, now):
        online = self._online(db, now)
        state = "worker_offline" if job["state"] == "queued" and not online else job["state"]
        return dict(job_id=job["id"], state=state, terminal=job["state"] in TERMINAL, worker_online=online, attempts=job["attempts"],
                    created_at=iso(job["created_at"]), updated_at=iso(job["updated_at"]), error=job["error"],
                    reused=job["reused_from"] is not None, result=json.loads(job["result"]) if job["result"] else None)

    def audit(self, job_id):
        with closing(self._connect()) as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not job:
                raise QueueError(404, "job_not_found")
            return dict(job_id=job_id, request=json.loads(job["request"]), result=json.loads(job["result"]) if job["result"] else None,
                        result_hash=job["result_hash"], worker_id=job["worker_id"], reused_from=job["reused_from"],
                        events=[dict(at=iso(e["at"]), event=e["event"]) for e in db.execute("SELECT * FROM events WHERE job_id=? ORDER BY id", (job_id,))])

    def status(self):
        now = self.clock()
        with closing(self._connect()) as db:
            return dict(worker_online=self._online(db, now), jobs=dict(db.execute("SELECT state,count(*) FROM jobs GROUP BY state").fetchall()),
                        waiting=dict(point=db.execute("SELECT count(*) FROM jobs WHERE state='queued' AND priority=0").fetchone()[0],
                                     bulk=db.execute("SELECT count(*) FROM jobs WHERE state='queued' AND priority>0").fetchone()[0]),
                        last_hour=dict(db.execute("SELECT state,count(*) FROM jobs WHERE updated_at>=? GROUP BY state", (now - 3600,)).fetchall()),
                        workers=[dict(id=w["id"], last_seen=iso(w["last_seen"]), info=json.loads(w["info"])) for w in db.execute("SELECT * FROM workers ORDER BY id")])

    # ---------------------------------------------------------------- worker side

    def claim(self, worker_id, instance, info):
        """Register the worker and lease the oldest ready job, or None."""
        now, limits = self.clock(), self.limits
        with self._write() as db:
            # A restarted worker cannot finish what its previous process held.
            for job in db.execute("SELECT * FROM jobs WHERE state='running' AND worker_id=? AND instance<>?", (worker_id, instance)).fetchall():
                self._release(db, job, now, "worker_restarted")
            self._sweep(db, now)
            db.execute("INSERT OR REPLACE INTO workers VALUES (?,?,?,?)", (worker_id, instance, now, json.dumps(info, ensure_ascii=False)))
            if db.execute("SELECT count(*) FROM jobs WHERE state='running'").fetchone()[0] >= limits.max_running or db.execute(
                    "SELECT 1 FROM jobs WHERE state='running' AND worker_id=?", (worker_id,)).fetchone():
                return None
            # The same question already running elsewhere is not searched a second time; its twins get its answer.
            job = db.execute("""SELECT * FROM jobs q WHERE state='queued' AND not_before<=?
                                AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.state='running' AND r.fingerprint=q.fingerprint)
                                ORDER BY priority, seq LIMIT 1""", (now,)).fetchone()
            if not job:
                return None
            lease = secrets.token_hex(16)
            db.execute("""UPDATE jobs SET state='running',attempts=attempts+1,worker_id=?,instance=?,lease=?,lease_until=?,deadline=?,updated_at=?,error='' WHERE id=?""",
                       (worker_id, instance, lease, now + limits.lease_seconds, now + limits.job_seconds, now, job["id"]))
            self._event(db, job["id"], now, "running")
            return dict(job_id=job["id"], lease=lease, lease_seconds=limits.lease_seconds, job_seconds=limits.job_seconds, attempt=job["attempts"] + 1,
                        refresh=bool(job["refresh"]), request=json.loads(job["request"]))

    def _leased(self, db, job_id, lease, now):
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job or job["lease"] != lease:
            raise QueueError(409, "lease_lost")
        if job["state"] != "running" or job["lease_until"] < now or job["deadline"] < now:
            raise QueueError(409, "cancelled" if job["state"] == "cancelled" else "lease_lost")
        return job

    def renew(self, job_id, lease):
        now = self.clock()
        with self._write() as db:
            job = self._leased(db, job_id, lease, now)
            db.execute("UPDATE jobs SET lease_until=? WHERE id=?", (min(now + self.limits.lease_seconds, job["deadline"]), job_id))
            db.execute("UPDATE workers SET last_seen=? WHERE id=?", (now, job["worker_id"]))

    def complete(self, job_id, lease, result: PriceResult):
        now, data = self.clock(), result.model_dump(mode="json")
        digest = hashlib.sha256(canonical(data)).hexdigest()
        with self._write() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job and job["lease"] == lease and job["state"] in ("completed", "no_results") and job["result_hash"] == digest:
                return  # the answer to the first delivery was lost; nothing to do
            job = self._leased(db, job_id, lease, now)
            if data["fingerprint"] != job["fingerprint"]:
                raise QueueError(422, "result_of_another_request")
            self._close(db, job_id, data["status"], now, result=json.dumps(data, ensure_ascii=False), result_hash=digest)
            for twin in db.execute("SELECT id FROM jobs WHERE state='queued' AND fingerprint=? AND refresh=0", (job["fingerprint"],)).fetchall():
                db.execute("UPDATE jobs SET reused_from=? WHERE id=?", (job_id, twin["id"]))
                self._close(db, twin["id"], data["status"], now, result=json.dumps(data, ensure_ascii=False), result_hash=digest)

    def fail(self, job_id, lease, code):
        now = self.clock()
        with self._write() as db:
            self._release(db, self._leased(db, job_id, lease, now), now, code)
