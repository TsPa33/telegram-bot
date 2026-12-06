"""Market evidence of the parser database for the Data Studio hub (carpot.market-evidence.v1).

The agent runs it after every hourly measurement. Per source catalogue (an Aleto model/generation page) it reads every
offer the parser and the release supplement hold, normalises the shape only (article, title, OEM as written, condition,
price, observation time, listing sections) and sends one batch in parts. A catalogue whose content did not change is not
sent again; a catalogue that is being parsed right now waits for the end of its run. Types, places and OEM confirmation
are decided by the Data Engine in the Warehouse, never here.

Queue order (priority column of ``batch_queue``, the runner order ``priority``):
  P0  point price requests: the Price Worker, outside this queue, always first;
  P1  catalogues of vehicles workspaces dismantle that are already collected: their evidence is sent first;
  P2  catalogues of those vehicles never collected or collected incompletely (priority 40);
  P3  catalogues of those vehicles whose collection is older than STALE_DAYS (priority 20, a refresh);
  P4  every other catalogue (priority 0), in the alphabetical order of the directory.
One catalogue is one queue row, however many vehicles share it. Nothing here starts the queue.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

CONTRACT = "carpot.market-evidence.v1"
PART_OFFERS = 800
PART_BYTES = 400_000
P2, P3, P4 = 40, 20, 0
STALE_DAYS = 30
ARTICLE = re.compile(r"[A-Za-z0-9_.:-]{1,40}")
STATE = """CREATE TABLE IF NOT EXISTS evidence_sent (catalogue TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, batch TEXT NOT NULL,
    offers INTEGER NOT NULL, sent_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS demand_applied (catalogue TEXT PRIMARY KEY, tier TEXT NOT NULL, vehicles INTEGER NOT NULL, applied_at TEXT NOT NULL);"""


def catalogue_key(url):
    """The same key Catalogue Studio uses: path of the catalogue page without the language prefix."""
    return urlsplit(url or "").path.removeprefix("/ua").strip("/").casefold().removeprefix("car/")


def model_key(model):
    """'XC60 II (246)' and 'xc60' are one model line; the generation is told apart by years."""
    text = re.sub(r"\([^)]*\)", " ", (model or "").casefold())
    text = re.sub(r"\s+(?:i{1,3}|iv|v|vi{0,3})\s*$", "", text.strip())
    return re.sub(r"[^0-9a-zа-яіїєґ]+", "", text)


def read_only(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def directory(con):
    return {catalogue_key(r["url"]): dict(url=r["url"], manufacturer=r["manufacturer"], model=r["model"], generation=r["generation"],
                                          year_from=r["first_year"], year_to=r["last_year"]) for r in con.execute("SELECT * FROM aleto_directory")}


def queue_rows(con):
    return {catalogue_key(r["url"]): dict(r) for r in con.execute("SELECT * FROM batch_queue")}


def catalogues(database, supplement=None):
    """catalogue -> (meta, fingerprint, sources). Cheap: counts and latest times per job, no offer is read."""
    out = {}
    with closing(read_only(database)) as con:
        known, queue = directory(con), queue_rows(con)
        jobs = {r["id"]: r for r in con.execute("SELECT id, manufacturer, model, year, generation, catalogue, status FROM jobs")}
        sizes = {}
        for sql in ("SELECT job_id, count(*) n, '' t FROM parts GROUP BY job_id",
                    "SELECT o.job_id, count(*) n, max(b.observed_at) t FROM crawl_offers o JOIN crawl_observations b ON b.job_id=o.job_id AND b.digest=o.digest GROUP BY o.job_id"):
            for r in con.execute(sql):
                sizes.setdefault(r["job_id"], []).append(f"{r['n']}:{r['t']}")
        for job_id, job in jobs.items():
            if job_id in sizes:
                add(out, catalogue_key(job["catalogue"]), job, known, queue, ("parser", job_id, "|".join(sizes[job_id])))
    if supplement and Path(supplement).is_file():
        with closing(read_only(supplement)) as con:
            for job in con.execute("SELECT j.*, (SELECT count(*) FROM parts p WHERE p.job_id=j.id) n FROM jobs j"):
                add(out, catalogue_key(job["catalogue"]), job, known, queue, ("supplement", job["id"], str(job["n"])))
    for key, item in out.items():
        item["fingerprint"] = hashlib.sha256(json.dumps(sorted(item["sources"])).encode()).hexdigest()
    return out


def add(out, key, job, known, queue, source):
    entry = known.get(key, {})
    item = out.setdefault(key, dict(meta=dict(
        catalogue=re.sub(r"[^a-z0-9-]+", "-", key)[:120].strip("-"), source="aleto", manufacturer=entry.get("manufacturer") or job["manufacturer"],
        model=entry.get("model") or job["model"], generation=entry.get("generation") or job["generation"] or "",
        year_from=entry.get("year_from") or job["year"], year_to=entry.get("year_to"),
        status=(queue.get(key) or {}).get("status") or job["status"]), sources=[]))
    item["sources"].append(source)


def offers(database, supplement, sources):
    """Every offer of one catalogue, one row per source article, with all listing sections it was seen in."""
    found = {}

    def take(payload, category, subcategory, observed):
        p = json.loads(payload)
        article = str(p.get("source_article") or "")
        if not ARTICLE.fullmatch(article) or not p.get("part_name"):
            return
        row = found.setdefault(article, dict(article=article, title=str(p["part_name"])[:400], oem=str(p.get("oem") or "")[:80],
                                             condition=str(p.get("condition") or "")[:60], price_uah=price(p.get("price_uah")),
                                             observed_at=str(observed or p.get("observed_at") or "")[:40], paths=[]))
        if observed and observed > row["observed_at"]:  # the latest observation gives the current state of the offer
            row.update(title=str(p["part_name"])[:400], oem=str(p.get("oem") or "")[:80], condition=str(p.get("condition") or "")[:60],
                       price_uah=price(p.get("price_uah")), observed_at=str(observed)[:40])
        path = [category or "", subcategory or ""]
        if any(path) and path not in row["paths"] and len(row["paths"]) < 12:
            row["paths"].append(path)

    parser = [job for kind, job, _ in sources if kind == "parser"]
    extra = [job for kind, job, _ in sources if kind == "supplement"]
    if parser:
        marks = ",".join("?" * len(parser))
        with closing(read_only(database)) as con:
            for r in con.execute(f"SELECT payload FROM parts WHERE job_id IN ({marks})", parser):
                p = json.loads(r["payload"])
                take(r["payload"], p.get("category"), p.get("subcategory"), p.get("observed_at"))
            for r in con.execute(f"""SELECT o.payload, b.category, b.subcategory, b.observed_at FROM crawl_offers o
                                     JOIN crawl_observations b ON b.job_id=o.job_id AND b.digest=o.digest WHERE o.job_id IN ({marks})""", parser):
                take(r["payload"], r["category"], r["subcategory"], r["observed_at"])
    if extra and supplement:
        with closing(read_only(supplement)) as con:
            for r in con.execute(f"SELECT payload FROM parts WHERE job_id IN ({','.join('?' * len(extra))})", extra):
                p = json.loads(r["payload"])
                take(r["payload"], p.get("category"), p.get("subcategory"), p.get("observed_at"))
    for row in found.values():
        row["paths"].sort()
    return [found[a] for a in sorted(found)]


def price(value):
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def parts_of(rows):
    """Split into parts below the hub body limit."""
    out, current, size = [], [], 0
    for row in rows:
        length = len(json.dumps(row, ensure_ascii=False).encode())
        if current and (len(current) >= PART_OFFERS or size + length > PART_BYTES):
            out.append(current)
            current, size = [], 0
        current.append(row)
        size += length
    return out + [current] if current or not out else out


def state(path):
    con = sqlite3.connect(path, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.executescript(STATE)
    return con


def send(post, agent_id, database, supplement, state_path, first=(), limit=None):
    """Send changed catalogues, demanded ones first. Returns a report for the CRM."""
    found = catalogues(database, supplement)
    report = dict(catalogues=len(found), sent=[], unchanged=0, waiting=0)
    with closing(state(state_path)) as st:
        sent = {r["catalogue"]: dict(r) for r in st.execute("SELECT * FROM evidence_sent")}
        order = sorted(found, key=lambda k: (k not in set(first), k))
        for key in order:
            item = found[key]
            if item["meta"]["status"] == "running":
                report["waiting"] += 1
                continue
            if sent.get(key, {}).get("fingerprint") == item["fingerprint"]:
                report["unchanged"] += 1
                continue
            rows = offers(database, supplement, item["sources"])
            batch = hashlib.sha256(json.dumps([item["meta"], rows], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            if sent.get(key, {}).get("batch") != batch and rows:
                pieces = parts_of(rows)
                meta = dict(item["meta"], offers_total=len(rows))
                for number, piece in enumerate(pieces, 1):
                    post("/v1/studio/agent/evidence", dict(agent_id=agent_id, batch=batch, part=number, parts=len(pieces), meta=meta, offers=piece))
                report["sent"].append(dict(catalogue=key, offers=len(rows), parts=len(pieces)))
            st.execute("INSERT OR REPLACE INTO evidence_sent VALUES (?,?,?,?,?)", (key, item["fingerprint"], batch, len(rows), now()))
            if limit and len(report["sent"]) >= limit:
                break
    return report


# ---------------------------------------------------------------- demand -> queue order


def matching(directory_rows, vehicle):
    """Catalogues of one demanded vehicle: same maker, same model line, the year inside the catalogue years.
    Without a year every generation of the model is demanded."""
    maker, model, year = vehicle["manufacturer"].casefold(), model_key(vehicle["model"]), vehicle.get("year")
    return [key for key, d in directory_rows.items() if d["manufacturer"].casefold() == maker and model_key(d["model"]) == model
            and (not year or ((d["year_from"] or 0) <= year <= (d["year_to"] or 9999)))]


def tier(row, stale_before):
    """P1 collected and fresh, P2 never or incompletely collected, P3 collected long ago."""
    if not row or row["status"] in ("queued", "failed", "partial", "limited", "paused", "cancelled") or not row.get("collected_at"):
        return "P2"
    return "P3" if row["collected_at"] < stale_before else "P1"


def apply_demand(database, demand, studio_dir=None, state_path=None, clock=None):
    """Order the catalogue queue by the vehicles workspaces dismantle. Idempotent; never starts the queue."""
    import sys

    if studio_dir:
        sys.path.insert(0, str(studio_dir))
    import batch_store  # unchanged Catalogue Studio module

    moment = clock or datetime.now(timezone.utc)
    stale_before = (moment - timedelta(days=STALE_DAYS)).isoformat()
    con = sqlite3.connect(database, timeout=30)
    con.row_factory = sqlite3.Row
    with closing(con):
        known, wanted = directory(con), {}
        for vehicle in demand:
            for key in matching(known, vehicle):
                wanted[key] = wanted.get(key, 0) + int(vehicle.get("vehicles") or 1)
        queue = queue_rows(con)
        tiers = {key: tier(queue.get(key), stale_before) for key in wanted}
        for name, refresh in (("P2", False), ("P3", True)):
            rows = [dict(url=known[k]["url"], manufacturer=known[k]["manufacturer"], model=known[k]["model"], generation=known[k]["generation"],
                         year=known[k]["year_from"]) for k, t in tiers.items() if t == name]
            if rows:
                batch_store.enqueue(con, rows, refresh=refresh)
        level = {"P2": P2, "P3": P3, "P1": P4}
        with con:
            con.execute("BEGIN IMMEDIATE")
            for key, row in queue_rows(con).items():
                target = level[tiers[key]] if key in tiers else P4
                if row["priority"] != target and row["status"] != "running":
                    con.execute("UPDATE batch_queue SET priority=? WHERE id=?", (target, row["id"]))
            con.execute("INSERT OR REPLACE INTO batch_preferences VALUES ('sort','priority')")
    if state_path:
        with closing(state(state_path)) as st:
            st.execute("DELETE FROM demand_applied")
            for key, count in wanted.items():
                st.execute("INSERT INTO demand_applied VALUES (?,?,?,?)", (key, tiers[key], count, now()))
    counts = {t: sum(1 for v in tiers.values() if v == t) for t in ("P1", "P2", "P3")}
    return dict(vehicles=len(demand), catalogues=len(wanted), **counts, first=[k for k, t in tiers.items() if t == "P1"] + [k for k, t in tiers.items() if t != "P1"])
