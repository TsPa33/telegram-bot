"""Source adapters: each source only normalises its own shape into the engine's offer dict. No decisions here.

offer = dict(source, catalogue, article, manufacturer, model, year_from, year_to, title, oem, condition, price_uah,
             observed_at, paths=[[category, subcategory], ...])

  * market_evidence  — the Warehouse's shared table (staging holds 48 catalogues / 105 437 offers), read in key order
                       after a checkpoint, in pages, read-only;
  * aleto_sqlite     — a read-only copy of the Debian parser database (parts + crawl_offers/crawl_observations), the same
                       shape the Data Studio agent sends (data_studio/evidence.py). Never the live parser file;
  * gold             — the frozen CP-01 reference inputs.
Aleto is one adapter among others; the engine has no Aleto-specific branch.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

ARTICLE = re.compile(r"[A-Za-z0-9_.:-]{1,40}")


def _price(value):
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


# ------------------------------------------------------------------ Warehouse shared table
def market_evidence_page(db, *, after=None, limit=500, filters=None):
    """One page of market_evidence_offers in (catalogue, article) order after `after`=(catalogue, article)."""
    from sqlalchemy import and_, or_, select
    from app.models.market_evidence import MarketEvidenceBatch, MarketEvidenceOffer as O

    q = select(O, MarketEvidenceBatch.model, MarketEvidenceBatch.generation).join(
        MarketEvidenceBatch, MarketEvidenceBatch.id == O.batch, isouter=True)
    f = filters or {}
    if f.get("manufacturer"):
        q = q.where(O.manufacturer == str(f["manufacturer"]).upper())
    if f.get("model_key"):
        q = q.where(O.model_key == str(f["model_key"]))
    if f.get("catalogue"):
        q = q.where(O.catalogue == str(f["catalogue"]))
    if f.get("oem"):
        q = q.where(O.oem == str(f["oem"]))
    if f.get("article"):
        q = q.where(O.article == str(f["article"]))
    if f.get("observed_from"):
        q = q.where(O.observed_at >= str(f["observed_from"]))
    if f.get("year"):
        y = int(f["year"])
        q = q.where(or_(O.year_from.is_(None), O.year_from <= y)).where(or_(O.year_to.is_(None), O.year_to >= y))
    if after:
        q = q.where(or_(O.catalogue > after[0], and_(O.catalogue == after[0], O.article > after[1])))
    q = q.order_by(O.catalogue, O.article).limit(limit)
    out = []
    for o, model, generation in db.execute(q):
        out.append(dict(source=o.source, catalogue=o.catalogue, article=o.article, manufacturer=o.manufacturer,
                        model=model or o.model_key, generation=generation or "", year_from=o.year_from, year_to=o.year_to,
                        title=o.title, oem=o.oem or "", condition=o.condition or "", price_uah=float(o.price_uah) if o.price_uah is not None else None,
                        observed_at=o.observed_at or "", paths=o.paths or []))
    return out


def market_evidence_count(db, filters=None):
    from sqlalchemy import func, select
    from app.models.market_evidence import MarketEvidenceOffer as O

    q = select(func.count()).select_from(O)
    f = filters or {}
    for field in ("manufacturer", "model_key", "catalogue", "oem", "article"):
        if f.get(field):
            q = q.where(getattr(O, field) == (str(f[field]).upper() if field == "manufacturer" else str(f[field])))
    return db.execute(q).scalar_one()


# ------------------------------------------------------------------ Aleto parser copy (read-only)
def _ro(path):
    con = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def _catalogue_key(url):
    return urlsplit(url or "").path.removeprefix("/ua").strip("/").casefold().removeprefix("car/")


def aleto_sqlite_offers(path):
    """Every offer of every catalogue of a parser copy, one row per (catalogue, article), latest observation wins."""
    with closing(_ro(path)) as con:
        directory = {_catalogue_key(r["url"]): dict(r) for r in con.execute("SELECT * FROM aleto_directory")}
        jobs = {r["id"]: dict(r) for r in con.execute("SELECT id, manufacturer, model, year, generation, catalogue FROM jobs")}
        found = {}

        def take(job_id, payload, category, subcategory, observed):
            job = jobs.get(job_id)
            if not job:
                return
            p = json.loads(payload)
            article = str(p.get("source_article") or "")
            if not ARTICLE.fullmatch(article) or not p.get("part_name"):
                return
            key = _catalogue_key(job["catalogue"])
            meta = directory.get(key, {})
            k = (key, article)
            row = found.get(k)
            if row is None:
                row = found[k] = dict(source="aleto", catalogue=key, article=article, manufacturer=(meta.get("manufacturer") or job["manufacturer"] or "").upper(),
                                      model=meta.get("model") or job["model"], generation=meta.get("generation") or job["generation"] or "",
                                      year_from=meta.get("first_year") or job["year"], year_to=meta.get("last_year"),
                                      title=str(p["part_name"])[:400], oem=str(p.get("oem") or "")[:80], condition=str(p.get("condition") or "")[:60],
                                      price_uah=_price(p.get("price_uah")), observed_at=str(observed or p.get("observed_at") or "")[:40], paths=[])
            elif observed and str(observed) > row["observed_at"]:
                row.update(title=str(p["part_name"])[:400], oem=str(p.get("oem") or "")[:80], condition=str(p.get("condition") or "")[:60],
                           price_uah=_price(p.get("price_uah")), observed_at=str(observed)[:40])
            path = [category or "", subcategory or ""]
            if any(path) and path not in row["paths"] and len(row["paths"]) < 12:
                row["paths"].append(path)

        for r in con.execute("SELECT job_id, payload FROM parts"):
            p = json.loads(r["payload"])
            take(r["job_id"], r["payload"], p.get("category"), p.get("subcategory"), p.get("observed_at"))
        for r in con.execute("""SELECT o.job_id, o.payload, b.category, b.subcategory, b.observed_at FROM crawl_offers o
                                JOIN crawl_observations b ON b.job_id=o.job_id AND b.digest=o.digest"""):
            take(r["job_id"], r["payload"], r["category"], r["subcategory"], r["observed_at"])
    for row in found.values():
        row["paths"].sort()
    return [found[k] for k in sorted(found)]


def gold_offers():
    from app.recognition.benchmark import load_gold
    return load_gold()
