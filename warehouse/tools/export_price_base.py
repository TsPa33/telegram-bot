"""Accumulated parser databases -> price packages for the Warehouse import ("Завантажити ціни").

    python warehouse/tools/export_price_base.py OUT_DIR local_aleto.sqlite3 [more.sqlite3 ...]

The databases are opened read only and nothing is requested from the network. Every listing is written once per model
catalogue and section, with its newest price. Catalogue years come from the catalogue address, as in Price Engine 1.0.
The packages hold market data: keep them private, do not commit them.
"""
import csv
import hashlib
import io
import json
import re
import sqlite3
import sys
import zipfile
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

ROWS = 30000  # one package; the import accepts up to 50000 rows and 16 MiB
FIELDS = ("schema_version", "source", "source_article", "manufacturer", "model", "year_from", "year_to", "category", "subcategory", "part_name", "oem",
          "condition", "price_uah", "price_usd", "source_url", "observed_at")
FULL_YEARS = re.compile(r"(?:^|-)((?:19|20)\d{2})(?:-((?:19|20)\d{2}))?(-?)$")
SHORT_YEARS = re.compile(r"(?:^|-)(\d{2})-(?:(\d{2}))?$")


def catalogue_years(url):
    pieces = [p for p in urlsplit(url).path.split("/") if p and p != "ua"]
    slug = pieces[1].lower() if len(pieces) > 1 and pieces[0] == "car" else ""
    if found := FULL_YEARS.search(slug):
        return found[1], found[2] or ("" if found[3] else found[1])
    if found := SHORT_YEARS.search(slug):
        return str(2000 + int(found[1])), str(2000 + int(found[2])) if found[2] else ""
    return "", ""


def model_name(maker, model, url):
    """The model of the catalogue address. A few Studio jobs kept a part of the maker or a section name as the model."""
    pieces = [p for p in urlsplit(url).path.split("/") if p and p != "ua"]
    slug = pieces[1].lower() if len(pieces) > 1 and pieces[0] == "car" else ""
    name = SHORT_YEARS.sub("", FULL_YEARS.sub("", slug))
    prefix = maker.lower().replace(" ", "-") + "-"
    key = lambda value: re.sub(r"[^a-z0-9]", "", value.lower())
    if not name.startswith(prefix) or key(name[len(prefix):]).startswith(key(model) or "?"):
        return model
    return name[len(prefix):].replace("-", " ").upper()


def records(db):
    """(record, manufacturer, model, catalogue address) of Catalogue Studio 1.x/2.x or of the first parser."""
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    if "jobs" in names:
        table = "catalogue_records" if "catalogue_records" in names else "parts"
        for id, *job in db.execute("SELECT id,manufacturer,model,catalogue FROM jobs").fetchall():
            for payload, in db.execute(f"SELECT payload FROM {table} WHERE job_id=?", (id,)):
                yield json.loads(payload), *job
    elif "products" in names:
        for article, title, oem, condition, url, uah, usd, seen, model, category, subcategory, page in db.execute(
                "SELECT p.article,p.title,p.oem,p.condition,p.url,p.price_uah,p.price_usd,p.checked_at,m.model,m.category,m.subcategory,m.source_page "
                "FROM products p JOIN product_models m USING(article)"):
            maker, _, name = model.partition(" ")
            yield (dict(source_article=article, part_name=title, oem=oem, condition=condition, source_url=url, price_uah=uah and str(uah),
                        price_usd=usd and str(usd), observed_at=seen, category=category, subcategory=subcategory), maker.upper(), name, page)


def read(paths):
    newest, places = {}, {}
    for path in paths:
        with closing(sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)) as db:
            for r, maker, model, url in records(db):
                article, model = r["source_article"], model_name(maker, model, url)
                if not (r.get("price_uah") or r.get("price_usd")) or not r["part_name"].strip():
                    continue
                if article not in newest or r["observed_at"] > newest[article]["observed_at"]:
                    newest[article] = r
                places.setdefault(article, set()).add((maker, model, *catalogue_years(url), r.get("category") or "Інше", r.get("subcategory") or "Інше"))
    for article in sorted(newest):
        r = newest[article]
        for maker, model, first, last, category, subcategory in sorted(places[article]):
            yield dict(schema_version="2", source="aleto", source_article=article, manufacturer=maker, model=model, year_from=first, year_to=last,
                       category=category[:200], subcategory=subcategory[:200], part_name=r["part_name"][:1000], oem=(r.get("oem") or "").strip(),
                       condition=r.get("condition") or "", price_uah=r.get("price_uah") or "", price_usd=r.get("price_usd") or "", source_url=r["source_url"],
                       observed_at=r["observed_at"])


def packages(rows):
    """All rows of one listing stay in one package."""
    batch = []
    for row in rows:
        if len(batch) >= ROWS and row["source_article"] != batch[-1]["source_article"]:
            yield batch
            batch = []
        batch.append(row)
    if batch:
        yield batch


def main(out, *paths):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    total = 0
    for number, batch in enumerate(packages(read(paths)), 1):
        text = io.StringIO(newline="")
        writer = csv.DictWriter(text, FIELDS, lineterminator="\r\n")
        writer.writeheader()
        writer.writerows(batch)
        raw, name = text.getvalue().encode(), f"prices-{number:02}.csv"
        with zipfile.ZipFile(out / f"prices-{number:02}.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(dict(schema_version=2, file=name, sha256=hashlib.sha256(raw).hexdigest())))
            archive.writestr(name, raw)
        total += len(batch)
        print(f"prices-{number:02}.zip: {len(batch)} rows, {batch[0]['observed_at'][:10]}")
    print("rows:", total)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
