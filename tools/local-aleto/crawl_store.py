"""Additive SQLite storage for catalogue offers, page provenance and crawl metrics."""
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit


def page_key(url):
    """Normalize transport-equivalent forms and Aleto's known first-page alias.

    Input has already passed the public source URL checks. Keep locale, host,
    category, request parameters (including their order), and all other page
    numbers. In particular an SEO canonical URL cannot establish equivalence.
    """
    parsed = urlsplit(url)
    path = parsed.path
    _, separator, query = url.partition('?')
    alias = re.fullmatch(r'(/(?:ua/)?car/[a-z0-9-]+/(?:[a-z0-9-]+/)*)page-1/', path)
    if not separator and alias and not re.search(r'/page-[0-9]+/', alias[1]):
        path = alias[1]
    return 'https://' + parsed.hostname + path + (separator + query if separator else '')


def prepare(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS crawl_offers (
            job_id INTEGER NOT NULL REFERENCES jobs(id),
            digest TEXT NOT NULL, article TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(job_id,digest)
        );
        CREATE TABLE IF NOT EXISTS crawl_observations (
            job_id INTEGER NOT NULL, page TEXT NOT NULL, digest TEXT NOT NULL,
            category TEXT NOT NULL, subcategory TEXT NOT NULL, observed_at TEXT NOT NULL,
            FOREIGN KEY(job_id,digest) REFERENCES crawl_offers(job_id,digest),
            PRIMARY KEY(job_id,page,digest,category,subcategory)
        );
        CREATE INDEX IF NOT EXISTS crawl_offers_article ON crawl_offers(job_id,article);
        CREATE INDEX IF NOT EXISTS crawl_observations_offer ON crawl_observations(job_id,digest);
        CREATE TABLE IF NOT EXISTS crawl_fingerprints (
            job_id INTEGER NOT NULL REFERENCES jobs(id), page TEXT NOT NULL, digest TEXT NOT NULL,
            PRIMARY KEY(job_id,page)
        );
        CREATE INDEX IF NOT EXISTS crawl_fingerprints_digest ON crawl_fingerprints(job_id,digest);
        CREATE TABLE IF NOT EXISTS crawl_efficiency (
            run_id INTEGER PRIMARY KEY REFERENCES collection_runs(id),
            requests INTEGER NOT NULL DEFAULT 0, aliases INTEGER NOT NULL DEFAULT 0,
            repeated INTEGER NOT NULL DEFAULT 0, no_new_articles INTEGER NOT NULL DEFAULT 0,
            encoding_warnings INTEGER NOT NULL DEFAULT 0
        );
        CREATE VIEW IF NOT EXISTS catalogue_records AS
            SELECT p.rowid,p.job_id,p.page,p.article,p.payload
            FROM parts p
            WHERE NOT EXISTS (
                SELECT 1 FROM crawl_observations l JOIN crawl_offers o USING(job_id,digest)
                WHERE l.job_id=p.job_id AND l.page=p.page AND o.article=p.article
            )
            UNION ALL
            SELECT l.rowid,l.job_id,l.page,o.article,
                   json_set(o.payload,'$.category',l.category,'$.subcategory',l.subcategory,
                            '$.source_page',l.page,'$.observed_at',l.observed_at)
            FROM crawl_observations l JOIN crawl_offers o USING(job_id,digest);
        CREATE VIEW IF NOT EXISTS catalogue_category_links AS
            SELECT DISTINCT job_id,article,
                   coalesce(json_extract(payload,'$.category'),'') AS category,
                   coalesce(json_extract(payload,'$.subcategory'),'') AS subcategory
            FROM catalogue_records WHERE json_valid(payload)
            AND (category<>'' OR subcategory<>'');
    """)


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def signature(payload):
    return sha256(payload.encode('utf-8')).hexdigest()


def offer_payload(record):
    return json_text({key: value for key, value in record.items()
                      if key not in ('category', 'subcategory', 'observed_at', 'source_page')})


def save_records(db, job_id, page, rows):
    """Keep each distinct offer and category occurrence, even within one page."""
    if not rows:
        return set()
    # Replace this page's observations for articles actually seen. Keeping
    # missing articles preserves the existing conservative refresh behavior.
    articles = json_text(sorted({row['source_article'] for row in rows}))
    db.execute("""DELETE FROM crawl_observations WHERE job_id=? AND page=? AND digest IN
                  (SELECT digest FROM crawl_offers WHERE job_id=? AND article IN
                   (SELECT value FROM json_each(?)))""", (job_id,page,job_id,articles))
    offers = {}
    entries = {}
    for row in rows:
        payload = offer_payload(row)
        digest = signature(payload)
        offers[digest] = (job_id,digest,row['source_article'],payload)
        entries[(job_id,page,digest,row['category'],row['subcategory'],row['observed_at'])] = None
    db.executemany('INSERT OR IGNORE INTO crawl_offers VALUES (?,?,?,?)', offers.values())
    db.executemany("""INSERT INTO crawl_observations VALUES (?,?,?,?,?,?)
                      ON CONFLICT(job_id,page,digest,category,subcategory) DO UPDATE SET observed_at=MAX(observed_at,excluded.observed_at)""", entries)
    return offers.keys()


def fingerprint(db, job_id, page, offers):
    """Recognize equal offer sets, independent of ordering and categories.

    A match is telemetry only. The caller must process links and provenance
    even when the offers match, including on other branches of the catalogue.
    """
    if not offers:
        return False
    digest = signature(json_text(sorted(offers)))
    repeated = db.execute("""SELECT 1 FROM crawl_fingerprints WHERE job_id=? AND digest=? AND page<>?
                             LIMIT 1""", (job_id,digest,page)).fetchone() is not None
    db.execute("""INSERT INTO crawl_fingerprints VALUES (?,?,?)
                  ON CONFLICT(job_id,page) DO UPDATE SET digest=excluded.digest""", (job_id,page,digest))
    return repeated


def finish(db, job_id):
    db.execute("""DELETE FROM crawl_offers WHERE job_id=? AND NOT EXISTS
                  (SELECT 1 FROM crawl_observations l WHERE l.job_id=crawl_offers.job_id
                   AND l.digest=crawl_offers.digest)""", (job_id,))
