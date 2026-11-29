"""Additive local records for run history and reviewable synchronization."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
import sqlite3


def now():
    return datetime.now(timezone.utc).isoformat()


def prepare(db, path, *, fresh=False):
    db.execute("BEGIN IMMEDIATE")
    with db:
        if db.execute("PRAGMA user_version").fetchone()[0] == 20:
            return
        if not fresh:
            backup = Path(path).with_name(f"local_aleto-before-v20-{uuid4().hex}.sqlite3")
            with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(backup)) as target:
                source.backup(target)
        for statement in """
        CREATE TABLE IF NOT EXISTS collection_runs (
            id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id),
            mode TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
            processed INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS studio_sync (
            id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id),
            batch_hash TEXT NOT NULL, payload BLOB NOT NULL, server_id TEXT,
            report TEXT, status TEXT NOT NULL DEFAULT 'queued', updated_at TEXT NOT NULL,
            UNIQUE(job_id,batch_hash)
        );
        CREATE TABLE IF NOT EXISTS name_rules (
            original TEXT PRIMARY KEY, canonical TEXT NOT NULL
        );
    """.strip().split(";"):
            if statement.strip():
                db.execute(statement)
        db.execute("""INSERT INTO collection_runs(job_id,mode,started_at,status,processed,errors)
                      SELECT j.id,'legacy',j.created_at,j.status,
                          (SELECT count(*) FROM pages p WHERE p.job_id=j.id AND status IN ('done','failed')),
                          COALESCE((SELECT sum(errors) FROM pages p WHERE p.job_id=j.id),0)
                      FROM jobs j WHERE NOT EXISTS(SELECT 1 FROM collection_runs r WHERE r.job_id=j.id)""")
        db.execute("PRAGMA user_version=20")


def metrics(db):
    counts = db.execute("""WITH offers AS (
        SELECT article,
            MAX(COALESCE(json_extract(payload,'$.oem'),'')<>'') AS oem,
            MAX(COALESCE(json_extract(payload,'$.price_uah'),'')<>'' OR
                COALESCE(json_extract(payload,'$.price_usd'),'')<>'') AS priced
        FROM catalogue_records WHERE json_valid(payload) GROUP BY article)
        SELECT count(*),COALESCE(sum(oem),0),COALESCE(sum(priced),0),COALESCE(sum(oem AND priced),0)
        FROM offers""").fetchone()
    catalogues = db.execute("""SELECT j.manufacturer,j.model,count(DISTINCT p.article) AS offers
        FROM jobs j JOIN catalogue_records p ON p.job_id=j.id GROUP BY lower(j.manufacturer),lower(j.model)
        ORDER BY offers DESC""").fetchall()
    return dict(offers=counts[0], oem=counts[1], prices=counts[2], both=counts[3],
                vehicles=db.execute('SELECT count(*) FROM vehicles').fetchone()[0],
                catalogues=catalogues,
                synced=db.execute("SELECT count(*) FROM studio_sync WHERE status='applied'").fetchone()[0])


def run_start(db, job_id, update_prices):
    return db.execute('INSERT INTO collection_runs(job_id,mode,started_at,status) VALUES (?,?,?,?)',
                      (job_id, 'prices' if update_prices else 'collect', now(), 'running')).lastrowid


def run_finish(db, run_id, status):
    db.execute('UPDATE collection_runs SET status=?,finished_at=? WHERE id=?', (status, now(), run_id))
