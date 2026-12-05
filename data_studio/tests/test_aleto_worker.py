"""Headless queue runner on a copy of the real Studio database, with the source replaced by fixtures (no network).

STUDIO_DIR: Catalogue Studio modules. SNAPSHOT_DB: the Studio SQLite (copied, never opened for writing).
"""
import hashlib
import importlib
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import aleto_worker  # noqa: E402

STUDIO = Path(os.environ.get("STUDIO_DIR", ""))
SNAPSHOT = Path(os.environ.get("SNAPSHOT_DB", ""))
pytestmark = pytest.mark.skipif(not (STUDIO / "collector.py").is_file() or not SNAPSHOT.is_file(),
                                reason="STUDIO_DIR and SNAPSHOT_DB are required")


def sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def counts(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        tables = [row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        result = {table: con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] for table in tables}
        result["queue"] = dict(con.execute("SELECT status,count(*) FROM batch_queue GROUP BY 1").fetchall())
        result["blocked"] = (con.execute("SELECT value FROM batch_preferences WHERE key='blocked'").fetchone() or [""])[0]
        result["history_ids"] = con.execute("SELECT count(*),min(rowid),max(rowid) FROM price_history").fetchone()
        return result
    finally:
        con.close()


@pytest.fixture(scope="module")
def collector(tmp_path_factory):
    folder = tmp_path_factory.mktemp("studio")
    db = folder / "local_aleto.sqlite3"
    shutil.copyfile(SNAPSHOT, db)
    module = aleto_worker.load_collector(STUDIO, db)
    module = importlib.reload(module)
    module.DATA_DIR, module.DB_PATH = db.parent, db
    return module


def fixture_source(collector, monkeypatch, read):
    monkeypatch.setattr(collector, "SourceClient", lambda stop=None: SimpleNamespace(read=read))
    monkeypatch.setattr(collector, "decode_html_page", lambda raw: ("fixture", 0))

    def extract(_html, url):
        record = dict(source_article="FIXTURE-" + hashlib.md5(url.encode()).hexdigest()[:8], part_name="Дзеркало праве",
                      oem="FIXTURE", price_uah="100.00", price_usd="", observed_at="2026-12-05T10:00:00+00:00",
                      category="Кузов", subcategory="Дзеркала", source_page=url,
                      source_url="https://aleto.ua/detail/fixture/", condition="used")
        return [record], [], 0, 1

    monkeypatch.setattr(collector, "extract_page", extract)


def test_status_is_read_only():
    before = sha(SNAPSHOT)
    state = aleto_worker.snapshot(SNAPSHOT)
    assert state["contract"] == aleto_worker.CONTRACT and sum(state["queue"].values()) > 0
    assert state["price_history"] > 0 and sha(SNAPSHOT) == before


def test_second_runner_cannot_start(collector):
    import batch_store

    with batch_store.worker_lock(collector.DB_PATH):
        assert aleto_worker.run(collector, collector.DB_PATH, resume=False, limit=1, state=None) == 2


def test_block_pause_and_resume_keep_the_history(collector, monkeypatch, tmp_path):
    db = collector.DB_PATH
    start = counts(db)

    def refused(url, *_):
        raise collector.SourceError("SOURCE_HTTP_403")

    fixture_source(collector, monkeypatch, refused)
    assert aleto_worker.run(collector, db, resume=True, limit=1, state=tmp_path / "state.json") == 3
    blocked = counts(db)
    assert blocked["blocked"] and blocked["queue"].get("running") is None
    assert blocked["queue"].get("paused", 0) >= 1
    assert blocked["price_history"] == start["price_history"] and blocked["parts"] == start["parts"]
    assert (tmp_path / "state.json").is_file()

    # A blocked queue does not restart by itself.
    assert aleto_worker.run(collector, db, resume=False, limit=1, state=None) == 3

    fixture_source(collector, monkeypatch, lambda url, *_: b"fixture")
    assert aleto_worker.run(collector, db, resume=True, limit=2, state=None) == 0
    resumed = counts(db)
    assert not resumed["blocked"] and resumed["queue"].get("running") is None
    finished = sum(resumed["queue"].get(s, 0) for s in ("completed", "partial", "limited"))
    assert finished >= sum(start["queue"].get(s, 0) for s in ("completed", "partial", "limited")) + 1
    for table in ("price_history", "parts", "pages", "crawl_offers", "crawl_observations", "aleto_directory", "qt_review"):
        assert resumed[table] >= start[table], table
    # The old history rows are still there, new ones only appended.
    assert resumed["history_ids"][1] == start["history_ids"][1]
    assert resumed["history_ids"][2] >= start["history_ids"][2]
    assert sum(resumed["queue"].values()) == sum(start["queue"].values())
