"""Offers of the CarPot 1.0 release price base that the parser database does not have, as a separate Studio database.

    python release_supplement.py --studio local_aleto.sqlite3 --out release_supplement.sqlite3 prices-01.zip ...

The release CSVs repeat a card once per category page (126 407 rows, 50 992 offers). Every offer the Studio database
already has is skipped: it is read from there with its whole history. Only the missing source articles are written,
with their original date, category and page, in the Studio schema (jobs + parts), so the Price Engine reads them like
any other Studio database. The Studio database is opened read-only and never changed; the output is never overwritten.
"""
import argparse
import csv
import hashlib
import io
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

FIELDS = ("source_article", "oem", "part_name", "price_uah", "price_usd", "category", "subcategory", "condition", "source_url", "observed_at")


def release_rows(paths):
    for path in paths:
        with zipfile.ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            data = archive.read(manifest["file"])
            if hashlib.sha256(data).hexdigest() != manifest["sha256"]:
                raise SystemExit(f"{path}: checksum does not match its manifest")
            yield from csv.DictReader(io.StringIO(data.decode("utf-8-sig")))


def catalogue(directory, key):
    """Address of the source catalogue for (manufacturer, model, first year); a distinct one of its own when unknown."""
    maker, model, year = key
    found = directory.get((maker.upper(), model.upper(), str(year)))
    if found:
        return found
    name = "-".join(part for part in (maker, model, year) if part).lower().replace(" ", "-")
    return f"https://aleto.ua/car/release-{name}-/"


def build(studio, out, paths):
    if Path(out).exists():
        raise SystemExit(f"{out} exists: not overwritten")
    with sqlite3.connect(f"file:{studio}?mode=ro", uri=True) as db:
        known = {str(a) for (a,) in db.execute("SELECT article FROM parts UNION SELECT article FROM crawl_offers")}
        # The source catalogue of each model, so that release offers join it instead of forming a nameless one.
        directory = {(m.upper(), n.upper(), str(y)): url for m, n, y, url in db.execute("SELECT manufacturer, model, first_year, url FROM aleto_directory")}
    rows = [r for r in release_rows(paths) if r["source_article"] not in known]
    target = sqlite3.connect(str(out) + ".part")
    target.executescript("""
        CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, manufacturer TEXT NOT NULL, model TEXT NOT NULL, year INTEGER,
            generation TEXT NOT NULL, catalogue TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
        CREATE TABLE parts (job_id INTEGER NOT NULL REFERENCES jobs(id), page TEXT NOT NULL, article TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(job_id,page,article));
        CREATE TABLE provenance (key TEXT PRIMARY KEY, value TEXT NOT NULL);""")
    jobs = {}
    for r in rows:
        key = (r["manufacturer"], r["model"], r["year_from"])
        if key not in jobs:
            jobs[key] = target.execute("INSERT INTO jobs(manufacturer,model,year,generation,catalogue,status,created_at) VALUES (?,?,?,?,?,?,?)",
                                       (r["manufacturer"], r["model"], int(r["year_from"]) if r["year_from"] else None, "",
                                        catalogue(directory, key), "release", r["observed_at"])).lastrowid
        page = f"release-1.0:{r['category']}/{r['subcategory']}"
        target.execute("INSERT OR IGNORE INTO parts VALUES (?,?,?,?)",
                       (jobs[key], page, r["source_article"], json.dumps({k: r[k] for k in FIELDS} | {"source_page": page}, ensure_ascii=False)))
    report = dict(release_rows=sum(1 for _ in release_rows(paths)), skipped_known=None, written_offers=len({r["source_article"] for r in rows}),
                  written_rows=target.execute("SELECT count(*) FROM parts").fetchone()[0], jobs=len(jobs),
                  oem=len({r["oem"] for r in rows if r["oem"]}))
    report["skipped_known"] = report["release_rows"] - len(rows)
    target.execute("INSERT INTO provenance VALUES ('report',?)", (json.dumps(report),))
    target.commit()
    assert target.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    target.close()
    Path(str(out) + ".part").rename(out)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--studio", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("zips", nargs="+", type=Path)
    args = parser.parse_args(argv)
    print(json.dumps(build(args.studio, args.out, args.zips)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
