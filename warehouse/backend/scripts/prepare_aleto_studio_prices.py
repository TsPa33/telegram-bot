"""Convert the verified 0.46 Studio capture into Warehouse Studio price imports."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.aleto_import import identity
from app.services.catalogue_format import ImportRow

ARCHIVE = "carpot_studio_inventory(3).zip"
REVIEW = "review40/catalogue_review.sqlite3"
COLUMNS = tuple(ImportRow.model_fields)


def verified_input(package, records, name):
    expected = records[name]
    path = package / name
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if path.stat().st_size != expected["bytes"] or actual != expected["sha256"]:
        raise ValueError(f"Source manifest mismatch: {name}")
    return path


def rows(archive, name):
    with archive.open(name + ".csv") as stream, io.TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text:
        yield from csv.DictReader(text)


def observations(archive):
    for row in rows(archive, "parts"):
        data = json.loads(row["payload"])
        yield row["job_id"], row["article"], data, data.get("observed_at", ""), data.get("category", ""), data.get("subcategory", "")
    offers = {
        (row["job_id"], row["digest"]): (row["article"], json.loads(row["payload"]))
        for row in rows(archive, "crawl_offers")
    }
    for row in rows(archive, "crawl_observations"):
        key = (row["job_id"], row["digest"])
        if key not in offers:
            raise ValueError("Studio observation references a missing offer")
        article, data = offers[key]
        yield row["job_id"], article, data, row["observed_at"], row["category"], row["subcategory"]


def load(package):
    manifest = json.loads((package / "SHA256_MANIFEST.json").read_bytes())
    entries = {row["path"]: row for row in manifest["files"]}
    archive_path = verified_input(package, entries, ARCHIVE)
    review_path = verified_input(package, entries, REVIEW)
    with sqlite3.connect(review_path.resolve().as_uri() + "?mode=ro", uri=True) as source:
        catalogue = dict(source.execute("SELECT article, publication_status FROM articles"))
        classifications = {
            article: (type_id, code, status, fitment)
            for article, type_id, code, status, fitment in source.execute(
                "SELECT article, type_id, type_code, status, fitment_status FROM article_candidates"
            )
        }

    counts = Counter(review_articles=len(catalogue), review_classifications=len(classifications))
    by_article = defaultdict(dict)
    invalid = set()
    with ZipFile(archive_path) as archive:
        jobs = {row["id"]: row for row in rows(archive, "jobs")}
        for job_id, article, data, stamp, category, subcategory in observations(archive):
            if article not in catalogue:
                continue
            if data.get("source_article") != article or job_id not in jobs:
                raise ValueError("Invalid article or job link in Studio capture")
            if not (data.get("price_uah") or data.get("price_usd")):
                counts["source_rows_without_price"] += 1
                continue
            job = jobs[job_id]
            type_id, code, status, fitment = classifications.get(article, ("", "", "unclassified", "unverified"))
            try:
                record = ImportRow(
                    source="aleto", source_article=article,
                    manufacturer=job["manufacturer"], model=job["model"], generation=job["generation"],
                    category=category or "Джерельна пропозиція", subcategory=subcategory or "Джерельна пропозиція",
                    part_name=data["part_name"], oem=data.get("oem") or "", condition=data.get("condition") or "",
                    price_uah=data.get("price_uah"), price_usd=data.get("price_usd"),
                    source_url=data["source_url"], observed_at=stamp,
                    source_record={
                        "archive_sha256": entries[ARCHIVE]["sha256"], "job_id": job_id,
                        "association": "listing_context_only", "source_job_status": job["status"],
                        "master_type_id": type_id, "master_type_code": code, "classification_status": status,
                        "fitment_status": fitment, "publication_status": catalogue[article],
                    },
                ).model_dump()
            except ValueError:
                invalid.add(article)
                continue
            key = tuple(record[field] for field in ("manufacturer", "model", "generation", "observed_at", "price_uah", "price_usd", "source_url", "condition", "oem"))
            current = by_article[article].get(key)
            if not current or (record["part_name"], job_id) < (current["part_name"], current["source_record"]["job_id"]):
                by_article[article][key] = record

    accepted = {}
    for article, values in sorted(by_article.items()):
        history = list(values.values())
        signatures = {(r["source_url"], identity(r["condition"])) for r in history}
        codes = {identity(r["oem"]) for r in history if r["oem"]}
        prices = defaultdict(set)
        for row in history:
            prices[row["observed_at"]].add((row["price_uah"], row["price_usd"]))
        if article in invalid or len(signatures) != 1 or len(codes) > 1 or any(len(v) > 1 for v in prices.values()):
            counts["conflicting_articles"] += 1
            continue
        # The existing price profile preserves only a single offer title; use
        # the latest source wording without modifying past prices or dates.
        latest = max(history, key=lambda row: (row["observed_at"], row["part_name"]))
        accepted[article] = [{**row, "part_name": latest["part_name"]} for row in history]
    counts["articles"] = len(accepted)
    counts["classified_articles"] = len(set(accepted) & classifications.keys())
    counts["rows"] = sum(map(len, accepted.values()))
    counts["articles_outside_price_import"] = len(catalogue) - len(accepted)
    return accepted, counts


def write_batches(accepted, directory):
    files = []
    current = []
    size = 0

    def write(batch):
        target = directory / f"aleto-studio-prices-{len(files) + 1:03}.csv"
        with target.open("x", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, COLUMNS)
            writer.writeheader()
            writer.writerows(batch)
        with target.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        files.append({"file": target.name, "sha256": checksum, "rows": len(batch)})

    for history in accepted.values():
        for row in history:
            row["source_record"] = json.dumps(row["source_record"], ensure_ascii=False, sort_keys=True)
        # Bound below both the HTTP-upload limit and the stored JSON limit.
        history_bytes = len(json.dumps(history, ensure_ascii=False).encode())
        if history_bytes > 8 * 1024 * 1024 or len(history) > 12000:
            raise ValueError("One article exceeds the upload batch size")
        if current and (size + history_bytes > 8 * 1024 * 1024 or len(current) + len(history) > 12000):
            write(current)
            current, size = [], 0
        current.extend(history)
        size += history_bytes
    if current:
        write(current)
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    repository = Path(__file__).resolve().parents[3]
    if args.output.resolve().is_relative_to(repository):
        parser.error("Keep source observations outside the repository")
    args.output.mkdir(parents=True, exist_ok=False)
    accepted, counts = load(args.package)
    files = write_batches(accepted, args.output)
    manifest_sha = hashlib.sha256((args.package / "SHA256_MANIFEST.json").read_bytes()).hexdigest()
    (args.output / "manifest.json").write_text(
        json.dumps({"source_manifest_sha256": manifest_sha, "counts": counts, "batches": files}, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(dict(counts, batches=len(files)), sort_keys=True))


if __name__ == "__main__":
    main()
