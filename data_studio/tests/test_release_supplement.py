"""Release offers the parser lacks join the source catalogue of their model; known offers are skipped."""
import csv
import hashlib
import io
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import release_supplement  # noqa: E402
from price_engine.parser_adapter import slug  # noqa: E402

HEAD = ["schema_version", "source", "source_article", "manufacturer", "model", "year_from", "year_to", "category", "subcategory", "part_name",
        "oem", "condition", "price_uah", "price_usd", "source_url", "observed_at"]


def archive(path, rows):
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(HEAD)
    writer.writerows(rows)
    data = text.getvalue().encode()
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("prices-01.csv", data)
        z.writestr("manifest.json", json.dumps({"file": "prices-01.csv", "sha256": hashlib.sha256(data).hexdigest()}))


def test_missing_offers_join_their_model_catalogue(tmp_path):
    studio = tmp_path / "studio.sqlite3"
    with sqlite3.connect(studio) as db:
        db.executescript("""CREATE TABLE parts(job_id, page, article, payload); CREATE TABLE crawl_offers(job_id, digest, article, payload);
                            CREATE TABLE aleto_directory(url, manufacturer, model, generation, first_year, last_year, updated_at);
                            INSERT INTO crawl_offers VALUES (1,'d','100','{}');
                            INSERT INTO aleto_directory VALUES ('https://aleto.ua/ua/car/volvo-xc90-16-/','VOLVO','XC90','',2016,NULL,'');""")
    row = lambda art, model, year: ["2", "aleto", art, "VOLVO", model, year, "", "Кузов", "Двері", "Деталь", "123", "Б/В", "10.00", "", "", "2026-10-27T20:00:00+00:00"]
    archive(tmp_path / "p.zip", [row("100", "XC90", "2016"), row("200", "XC90", "2016"), row("200", "XC90", "2016"), row("300", "XC60", "2018")])
    report = release_supplement.build(studio, tmp_path / "out.sqlite3", [tmp_path / "p.zip"])
    assert (report["skipped_known"], report["written_offers"]) == (1, 2)
    with sqlite3.connect(tmp_path / "out.sqlite3") as db:
        slugs = {m: slug(c) for m, c in db.execute("SELECT model, catalogue FROM jobs")}
    assert slugs == {"XC90": "volvo-xc90-16-", "XC60": "release-volvo-xc60-2018-"}
