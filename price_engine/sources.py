"""Local data: accumulated Studio databases (read only) and the worker's own cache."""
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.services.canonical_rules import norm
from price_engine.matching import model_key
from price_engine.parser_adapter import catalogue_years, from_record, slug


def read_only(path):
    """mode=ro: SQLite itself refuses any write to the accumulated data."""
    db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master")}


def same_maker(a, b):
    a, b = norm(a), norm(b)
    return a == b or a.startswith(b + " ") or b.startswith(a + " ")


def covers(first, last, year):
    return not year or not first or first <= year <= (last or 9999)


class Offers:
    """Offers of one manufacturer. The newest observation of an article wins; every place it was seen is kept."""

    def __init__(self):
        self.by_article = {}
        self.paths, self.pages, self.catalogues = defaultdict(set), defaultdict(set), defaultdict(set)

    def add(self, offer, category, subcategory, page, catalogue):
        article = offer["article"]
        known = self.by_article.get(article)
        if known is None or offer["observed_at"] > known["observed_at"]:
            self.by_article[article] = offer
        self.paths[article].add((category or "", subcategory or ""))
        self.pages[article].add(page)
        self.catalogues[article].add(catalogue)

    def copy(self):
        other = Offers()
        other.by_article = dict(self.by_article)
        for name in ("paths", "pages", "catalogues"):
            getattr(other, name).update({k: set(v) for k, v in getattr(self, name).items()})
        return other


class StudioData:
    """Reads every known schema of the accumulated databases: Studio 1.x/2.x and the first parser."""

    def __init__(self, paths):
        self.paths = [Path(p) for p in paths]
        self._memory = {}

    def available(self):
        return [p for p in self.paths if p.is_file()]

    def offers(self, manufacturer):
        """Kept in memory until a database file changes. The caller gets its own copy."""
        key = (norm(manufacturer), tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in self.available()))
        if key not in self._memory:
            result = Offers()
            for path in self.available():
                with closing(read_only(path)) as db:
                    names = tables(db)
                    if "jobs" in names:
                        self._studio(db, names, manufacturer, result, path.parent.name)
                    elif "products" in names:
                        self._first_parser(db, manufacturer, result, path.parent.name)
            self._memory = {key: result}
        return self._memory[key].copy()

    @staticmethod
    def _studio(db, names, manufacturer, result, origin):
        table = "catalogue_records" if "catalogue_records" in names else "parts"
        crawl = {"crawl_offers", "crawl_observations"} <= names
        for job in db.execute("SELECT id,manufacturer,catalogue FROM jobs").fetchall():
            if same_maker(job["manufacturer"], manufacturer):
                for row in db.execute(f"SELECT page,payload FROM {table} WHERE job_id=?", (job["id"],)):
                    record = json.loads(row["payload"])
                    result.add(from_record(record, origin), record.get("category"), record.get("subcategory"), row["page"], slug(job["catalogue"]))
                if crawl:
                    # Studio 2.0 keeps one offer per content digest and every sighting of it (page, category, time).
                    # The offer is the source article: a RU and a UA page of one card are one offer.
                    for row in db.execute("""SELECT o.payload, b.page, b.category, b.subcategory, b.observed_at
                                             FROM crawl_offers o JOIN crawl_observations b ON b.job_id=o.job_id AND b.digest=o.digest
                                             WHERE o.job_id=?""", (job["id"],)):
                        record = dict(json.loads(row["payload"]), observed_at=row["observed_at"])
                        if record.get("source_article"):
                            result.add(from_record(record, origin), row["category"], row["subcategory"], row["page"], slug(job["catalogue"]))

    @staticmethod
    def _first_parser(db, manufacturer, result, origin):
        for row in db.execute("SELECT p.*,m.model,m.category,m.subcategory,m.source_page FROM products p JOIN product_models m USING(article)"):
            if norm(row["model"]).startswith(norm(manufacturer) + " "):
                record = dict(source_article=row["article"], part_name=row["title"], oem=row["oem"], condition=row["condition"], price_uah=row["price_uah"],
                              price_usd=row["price_usd"], source_url=row["url"], observed_at=row["checked_at"])
                result.add(from_record(record, origin), row["category"], row["subcategory"], row["source_page"], slug(row["source_page"]))

    def catalogues(self, manufacturer, model, year):
        """Catalogue slug -> root page for the requested model and generation, as the source itself divides them."""
        found = {}
        for path in self.available():
            with closing(read_only(path)) as db:
                names = tables(db)
                rows = []
                if "aleto_directory" in names:
                    rows += [(r["manufacturer"], r["model"], r["url"], r["first_year"], r["last_year"]) for r in db.execute("SELECT * FROM aleto_directory")]
                if "jobs" in names:
                    rows += [(r["manufacturer"], r["model"], r["catalogue"], *catalogue_years(slug(r["catalogue"]))) for r in db.execute("SELECT * FROM jobs")]
                for maker, name, url, first, last in rows:
                    if same_maker(maker, manufacturer) and model_key(name) == model_key(model) and covers(first, last, year):
                        found.setdefault(slug(url), url)
        return found


SCHEMA = """
CREATE TABLE IF NOT EXISTS results (fingerprint TEXT PRIMARY KEY, created_at TEXT NOT NULL, engine TEXT NOT NULL, request TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pages (url TEXT NOT NULL, requested_at TEXT NOT NULL, status TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS pages_url ON pages(url, requested_at);
CREATE TABLE IF NOT EXISTS live_offers (
    article TEXT NOT NULL, page TEXT NOT NULL, catalogue TEXT NOT NULL, category TEXT NOT NULL, subcategory TEXT NOT NULL,
    observed_at TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (article, page, category, subcategory, observed_at));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def stamp(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


class Store:
    """The worker's own database: answers, pages read and their offers with dates. Old observations are history."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def _run(self, sql, *args):
        with closing(self.connect()) as db, db:
            return db.execute(sql, args).fetchall()

    def result(self, fingerprint, engine, not_before):
        rows = self._run("SELECT result FROM results WHERE fingerprint=? AND engine=? AND created_at>=?", fingerprint, engine, stamp(not_before))
        return json.loads(rows[0]["result"]) if rows else None

    def save_result(self, fingerprint, engine, request, result, now):
        self._run("INSERT OR REPLACE INTO results VALUES (?,?,?,?,?)", fingerprint, stamp(now), engine, json.dumps(request, ensure_ascii=False),
                  json.dumps(result, ensure_ascii=False))

    def page_is_recent(self, url, not_before):
        return bool(self._run("SELECT 1 FROM pages WHERE url=? AND requested_at>=? AND status IN ('done','missing') LIMIT 1", url, stamp(not_before)))

    def pages_since(self, moment):
        return self._run("SELECT count(*) n FROM pages WHERE requested_at>=?", stamp(moment))[0]["n"]

    def save_page(self, url, now, status):
        self._run("INSERT INTO pages VALUES (?,?,?)", url, stamp(now), status)

    def blocked_until(self):
        rows = self._run("SELECT value FROM meta WHERE key='blocked_until'")
        return datetime.fromisoformat(rows[0]["value"]) if rows else datetime.min.replace(tzinfo=timezone.utc)

    def set_blocked(self, moment):
        self._run("INSERT OR REPLACE INTO meta VALUES ('blocked_until',?)", stamp(moment))

    def save_offers(self, page, catalogue, rows):
        with closing(self.connect()) as db, db:
            db.executemany("INSERT OR IGNORE INTO live_offers VALUES (?,?,?,?,?,?,?)", [
                (o["article"], page, catalogue, category, subcategory, o["observed_at"], json.dumps(o, ensure_ascii=False, default=str))
                for o, category, subcategory in rows])

    def add_offers(self, offers, not_before):
        """Merge the worker's own observations into the accumulated ones."""
        for row in self._run("SELECT * FROM live_offers WHERE observed_at>=?", stamp(not_before)):
            o = json.loads(row["payload"])
            record = dict(source_article=o["article"], part_name=o["title"], oem=o["oem"], condition=o["condition"], price_uah=o["uah"],
                          price_usd=o["usd"], source_url=o["url"], observed_at=o["observed_at"])
            offers.add(from_record(record, "live"), row["category"], row["subcategory"], row["page"], row["catalogue"])

    def prune(self, now, *, days=365):
        for table, column in (("results", "created_at"), ("pages", "requested_at"), ("live_offers", "observed_at")):
            self._run(f"DELETE FROM {table} WHERE {column}<?", stamp(now - timedelta(days=days)))
