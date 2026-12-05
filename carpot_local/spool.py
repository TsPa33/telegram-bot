import sqlite3
from contextlib import contextmanager
from datetime import timedelta

from bridge_types import now

SCHEMA = """
CREATE TABLE IF NOT EXISTS binding (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    project TEXT NOT NULL,
    agent TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS queue (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS witnesses (
    session TEXT PRIMARY KEY,
    pid INTEGER NOT NULL,
    created REAL NOT NULL,
    observed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS statistics (id INTEGER PRIMARY KEY, dropped INTEGER NOT NULL);
INSERT OR IGNORE INTO statistics VALUES (1, 0);
"""


@contextmanager
def open_queue(state):
    conn = sqlite3.connect(state / "queue.sqlite3", timeout=0.5)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def initialize(state):
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open_queue(state) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)


def _bind(conn, config):
    conn.execute("INSERT OR IGNORE INTO binding VALUES (1, ?, ?)", (config.project, config.agent_id))
    row = conn.execute("SELECT project, agent FROM binding WHERE id = 1").fetchone()
    if tuple(row) != (config.project, config.agent_id):
        raise ValueError("Local state is bound to another agent or project")


def bind(state, config):
    with open_queue(state) as conn:
        _bind(conn, config)


def enqueue(state, event, config, witness=None):
    with open_queue(state) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _bind(conn, config)
        if conn.execute("SELECT count(*) FROM queue").fetchone()[0] >= config.queue_size:
            conn.execute("UPDATE statistics SET dropped = min(dropped + 1, 2147483647)")
            return
        conn.execute("INSERT INTO queue (event) VALUES (?)", (event.model_dump_json(),))
        if witness:
            conn.execute("""
                INSERT INTO witnesses VALUES (?, ?, ?, ?)
                ON CONFLICT (session) DO UPDATE SET pid=excluded.pid, created=excluded.created, observed=excluded.observed
                WHERE excluded.observed >= witnesses.observed
                """, (str(event.session_id), *witness, event.occurred_at.isoformat()))


def pending(state):
    with open_queue(state) as conn:
        return conn.execute("SELECT seq, event FROM queue ORDER BY seq LIMIT 50").fetchall()


def acknowledge(state, rows, dropped=False):
    with open_queue(state) as conn:
        conn.executemany("DELETE FROM queue WHERE seq = ?", [(row["seq"],) for row in rows])
        if dropped:
            conn.execute("UPDATE statistics SET dropped = min(dropped + ?, 2147483647)", (len(rows),))


def counts(state):
    with open_queue(state) as conn:
        return conn.execute("""
            SELECT (SELECT count(*) FROM queue) AS pending_events, dropped AS dropped_events FROM statistics
            """).fetchone()


def witnesses(state):
    with open_queue(state) as conn:
        conn.execute("DELETE FROM witnesses WHERE observed < ?", ((now() - timedelta(days=30)).isoformat(),))
        return conn.execute("SELECT * FROM witnesses ORDER BY observed DESC LIMIT 100").fetchall()
