from importlib.resources import files

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool


class Database:
    def __init__(self, dsn):
        self.pool = ConnectionPool(
            dsn, open=False, min_size=1, max_size=8, timeout=5,
            kwargs={"row_factory": dict_row, "connect_timeout": 5,
                    "options": "-c statement_timeout=8000"},
        )

    def migrate(self):
        with self.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(172906151)")
            conn.execute("CREATE TABLE IF NOT EXISTS bridge_schema (name text PRIMARY KEY)")
            done = {row["name"] for row in conn.execute("SELECT name FROM bridge_schema")}
            migrations = files("bridge_server").joinpath("migrations")
            for migration in sorted(migrations.iterdir(), key=lambda item: item.name):
                if migration.name.endswith(".sql") and migration.name not in done:
                    conn.execute(migration.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO bridge_schema VALUES (%s)", (migration.name,))

    def prune(self, days):
        with self.pool.connection() as conn:
            if not conn.execute("SELECT pg_try_advisory_xact_lock(172906152) AS locked").fetchone()["locked"]:
                return
            conn.execute("DELETE FROM request_nonces WHERE received_at < now() - interval '15 minutes'")
            conn.execute("DELETE FROM rate_buckets WHERE minute < now() - interval '10 minutes'")
            conn.execute("DELETE FROM audit WHERE recorded_at < now() - make_interval(days => %s)", (days,))
            conn.execute("DELETE FROM events WHERE occurred_at < now() - make_interval(days => %s)", (days,))

    def ping(self):
        with self.pool.connection() as conn:
            conn.execute("SELECT 1 FROM bridge_schema LIMIT 1")

    def rate(self, actor, limit):
        with self.pool.connection() as conn:
            return conn.execute("""
                INSERT INTO rate_buckets AS b VALUES (%s, date_trunc('minute', now()), 1)
                ON CONFLICT (principal, minute) DO UPDATE SET hits = b.hits + 1
                WHERE b.hits < %s RETURNING hits
                """, (actor, limit)).fetchone() is not None

    def nonce(self, project, agent, nonce):
        with self.pool.connection() as conn:
            return conn.execute("""
                INSERT INTO request_nonces (project, agent_id, nonce) VALUES (%s, %s, %s)
                ON CONFLICT DO NOTHING RETURNING nonce
                """, (project, agent, nonce)).fetchone() is not None

    def audit(self, project, actor, operation, outcome):
        with self.pool.connection() as conn:
            conn.execute("""
                INSERT INTO audit (project, actor, operation, outcome) VALUES (%s, %s, %s, %s)
                """, (project, actor, operation, outcome))

    def register(self, project, agent):
        with self.pool.connection() as conn:
            conn.execute("""
                INSERT INTO agents (project, agent_id) VALUES (%s, %s) ON CONFLICT DO NOTHING
                """, (project, agent))

    def heartbeat(self, project, agent, heartbeat):
        with self.pool.connection() as conn:
            return conn.execute("""
                UPDATE agents SET heartbeat_at = now(), pending_events = %s, dropped_events = %s, processes = %s
                WHERE project = %s AND agent_id = %s
                """, (heartbeat.pending_events, heartbeat.dropped_events,
                      Jsonb([item.model_dump(mode="json") for item in heartbeat.processes]), project, agent)).rowcount

    def ingest(self, project, agent, events):
        with self.pool.connection() as conn:
            # Serialize publication within the project for stable ingestion cursors.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 314159))", (project,))
            if not conn.execute("""
                SELECT 1 FROM agents WHERE project = %s AND agent_id = %s FOR UPDATE
                """, (project, agent)).fetchone():
                return None
            inserted = 0
            for event in events:
                inserted += conn.execute("""
                    INSERT INTO events (project, agent_id, event_id, session_id, kind, occurred_at, data)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (project, agent_id, event_id) DO NOTHING
                    """, (project, agent, event.id, event.session_id, event.kind.value,
                          event.occurred_at, Jsonb(event.data.model_dump(exclude_none=True)))).rowcount
            return inserted

    def agent_rows(self, project):
        with self.pool.connection() as conn:
            return conn.execute("""
                SELECT a.*, (SELECT max(occurred_at) FROM events e
                    WHERE e.project = a.project AND e.agent_id = a.agent_id) AS last_activity_at
                FROM agents a WHERE project = %s ORDER BY agent_id
                """, (project,)).fetchall()

    def session_rows(self, project, session_id, agent_id, after, limit):
        with self.pool.connection() as conn:
            return conn.execute("""
                WITH sessions AS (
                    SELECT agent_id, session_id, min(occurred_at) AS first_observed_at,
                        max(occurred_at) AS last_activity_at
                    FROM events WHERE project = %(project)s
                        AND (%(session)s::uuid IS NULL OR session_id = %(session)s)
                        AND (%(agent)s::text IS NULL OR agent_id = %(agent)s)
                        AND (%(after_agent)s::text IS NULL OR (agent_id, session_id) >
                            (%(after_agent)s, %(after_session)s::uuid))
                    GROUP BY agent_id, session_id ORDER BY agent_id, session_id LIMIT %(limit)s
                )
                SELECT s.*, lifecycle.kind AS lifecycle, lifecycle.occurred_at AS lifecycle_at,
                    work.kind AS latest_work_event, work.occurred_at AS work_observed_at,
                    turn.occurred_at AS current_turn_started_at
                FROM sessions s
                LEFT JOIN LATERAL (
                    SELECT kind, occurred_at FROM events e WHERE e.project = %(project)s
                        AND e.agent_id = s.agent_id AND e.session_id = s.session_id
                        AND kind IN ('session_start', 'session_end')
                        AND (kind <> 'session_start' OR coalesce(data->>'reason', '') <> 'compact')
                    ORDER BY occurred_at DESC, seq DESC LIMIT 1
                ) lifecycle ON true
                LEFT JOIN LATERAL (
                    SELECT kind, occurred_at FROM events e WHERE e.project = %(project)s
                        AND e.agent_id = s.agent_id AND e.session_id = s.session_id
                        AND (kind IN ('turn_start', 'turn_stop', 'turn_failure', 'permission_request',
                          'permission_denied', 'tool_ok', 'tool_error', 'task_created', 'task_completion_requested')
                          OR kind = 'session_start' AND data->>'reason' IN ('startup', 'clear', 'resume'))
                    ORDER BY occurred_at DESC, seq DESC LIMIT 1
                ) work ON true
                LEFT JOIN LATERAL (
                    SELECT occurred_at FROM events e WHERE e.project = %(project)s
                        AND e.agent_id = s.agent_id AND e.session_id = s.session_id
                        AND kind = 'turn_start'
                        AND (lifecycle.kind IS DISTINCT FROM 'session_start' OR occurred_at >= lifecycle.occurred_at)
                    ORDER BY occurred_at DESC, seq DESC LIMIT 1
                ) turn ON true
                ORDER BY s.agent_id, s.session_id
                """, {"project": project, "session": session_id, "agent": agent_id,
                      "after_agent": after[0] if after else None, "after_session": after[1] if after else None,
                      "limit": limit}).fetchall()

    def event_rows(self, project, session, agent, before, limit, view, since=None, until=None, until_seq=None):
        predicates = {
            "events": "TRUE",
            "files": "kind = 'tool_ok' AND data ? 'file'",
            "tests": "kind IN ('tool_ok', 'tool_error') AND data ? 'suite'",
            "blockers": "kind IN ('permission_request', 'permission_denied', 'tool_error', 'turn_failure')",
            "turn_anchor": "kind IN ('turn_start', 'session_start', 'session_end') AND coalesce(data->>'reason', '') <> 'compact'",
            "report": "kind IN ('turn_stop', 'turn_failure')",
            "checkpoint": "kind IN ('turn_stop', 'checkpoint') AND data ? 'commit'",
        }
        order = "occurred_at DESC, seq DESC" if view in ("report", "checkpoint", "turn_anchor") else "seq DESC"
        with self.pool.connection() as conn:
            return conn.execute(f"""
                SELECT seq, agent_id, session_id, event_id, kind, occurred_at, received_at, data
                FROM events
                WHERE project = %(project)s AND ({predicates[view]})
                    AND (%(session)s::uuid IS NULL OR session_id = %(session)s)
                    AND (%(agent)s::text IS NULL OR agent_id = %(agent)s)
                    AND (%(before)s::bigint IS NULL OR seq < %(before)s)
                    AND (%(since)s::timestamptz IS NULL OR occurred_at >= %(since)s)
                    AND (%(until)s::timestamptz IS NULL OR
                        (occurred_at, seq) <= (%(until)s, %(until_seq)s::bigint))
                ORDER BY {order} LIMIT %(limit)s
                """, {"project": project, "session": session, "agent": agent, "before": before,
                      "limit": limit, "since": since, "until": until, "until_seq": until_seq}).fetchall()

    def current_session(self, project, agent_id):
        with self.pool.connection() as conn:
            return conn.execute("""
                WITH last_activity AS (
                    SELECT DISTINCT ON (agent_id, session_id) agent_id, session_id, occurred_at, seq
                    FROM events WHERE project = %(project)s AND (%(agent)s::text IS NULL OR agent_id = %(agent)s)
                    ORDER BY agent_id, session_id, occurred_at DESC, seq DESC
                )
                SELECT a.agent_id, a.session_id FROM last_activity a
                LEFT JOIN LATERAL (
                    SELECT kind FROM events e
                    WHERE e.project = %(project)s AND e.agent_id = a.agent_id AND e.session_id = a.session_id
                        AND kind IN ('session_start', 'session_end')
                        AND coalesce(data->>'reason', '') <> 'compact'
                    ORDER BY e.occurred_at DESC, e.seq DESC LIMIT 1
                ) lifecycle ON true
                ORDER BY (lifecycle.kind IS NOT DISTINCT FROM 'session_end'), a.occurred_at DESC, a.seq DESC LIMIT 1
                """, {"project": project, "agent": agent_id}).fetchone()
