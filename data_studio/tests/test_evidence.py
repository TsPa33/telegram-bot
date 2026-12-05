"""Market evidence of the parser database: batches per catalogue, sent once, and the queue ordered by client vehicles."""
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "price_engine" / "vendor" / "local_aleto"))
import batch_store  # noqa: E402
import evidence  # noqa: E402

NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


def parser_db(path):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, manufacturer TEXT NOT NULL, model TEXT NOT NULL, year INTEGER,
            generation TEXT NOT NULL, catalogue TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
            vehicle_id INTEGER);
        CREATE TABLE pages (job_id INTEGER NOT NULL, url TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued', errors INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE collection_runs (id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, mode TEXT NOT NULL, started_at TEXT NOT NULL,
            finished_at TEXT, status TEXT NOT NULL);
        CREATE TABLE parts (job_id INTEGER NOT NULL, page TEXT NOT NULL, article TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(job_id,page,article));
        CREATE TABLE crawl_offers (job_id INTEGER NOT NULL, digest TEXT NOT NULL, article TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(job_id,digest));
        CREATE TABLE crawl_observations (job_id INTEGER NOT NULL, page TEXT NOT NULL, digest TEXT NOT NULL, category TEXT NOT NULL,
            subcategory TEXT NOT NULL, observed_at TEXT NOT NULL, PRIMARY KEY(job_id,page,digest));
        CREATE TABLE aleto_directory (url TEXT PRIMARY KEY, manufacturer TEXT NOT NULL, model TEXT NOT NULL, generation TEXT NOT NULL,
            first_year INTEGER, last_year INTEGER, updated_at TEXT NOT NULL);""")
    batch_store.prepare(con)
    for url, model, first, last in (("https://aleto.ua/ua/car/volvo-xc60-2009-2017/", "XC60", 2009, 2017),
                                    ("https://aleto.ua/ua/car/volvo-xc60-2018-2023/", "XC60", 2018, 2026),
                                    ("https://aleto.ua/ua/car/audi-q7-15-/", "Q7", 2015, 2026),
                                    ("https://aleto.ua/ua/car/bmw-x5-g05/", "X5", 2018, 2026)):
        con.execute("INSERT INTO aleto_directory VALUES (?,?,?,?,?,?,?)", (url, url.split("/")[-2].split("-")[0].upper(), model, "", first, last, "x"))
    con.execute("INSERT INTO jobs VALUES (2,'VOLVO','XC60',2022,'','https://aleto.ua/car/volvo-xc60-2018-2023/','partial','','x',NULL)")
    offer = lambda a, title, oem: json.dumps(dict(source_article=a, part_name=title, oem=oem, condition="Б/В", price_uah="1200.00"), ensure_ascii=False)
    con.execute("INSERT INTO parts VALUES (2,'p','101',?)", (json.dumps(dict(json.loads(offer("101", "Фара ліва Volvo XC60 18-26", "31655852")),
                                                                           category="Освітлення", subcategory="Фари", observed_at="2026-11-27T10:00:00"), ensure_ascii=False),))
    con.execute("INSERT INTO crawl_offers VALUES (2,'d1','102',?)", (offer("102", "Парктронік бампера Volvo XC60 18-26", "31341344"),))
    con.execute("INSERT INTO crawl_observations VALUES (2,'p1','d1','Кузов','Бампер','2026-11-28T10:00:00')")
    con.execute("INSERT INTO crawl_observations VALUES (2,'p2','d1','Електрика','Датчики','2026-11-29T10:00:00')")
    con.commit()
    batch_store.enqueue(con, [dict(url=u, manufacturer=m, model=n, generation="", year=y) for u, m, n, y in con.execute(
        "SELECT url, manufacturer, model, first_year FROM aleto_directory ORDER BY url")])
    con.execute("INSERT INTO jobs VALUES (3,'AUDI','Q7',2015,'','https://aleto.ua/ua/car/audi-q7-15-/','completed','','x',NULL)")
    con.execute("INSERT INTO collection_runs VALUES (1,3,'full','2026-10-01','2026-10-01T00:00:00','completed')")
    con.execute("INSERT INTO pages VALUES (3,'https://aleto.ua/ua/car/audi-q7-15-/','done',0)")
    con.execute("UPDATE batch_queue SET status='completed', collected_at='2026-10-01T00:00:00' WHERE url LIKE '%audi%'")
    con.execute("UPDATE batch_queue SET status='completed', collected_at='2026-12-01T00:00:00' WHERE url LIKE '%2009-2017%'")
    con.commit()
    con.close()


def test_a_catalogue_is_sent_once_in_parts_with_every_section_and_again_only_after_new_offers(tmp_path):
    db, st = tmp_path / "local_aleto.sqlite3", tmp_path / "state.sqlite3"
    parser_db(db)
    posted = []
    post = lambda path, body: posted.append(body)  # noqa: E731
    report = evidence.send(post, "d13-srv", db, None, st)
    assert [r["catalogue"] for r in report["sent"]] == ["volvo-xc60-2018-2023"]
    body = posted[0]
    assert body["meta"] | {} == dict(catalogue="volvo-xc60-2018-2023", source="aleto", manufacturer="VOLVO", model="XC60", generation="",
                                     year_from=2018, year_to=2026, status="queued", offers_total=2)
    parktronic = [o for o in body["offers"] if o["article"] == "102"][0]
    assert parktronic["paths"] == [["Електрика", "Датчики"], ["Кузов", "Бампер"]] and parktronic["price_uah"] == 1200.0
    assert evidence.send(post, "d13-srv", db, None, st)["sent"] == [] and len(posted) == 1   # nothing new: nothing sent
    con = sqlite3.connect(db)
    con.execute("INSERT INTO crawl_offers VALUES (2,'d2','103',?)", (json.dumps(dict(source_article="103", part_name="Ключ Volvo XC60 18-26", oem=""), ensure_ascii=False),))
    con.execute("INSERT INTO crawl_observations VALUES (2,'p3','d2','Салон','Ключі','2026-11-30T10:00:00')")
    con.commit()
    con.close()
    assert evidence.send(post, "d13-srv", db, None, st)["sent"][0]["offers"] == 3
    assert evidence.parts_of([dict(article=str(i), title="x" * 300) for i in range(2000)]) and all(
        len(p) <= evidence.PART_OFFERS for p in evidence.parts_of([dict(article=str(i)) for i in range(2000)]))


def test_client_vehicles_order_the_queue_without_starting_it(tmp_path):
    db, st = tmp_path / "local_aleto.sqlite3", tmp_path / "state.sqlite3"
    parser_db(db)
    demand = [dict(manufacturer="VOLVO", model="XC60 II (246)", year=2022, vehicles=2),   # partial catalogue: P2
              dict(manufacturer="AUDI", model="Q7", year=2019, vehicles=1),              # collected two months ago: P3
              dict(manufacturer="VOLVO", model="XC60", year=2012, vehicles=1)]           # collected four days ago: P1
    report = evidence.apply_demand(db, demand, state_path=st, clock=NOW)
    assert (report["P1"], report["P2"], report["P3"], report["catalogues"]) == (1, 1, 1, 3)
    con = sqlite3.connect(db)
    rows = dict(con.execute("SELECT url, priority FROM batch_queue").fetchall())
    assert rows["https://aleto.ua/ua/car/volvo-xc60-2018-2023/"] == evidence.P2
    assert rows["https://aleto.ua/ua/car/audi-q7-15-/"] == evidence.P3
    assert rows["https://aleto.ua/ua/car/volvo-xc60-2009-2017/"] == rows["https://aleto.ua/ua/car/bmw-x5-g05/"] == evidence.P4
    assert con.execute("SELECT status, refresh FROM batch_queue WHERE url LIKE '%audi%'").fetchone() == ("queued", 1)
    assert con.execute("SELECT value FROM batch_preferences WHERE key='sort'").fetchone() == ("priority",)
    order = [u for (u,) in con.execute("SELECT url FROM batch_queue WHERE status='queued' ORDER BY " + batch_store.ORDERS["priority"])]
    assert order[:2] == ["https://aleto.ua/ua/car/volvo-xc60-2018-2023/", "https://aleto.ua/ua/car/audi-q7-15-/"]
    assert evidence.apply_demand(db, demand, state_path=st, clock=NOW)["catalogues"] == 3   # idempotent
    assert evidence.model_key("XC60 II (246)") == evidence.model_key("xc60") == "xc60"


def test_the_agent_lists_the_queue_with_tiers_and_reasons(tmp_path):
    import agent as studio_agent

    db, st = tmp_path / "local_aleto.sqlite3", tmp_path / "state.sqlite3"
    parser_db(db)
    evidence.apply_demand(db, [dict(manufacturer="VOLVO", model="XC60", year=2022, vehicles=2)], state_path=st, clock=NOW)
    agent = studio_agent.Agent(dict(hub_url="https://hub.test", agent_id="d13-srv", database=str(db), state_db=str(st)), "g" * 40)
    listed = agent.do_queue_list({"q": "xc60"})
    assert listed["order"] == "priority" and [r["tier"] for r in listed["rows"]] == ["P2", "P4"]
    assert listed["rows"][0]["vehicles"] == 2 and "не зібрано" in listed["rows"][0]["reason"]
    assert [r["catalogue"] for r in agent.do_queue_list({"status": "completed"})["rows"]] == ["audi-q7-15-", "volvo-xc60-2009-2017"]
