"""Data Studio hub (carpot.data-studio.v1): the Debian agent reports, the CRM reads and gives commands.

The agent connects out over HTTPS; nothing connects to Debian. The hub keeps, in the database of the price queue:
  agents    the last state an agent reported (queue, current catalogue, server load, disk, database, backup);
  commands  what an administrator asked the agent to do and what the agent answered;
  metrics   one row per agent and hour: counters of the parser database at that hour, as the agent measured them.
            Hours before the first report come from the history the parser database itself keeps; nothing is invented.
There are no offers, prices of a workspace, VINs or customers here.
"""
import json
import time
import uuid
from datetime import datetime, timezone

COMMANDS = {
    "queue.start": "запустити чергу каталогів",
    "queue.pause": "призупинити після поточного запиту",
    "queue.resume": "продовжити призупинене й зняти блокування джерела",
    "queue.retry": "повернути невдалі каталоги в чергу",
    "queue.enqueue": "додати каталоги до черги",
    "queue.priority": "змінити пріоритет каталогу",
    "queue.order": "змінити порядок черги",
    "point_search": "точковий пошук ціни за OEM",
    "base.search": "пошук в інформаційній базі",
    "errors.clear": "очистити журнал помилок агента",
}
WRITES = {"queue.start", "queue.resume", "queue.retry", "queue.enqueue", "queue.priority", "queue.order", "errors.clear"}
SERIES = ("offers", "oem", "prices", "price_history", "pages", "catalogues_done", "errors")
SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_agents (id TEXT PRIMARY KEY, last_seen REAL NOT NULL, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS studio_commands (id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, type TEXT NOT NULL, args TEXT NOT NULL, state TEXT NOT NULL,
    issued_at REAL NOT NULL, issued_by TEXT NOT NULL, taken_at REAL, finished_at REAL, result TEXT, error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS studio_commands_agent ON studio_commands(agent_id, state, issued_at);
CREATE TABLE IF NOT EXISTS studio_metrics (agent_id TEXT NOT NULL, hour TEXT NOT NULL, data TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY (agent_id, hour));
"""
OFFLINE_SECONDS = 120
COMMAND_SECONDS = 15 * 60          # an untaken or unanswered command is closed as expired
KEEP_COMMANDS = 1000


def iso(moment):
    return datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds") if moment else None


class StudioHub:
    def __init__(self, queue, clock=time.time):
        self.queue, self.clock = queue, clock
        with queue._write() as db:
            for statement in filter(str.strip, SCHEMA.split(";")):
                db.execute(statement)

    # ---------------------------------------------------------------- agent side

    def heartbeat(self, agent_id, state):
        """Stores the state and hands over the commands waiting for this agent (each one once)."""
        now = self.clock()
        with self.queue._write() as db:
            db.execute("INSERT INTO studio_agents(id,last_seen,state) VALUES (?,?,?) ON CONFLICT (id) DO UPDATE SET last_seen=excluded.last_seen,state=excluded.state",
                       (agent_id, now, json.dumps(state, ensure_ascii=False)))
            db.execute("UPDATE studio_commands SET state='expired',finished_at=? WHERE state IN ('queued','taken') AND issued_at<?", (now, now - COMMAND_SECONDS))
            rows = db.execute("SELECT * FROM studio_commands WHERE agent_id=? AND state='queued' ORDER BY issued_at", (agent_id,)).fetchall()
            for row in rows:
                db.execute("UPDATE studio_commands SET state='taken',taken_at=? WHERE id=?", (now, row["id"]))
            return [dict(id=r["id"], type=r["type"], args=json.loads(r["args"]), issued_at=iso(r["issued_at"])) for r in rows]

    def result(self, agent_id, command_id, state, result, error=""):
        now = self.clock()
        with self.queue._write() as db:
            row = db.execute("SELECT state FROM studio_commands WHERE id=? AND agent_id=?", (command_id, agent_id)).fetchone()
            if not row:
                return False
            if row["state"] == "taken":
                db.execute("UPDATE studio_commands SET state=?,result=?,error=?,finished_at=? WHERE id=?",
                           (state, json.dumps(result, ensure_ascii=False), error[:300], now, command_id))
            return True

    def metrics(self, agent_id, hours, source):
        """Idempotent by (agent, hour). A measured hour is never replaced by a reconstructed one."""
        with self.queue._write() as db:
            for item in hours:
                db.execute("""INSERT INTO studio_metrics(agent_id,hour,data,source) VALUES (?,?,?,?) ON CONFLICT (agent_id,hour) DO UPDATE
                              SET data=excluded.data,source=excluded.source WHERE studio_metrics.source<>'measured' OR excluded.source='measured'""",
                           (agent_id, item["hour"], json.dumps({k: item[k] for k in SERIES if k in item}), source))
        return len(hours)

    # ---------------------------------------------------------------- administrator side

    def agents(self):
        now = self.clock()
        with self.queue._write() as db:
            return [dict(id=r["id"], online=r["last_seen"] >= now - OFFLINE_SECONDS, last_seen=iso(r["last_seen"]), state=json.loads(r["state"]))
                    for r in db.execute("SELECT * FROM studio_agents ORDER BY id").fetchall()]

    def command(self, agent_id, kind, args, who):
        if kind not in COMMANDS:
            raise ValueError("unknown_command")
        now = self.clock()
        with self.queue._write() as db:
            if kind in WRITES and db.execute("SELECT 1 FROM studio_commands WHERE agent_id=? AND type=? AND args=? AND state IN ('queued','taken')",
                                             (agent_id, kind, json.dumps(args, sort_keys=True))).fetchone():
                raise ValueError("same_command_waiting")
            command_id = str(uuid.uuid4())
            db.execute("INSERT INTO studio_commands(id,agent_id,type,args,state,issued_at,issued_by) VALUES (?,?,?,?,?,?,?)",
                       (command_id, agent_id, kind, json.dumps(args, sort_keys=True), "queued", now, who[:80]))
            old = db.execute("SELECT id FROM studio_commands ORDER BY issued_at DESC LIMIT 1 OFFSET ?", (KEEP_COMMANDS,)).fetchone()
            if old:
                db.execute("DELETE FROM studio_commands WHERE issued_at<(SELECT issued_at FROM studio_commands WHERE id=?)", (old["id"],))
            return command_id

    def commands(self, agent_id, limit=50, command_id=None):
        with self.queue._write() as db:
            rows = db.execute("SELECT * FROM studio_commands WHERE agent_id=? AND (CAST(? AS TEXT) IS NULL OR id=CAST(? AS TEXT)) ORDER BY issued_at DESC LIMIT ?",
                              (agent_id, command_id, command_id, limit)).fetchall()
            return [dict(id=r["id"], type=r["type"], args=json.loads(r["args"]), state=r["state"], issued_at=iso(r["issued_at"]), issued_by=r["issued_by"],
                         finished_at=iso(r["finished_at"]), result=json.loads(r["result"]) if r["result"] else None, error=r["error"]) for r in rows]

    def series(self, agent_id, since=None):
        """Hourly rows, oldest first. ``source`` says whether an hour was measured or read from the parser's own history."""
        with self.queue._write() as db:
            rows = db.execute("SELECT * FROM studio_metrics WHERE agent_id=? AND hour>=? ORDER BY hour", (agent_id, since or "")).fetchall()
            return [dict(hour=r["hour"], source=r["source"], **json.loads(r["data"])) for r in rows]
