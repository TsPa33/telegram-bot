"""Retention keeps price history, trims only answers and the page log, and the disk guard says no when a disk is low."""
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import maintenance  # noqa: E402
from price_engine.sources import Store, stamp  # noqa: E402

NOW = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


def test_old_answers_and_pages_go_history_stays(tmp_path):
    store = Store(tmp_path / "cache" / "price-worker" / "price_cache.sqlite3")
    store.save_result("old", "e", {}, {"x": 1}, NOW - timedelta(days=91))
    store.save_result("new", "e", {}, {"x": 2}, NOW - timedelta(days=5))
    store.save_page("https://a/1", NOW - timedelta(days=40), "done")
    store.save_page("https://a/2", NOW - timedelta(days=2), "done")
    with sqlite3.connect(store.path) as db:
        db.execute("INSERT INTO live_offers VALUES ('a1','p','c','cat','sub',?, '{}')", (stamp(NOW - timedelta(days=400)),))
    report = maintenance.prune_cache(tmp_path / "cache", now=NOW, results_days=90, pages_days=30, limit_bytes=10 ** 9)
    assert (report["results"], report["pages"], report["over_limit"]) == (1, 1, 0)
    with sqlite3.connect(store.path) as db:
        assert [r[0] for r in db.execute("SELECT fingerprint FROM results")] == ["new"]
        assert db.execute("SELECT count(*) FROM live_offers").fetchone()[0] == 1


def test_over_the_limit_the_oldest_answers_go_first(tmp_path):
    store = Store(tmp_path / "cache" / "price_cache.sqlite3")
    for i in range(1500):
        store.save_result(f"f{i:04}", "e", {}, {"pad": "x" * 2000}, NOW - timedelta(minutes=1500 - i))
    report = maintenance.prune_cache(tmp_path / "cache", now=NOW, results_days=90, pages_days=30, limit_bytes=3_000_000)
    assert report["over_limit"] >= 500 and report["bytes"] <= 3_000_000
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT min(fingerprint) FROM results").fetchone()[0] > "f0000"
        assert db.execute("SELECT max(fingerprint) FROM results").fetchone()[0] == "f1499"


def test_exports_expire_and_low_disk_refuses(tmp_path):
    old, fresh = tmp_path / "old.csv", tmp_path / "new.csv"
    old.write_text("a"), fresh.write_text("b")
    os.utime(old, (0, 0))
    assert maintenance.prune_exports(tmp_path, days=30) == 1 and fresh.exists()
    assert maintenance.main(["check-disk", "--path", str(tmp_path), "--min-free-gb", "0", "--min-free-percent", "0"]) == 0
    assert maintenance.main(["check-disk", "--path", str(tmp_path), "--min-free-gb", "1000000"]) == 1
    assert maintenance.main(["check-disk", "--path", str(tmp_path / "missing")]) == 1
