"""CRM agent of Data Studio on the Debian server (carpot.data-studio.v1).

    python agent.py --config /opt/carpot/etc/data-studio-agent.json [--once]

It connects out to the Data Studio hub over HTTPS: reports the state of the parser queue and of the server, sends
hourly counters for the charts and takes the commands an administrator gave in the CRM. Nothing connects to Debian.

Commands go through the parser's own mechanisms (Catalogue Studio ``batch_store``, ``aleto_worker``, ``point_search``).
Services are started and stopped only through ``sudo -n systemctl <start|stop> carpot-aleto-queue.service``, which
the owner allows in /etc/sudoers.d; without that rule the command is refused, not worked around.
Token: environment DATA_STUDIO_AGENT_TOKEN (EnvironmentFile of the unit). It is never logged.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import deque
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
log = logging.getLogger("data-studio-agent")
VERSION = "1.0.0"
CONTRACT = "carpot.data-studio.v1"
QUEUE_UNIT = "carpot-aleto-queue.service"
UNITS = (QUEUE_UNIT, "carpot-price-worker.service", "carpot-data-studio-agent.service", "carpot-aleto-backup.timer")
OEM = "json_extract(o.payload,'$.oem')"


def utcnow():
    return datetime.now(timezone.utc)


def hour_of(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00:00Z")


def read_only(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def writable(db):
    con = sqlite3.connect(db, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


# ---------------------------------------------------------------- measurements (read only)


def counters(db):
    """Totals of the parser database now. The same names as the hourly history."""
    with closing(read_only(db)) as con:
        one = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
        return dict(
            offers=one("SELECT count(*) FROM (SELECT article FROM crawl_offers UNION SELECT article FROM parts)"),
            oem=one(f"SELECT count(DISTINCT {OEM}) FROM crawl_offers o WHERE coalesce({OEM},'')<>''"),
            prices=one("SELECT count(DISTINCT article) FROM price_history"),
            price_history=one("SELECT count(*) FROM price_history"),
            pages=one("SELECT count(DISTINCT page) FROM crawl_observations"),
            catalogues_done=one("SELECT count(*) FROM batch_queue WHERE status IN ('completed','partial','limited')"),
        )


def history(db):
    """Hourly totals reconstructed from what the database itself dates. Only series it dates are given."""
    with closing(read_only(db)) as con:
        firsts = {
            "price_history": "SELECT substr(observed_at,1,13), count(*) FROM price_history GROUP BY 1",
            "prices": "SELECT substr(f,1,13), count(*) FROM (SELECT min(observed_at) f FROM price_history GROUP BY article) GROUP BY 1",
            "pages": "SELECT substr(f,1,13), count(*) FROM (SELECT min(observed_at) f FROM crawl_observations GROUP BY page) GROUP BY 1",
            "offers": """SELECT substr(f,1,13), count(*) FROM (SELECT min(b.observed_at) f FROM crawl_offers o
                         JOIN crawl_observations b ON b.job_id=o.job_id AND b.digest=o.digest GROUP BY o.article) GROUP BY 1""",
            "oem": f"""SELECT substr(f,1,13), count(*) FROM (SELECT min(b.observed_at) f FROM crawl_offers o
                       JOIN crawl_observations b ON b.job_id=o.job_id AND b.digest=o.digest WHERE coalesce({OEM},'')<>'' GROUP BY {OEM}) GROUP BY 1""",
            "catalogues_done": "SELECT substr(finished_at,1,13), count(*) FROM batch_queue WHERE status IN ('completed','partial','limited') AND finished_at IS NOT NULL GROUP BY 1",
        }
        added = {name: {h: n for h, n in con.execute(sql) if h} for name, sql in firsts.items()}
    hours = sorted({h for values in added.values() for h in values})
    out, total = [], {name: 0 for name in added}
    for h in hours:
        for name in added:
            total[name] += added[name].get(h, 0)
        out.append(dict(hour=h + ":00:00Z", **total))
    return out


def system(paths, backup_dir):
    load = os.getloadavg() if hasattr(os, "getloadavg") else (0, 0, 0)
    memory = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            memory[key] = int(value.split()[0]) * 1024
    except OSError:
        pass
    disks = {}
    for name, path in paths.items():
        try:
            usage = shutil.disk_usage(path)
            disks[name] = dict(path=str(path), total=usage.total, free=usage.free)
        except OSError:
            disks[name] = dict(path=str(path), error="unavailable")
    backups = sorted(Path(backup_dir).glob("local_aleto-*.sqlite3"), key=lambda p: p.stat().st_mtime) if backup_dir and Path(backup_dir).is_dir() else []
    last = None
    if backups:
        manifest = backups[-1].with_suffix(".json")
        last = dict(file=backups[-1].name, size=backups[-1].stat().st_size, at=datetime.fromtimestamp(backups[-1].stat().st_mtime, timezone.utc).isoformat(),
                    manifest=json.loads(manifest.read_text()) if manifest.is_file() else None)
    return dict(cpu_count=os.cpu_count(), load=list(load), memory_total=memory.get("MemTotal"), memory_available=memory.get("MemAvailable"),
                disks=disks, last_backup=last, backups=len(backups))


def units():
    out = {}
    for unit in UNITS:
        try:
            out[unit] = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=10).stdout.strip() or "unknown"
        except (OSError, subprocess.TimeoutExpired):
            out[unit] = "unknown"
    return out


# ---------------------------------------------------------------- the agent


class Agent:
    def __init__(self, config, token, transport=None, runner=subprocess.run):
        self.config, self.runner = config, runner
        self.db = Path(config["database"])
        self.http = httpx.Client(base_url=config["hub_url"].rstrip("/"), timeout=20, transport=transport, follow_redirects=False,
                                 headers={"Authorization": "Bearer " + token, "User-Agent": f"carpot-data-studio-agent/{VERSION}"})
        self.errors = deque(maxlen=50)
        self.last_hour, self.history_sent, self.measured, self.housekeeping = None, False, None, None
        self.evidence_report, self.demand_report = None, None

    def post(self, path, body):
        r = self.http.post(path, json=body)
        r.raise_for_status()
        return r.json() if r.content else None

    def state(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from aleto_worker import snapshot  # read-only

        try:
            queue = snapshot(self.db)
        except sqlite3.Error as error:
            queue = dict(error=str(error)[:200])
        worker_state = Path(self.config.get("queue_state", ""))
        runner = json.loads(worker_state.read_text(encoding="utf-8")) if worker_state.is_file() else None
        paths = {k: Path(v) for k, v in self.config.get("disks", {"data": str(self.db.parent)}).items()}
        return dict(contract=CONTRACT, version=VERSION, at=utcnow().isoformat(), queue=queue, runner=runner, units=units(),
                    system=system(paths, self.config.get("backup_dir")), database_bytes=self.db.stat().st_size if self.db.exists() else None,
                    counters=self.measured, maintenance=self.housekeeping, errors=list(self.errors),
                    evidence=self.evidence_report, demand=self.demand_report, limits=dict(pages_per_hour=1200, pause_seconds=3))

    def tick(self):
        now = utcnow()
        if not self.history_sent:
            hours = history(self.db)
            for start in range(0, len(hours), 2000):
                self.post("/v1/studio/agent/metrics", dict(agent_id=self.config["agent_id"], source="history", hours=hours[start:start + 2000]))
            self.history_sent = True
        if self.last_hour != hour_of(now):
            self.measured = dict(counters(self.db), errors=len(self.errors))
            self.post("/v1/studio/agent/metrics", dict(agent_id=self.config["agent_id"], source="measured", hours=[dict(hour=hour_of(now), **self.measured)]))
            self.last_hour = hour_of(now)
            self.maintain()
            self.market_evidence()
        commands = self.post("/v1/studio/agent/heartbeat", dict(agent_id=self.config["agent_id"], state=self.state()))["commands"]
        for command in commands:
            self.execute(command)
        return len(commands)

    def market_evidence(self):
        """After every hourly measurement: order the queue by the vehicles workspaces dismantle (P1-P4) and send the
        evidence of catalogues whose offers changed, those vehicles first. New parsing results are processed this way."""
        import evidence

        state_path = self.config.get("state_db") or str(self.db.parent / "data_studio_agent.sqlite3")
        try:
            r = self.http.get("/v1/studio/agent/demand")
            r.raise_for_status()
            self.demand_report = dict(evidence.apply_demand(self.db, r.json()["vehicles"], self.config.get("studio_dir"), state_path), at=utcnow().isoformat())
        except (httpx.HTTPError, OSError, sqlite3.Error, KeyError, ImportError) as error:
            self.errors.append(dict(at=utcnow().isoformat(), command="demand", error=type(error).__name__ + ": " + str(error)[:150]))
        try:
            first = (self.demand_report or {}).get("first", [])
            supplement = self.config.get("supplement") or next(iter(self.config.get("extra_databases") or []), None)
            report = evidence.send(self.post, self.config["agent_id"], self.db, supplement, state_path, first=first)
            self.evidence_report = dict(report, sent=report["sent"][-20:], sent_count=len(report["sent"]), at=utcnow().isoformat())
        except (httpx.HTTPError, OSError, sqlite3.Error) as error:
            self.errors.append(dict(at=utcnow().isoformat(), command="evidence", error=type(error).__name__ + ": " + str(error)[:150]))
        return self.evidence_report

    def do_evidence_send(self, args):
        return self.market_evidence() or {}

    def maintain(self):
        """Retention and the disk guard once an hour. A running queue is stopped when a watched disk is low."""
        import maintenance

        try:
            self.housekeeping = maintenance.run(self.config)
        except (OSError, sqlite3.Error) as error:
            self.errors.append(dict(at=utcnow().isoformat(), command="maintenance", error=str(error)[:200]))
            return
        if any(d["low"] for d in self.housekeeping["disks"]) and units().get(QUEUE_UNIT) == "active":
            try:
                self.systemctl("stop")
                self.housekeeping["queue_stopped"] = "low_disk"
            except PermissionError as error:
                self.errors.append(dict(at=utcnow().isoformat(), command="maintenance", error=str(error)[:200]))

    def execute(self, command):
        kind, args = command["type"], command.get("args") or {}
        handler = getattr(self, "do_" + kind.replace(".", "_"), None)
        try:
            if not handler:
                state, result, error = "rejected", {}, "unknown_command"
            else:
                state, result, error = "done", handler(args), ""
        except PermissionError as exc:
            state, result, error = "rejected", {}, str(exc)
        except Exception as exc:  # noqa: BLE001 - every failure is reported to the CRM, the agent keeps running
            log.exception("command %s failed", kind)
            self.errors.append(dict(at=utcnow().isoformat(), command=kind, error=str(exc)[:200]))
            state, result, error = "failed", {}, str(exc)[:300]
        self.post(f"/v1/studio/agent/commands/{command['id']}/result", dict(agent_id=self.config["agent_id"], state=state, result=result, error=error))

    # ---- services

    def systemctl(self, action):
        done = self.runner(["sudo", "-n", "/usr/bin/systemctl", action, QUEUE_UNIT], capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            raise PermissionError("systemctl_not_allowed: " + (done.stderr or "").strip()[:150])
        return dict(unit=QUEUE_UNIT, action=action)

    def do_queue_start(self, args):
        return self.systemctl("start")

    def do_queue_pause(self, args):
        return self.systemctl("stop")  # SIGTERM: the runner pauses after the current request

    def do_queue_resume(self, args):
        """What ``aleto_worker run --resume`` does before it runs: paused back to queued, the source block lifted."""
        if units().get(QUEUE_UNIT) == "active":
            raise PermissionError("queue_running")
        with closing(writable(self.db)) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("INSERT OR REPLACE INTO batch_preferences VALUES ('blocked','')")
            changed = con.execute("UPDATE batch_queue SET status='queued' WHERE status='paused'").rowcount
            con.execute("COMMIT")
        return dict(requeued=changed, started=self.systemctl("start"))

    # ---- queue rows

    def do_queue_retry(self, args):
        ids = [int(i) for i in args.get("ids", [])][:500]
        with closing(writable(self.db)) as con:
            con.execute("BEGIN IMMEDIATE")
            sql = "UPDATE batch_queue SET status='queued',error='' WHERE status='failed'" + (f" AND id IN ({','.join('?' * len(ids))})" if ids else "")
            changed = con.execute(sql, ids).rowcount
            con.execute("COMMIT")
        return dict(requeued=changed)

    def do_queue_priority(self, args):
        with closing(writable(self.db)) as con:
            changed = con.execute("UPDATE batch_queue SET priority=? WHERE id=?", (max(-100, min(100, int(args["priority"]))), int(args["id"]))).rowcount
        return dict(changed=changed)

    def do_queue_order(self, args):
        order = args.get("order")
        if order not in ("alphabet", "selected", "priority", "new", "stale"):
            raise ValueError("unknown order")
        with closing(writable(self.db)) as con:
            con.execute("INSERT OR REPLACE INTO batch_preferences VALUES ('sort',?)", (order,))
        return dict(order=order)

    def do_queue_enqueue(self, args):
        sys.path.insert(0, str(Path(self.config["studio_dir"])))
        import batch_store  # unchanged Catalogue Studio module

        urls = [str(u) for u in args.get("urls", [])][:200]
        with closing(writable(self.db)) as con:
            con.isolation_level = ""
            rows = [dict(url=r["url"], manufacturer=r["manufacturer"], model=r["model"], generation=r["generation"], year=r["first_year"])
                    for r in con.execute(f"SELECT * FROM aleto_directory WHERE url IN ({','.join('?' * len(urls))})", urls)] if urls else []
            added = batch_store.enqueue(con, rows, refresh=bool(args.get("refresh")))
        return dict(requested=len(urls), known=len(rows), added=added)

    def do_queue_list(self, args):
        """Queue rows in the runner order with their P-tier and reason; filter by manufacturer/model text and status. Read only."""
        import evidence

        text, status = str(args.get("q", "")).strip()[:40].casefold(), str(args.get("status", ""))[:20]
        limit = max(1, min(int(args.get("limit", 200)), 600))
        tiers = {}
        state_path = self.config.get("state_db") or str(self.db.parent / "data_studio_agent.sqlite3")
        if Path(state_path).is_file():
            with closing(read_only(state_path)) as st:
                try:
                    tiers = {r["catalogue"]: (r["tier"], r["vehicles"]) for r in st.execute("SELECT * FROM demand_applied")}
                except sqlite3.Error:
                    tiers = {}
        reasons = {"P1": "авто клієнтів: дані вже зібрано, обробка результатів", "P2": "авто клієнтів: каталог не зібрано або зібрано не повністю",
                   "P3": "авто клієнтів: каталог застарів, оновлення"}
        with closing(read_only(self.db)) as con:
            order = (con.execute("SELECT value FROM batch_preferences WHERE key='sort'").fetchone() or ["alphabet"])[0]
            sql = {"priority": "priority DESC,id", "alphabet": "lower(manufacturer),lower(model),lower(generation),id"}.get(order, "id")
            rows = []
            for r in con.execute(f"SELECT * FROM batch_queue ORDER BY {sql}"):
                if text and text not in f"{r['manufacturer']} {r['model']}".casefold() or status and r["status"] != status:
                    continue
                key = evidence.catalogue_key(r["url"])
                tier, vehicles = tiers.get(key, ("P4", 0))
                rows.append(dict(id=r["id"], manufacturer=r["manufacturer"], model=r["model"], generation=r["generation"], catalogue=key,
                                 status=r["status"], priority=r["priority"], tier=tier, vehicles=vehicles,
                                 reason=reasons.get(tier, "загальна черга за абеткою"), collected_at=r["collected_at"],
                                 pages=r["pages"], offers=r["offers"], oem=r["oem"], prices=r["prices"], error=(r["error"] or "")[:120]))
                if len(rows) >= limit:
                    break
        return dict(order=order, rows=rows)

    def do_errors_clear(self, args):
        cleared = len(self.errors)
        self.errors.clear()
        return dict(cleared=cleared)

    # ---- reading

    def do_base_search(self, args):
        """The information base: offers by OEM, title or source article, with their price history. Read only."""
        text = str(args.get("q", "")).strip()[:80]
        if len(text) < 3:
            raise ValueError("query_too_short")
        code = re.sub(r"[^0-9A-Za-z]", "", text).upper()
        where, params = ["(upper(replace(replace(coalesce(" + OEM + ",''),' ',''),'-',''))=? OR o.article=? OR json_extract(o.payload,'$.part_name') LIKE ?)"], [code, text, f"%{text}%"]
        for key, column in (("manufacturer", "j.manufacturer"), ("model", "j.model")):
            if args.get(key):
                where.append(f"{column} LIKE ?")
                params.append(f"%{str(args[key])[:40]}%")
        if args.get("condition"):
            where.append("json_extract(o.payload,'$.condition') LIKE ?")
            params.append(f"%{str(args['condition'])[:30]}%")
        with closing(read_only(self.db)) as con:
            rows = con.execute(f"""SELECT o.article, o.payload, j.manufacturer, j.model, max(b.observed_at) seen, min(b.category) category
                                   FROM crawl_offers o JOIN jobs j ON j.id=o.job_id JOIN crawl_observations b ON b.job_id=o.job_id AND b.digest=o.digest
                                   WHERE {' AND '.join(where)} GROUP BY o.article ORDER BY seen DESC LIMIT 100""", params).fetchall()
            found = []
            for r in rows:
                p = json.loads(r["payload"])
                prices = con.execute("SELECT observed_at,currency,price FROM price_history WHERE article=? ORDER BY observed_at DESC LIMIT 20", (r["article"],)).fetchall()
                found.append(dict(article=r["article"], name=p.get("part_name"), oem=p.get("oem"), condition=p.get("condition"), manufacturer=r["manufacturer"],
                                  model=r["model"], category=r["category"], price_uah=p.get("price_uah"), price_usd=p.get("price_usd"), url=p.get("source_url"),
                                  observed_at=r["seen"], history=[dict(r2) for r2 in prices]))
        return dict(q=text, rows=found, truncated=len(found) == 100)

    def do_point_search(self, args):
        oem = [str(o) for o in args.get("oem", [])][:3]
        name = str(args.get("name", "деталь"))[:120]
        if not oem:
            raise ValueError("oem_required")
        cmd = [sys.executable, str(Path(__file__).resolve().parent / "point_search.py"), "--database", str(self.db),
               "--data-dir", self.config["point_search_dir"]] + (["--external"] if args.get("external") else [])
        for extra in self.config.get("extra_databases", []):
            cmd += ["--database", str(extra)]
        for key in ("manufacturer", "model", "generation", "modification", "engine"):
            if args.get(key):
                cmd += [f"--{key}", str(args[key])[:60]]
        if args.get("year"):
            cmd += ["--year", str(int(args["year"]))]
        cmd += [f"{o}:{name}" for o in oem]
        env = dict(os.environ, PYTHONPATH=self.config["engine_path"], PYTHONUTF8="1")
        env.pop("DATA_STUDIO_AGENT_TOKEN", None)
        done = self.runner(cmd, capture_output=True, text=True, timeout=600, env=env)
        if done.returncode != 0:
            raise RuntimeError((done.stderr or "point search failed").strip().splitlines()[-1][:200])
        return dict(rows=[json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    config = json.loads(args.config.read_text(encoding="utf-8"))
    token = os.environ.get("DATA_STUDIO_AGENT_TOKEN", "")
    if len(token) < 32 or not config["hub_url"].startswith("https://"):
        parser.error("DATA_STUDIO_AGENT_TOKEN (32+ characters) and an https hub_url are required")
    agent, pause = Agent(config, token), float(config.get("poll_seconds", 10))
    stop = []
    import signal
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    failures = 0
    while not stop:
        try:
            agent.tick()
            failures = 0
        except (httpx.HTTPError, OSError, sqlite3.Error) as error:
            failures += 1
            agent.errors.append(dict(at=utcnow().isoformat(), error=type(error).__name__ + ": " + str(error)[:150]))
            log.warning("hub not reached (%s), retry", type(error).__name__)
        if args.once:
            break
        time.sleep(min(pause * 2 ** min(failures, 3), 120))
    return 0


if __name__ == "__main__":
    sys.exit(main())
