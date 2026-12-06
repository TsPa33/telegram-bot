"""Synthetic offers in the real Studio schema; no network, no user data."""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import price_engine
from price_engine import contract, matching, parser_adapter, pricing
from price_engine.engine import Policy, PriceEngine
from price_engine.job_queue import JobQueue, Limits, QueueError
from price_engine.parser_adapter import LiveParser, collector
from price_engine.server import create_app
from price_engine.sources import Store, StudioData, read_only
from price_engine.worker import Worker, checked_url, load_config

NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
STARTER, MIRROR = matching.type_of(2), matching.type_of(50)
ROOT_URL = "https://aleto.ua/ua/car/volvo-xc90-16-/"
STARTER_URL = ROOT_URL + "starter/"
TOKENS = dict(client_token="c" * 40, audit_token="a" * 40, worker_token="w" * 40, signing_key="s" * 40)


def card(article, title, oem="31407197", uah="2275.00", usd="50.00", condition="Б/В", days=3, category="Двигун", subcategory="Стартер"):
    return dict(source_article=article, part_name=title, oem=oem, price_uah=uah, price_usd=usd, condition=condition, category=category, subcategory=subcategory,
                source_url=f"https://aleto.ua/ua/detail/{article}/", source_page=STARTER_URL, observed_at=(NOW - timedelta(days=days)).isoformat())


CARDS = [
    card("1", "Стартер Volvo XC90 16-22 Б/В"),
    card("2", "Стартер Volvo XC90 16-22 Б/В", oem="36010074", uah="2500.00", usd="55.00"),
    card("3", "Стартер Volvo XC60 18-21 T5, T6 Б/В", oem="36010074"),
    card("4", "Стартер Volvo XC90 16-22 Новий аналог", uah="5688.00", usd="125.00", condition="Новий аналог"),
    card("5", "Стартер Volvo XC90 16-22 іржавий Б/В дефект", condition="Б/В дефект"),
    card("6", "Стартер Volvo XC90 23-26 Б/В", oem="36010999"),
    card("7", "Стартер Volvo XC90 16-22 T8 Б/В", oem="36010998"),
    card("8", "Стартер Volvo XC90 16-22 Б/В", uah="", usd=""),
    card("9", "Стартер Volvo XC90 16-22 на з/ч Б/В"),
    card("10", "Стартер Volvo XC90 16-22 комплект 2 шт Б/В"),
    card("11", "Кронштейн генератора Volvo XC90 16-22 T6 Б/В", oem="31430704", subcategory="Кронштейн"),
    card("12", "Генератор Volvo XC90 16-22 T6 Б/В", oem="31407197", subcategory="Генератор"),
    card("13", "Стартер Volvo XC90 16-22 Б/В", oem="36010555", days=120),
]


def studio(path, rows, catalogue=ROOT_URL):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""CREATE TABLE jobs(id INTEGER PRIMARY KEY, manufacturer TEXT, model TEXT, catalogue TEXT);
            CREATE TABLE parts(job_id INTEGER, page TEXT, article TEXT, payload TEXT);""")
        db.execute("INSERT INTO jobs VALUES (1,'VOLVO','XC90',?)", (catalogue,))
        for r in rows:
            db.execute("INSERT INTO parts VALUES (1,?,?,?)", (r["source_page"], r["source_article"], json.dumps(r, ensure_ascii=False)))
            db.execute("INSERT INTO parts VALUES (1,?,?,?)", (ROOT_URL, r["source_article"], json.dumps(r, ensure_ascii=False)))  # the same card on another page
    return path


def ask(**changes):
    return contract.PriceRequest.model_validate({**dict(canonical_type_id=STARTER, name="Стартер", oem=["31407197"], manufacturer="Volvo", model="XC90",
                                                        generation="II (256)", year=2016, engine="T6", modification="AWD"), **changes})


@pytest.fixture
def make(tmp_path):
    def build(rows=CARDS, *, parser=None, clock=lambda: NOW, **policy):
        path = tmp_path / "studio.sqlite3"
        if not path.exists():
            studio(path, rows)
        store = Store(tmp_path / "cache.sqlite3")
        return PriceEngine(StudioData([path]), store, parser and parser(store), Policy(external_enabled=bool(parser), **policy), clock)
    return build


# ---------------------------------------------------------------- selection and statistics

def test_every_offer_is_used_or_has_a_reason_and_the_numbers_are_exact(make):
    result = make().run(ask())
    m = result["market_reference"]
    # The exact number exists, so offers naming another number (2, 3) are another variant and do not fill the sample.
    assert {e["article"]: e["tier"] for e in result["evidence"]} == {"1": "exact_oem"}
    assert (m["minimum"], m["maximum"], m["average"], m["median"], m["recommended"]) == ("2275.00", "2275.00", "2275.00", "2275.00", "2275.00")
    reasons = {r["reason"]: r["count"] for r in result["rejections"]}
    assert reasons == dict(new_analogue=1, other_condition=1, other_years=1, other_engine=1, no_price=1, sold_for_parts=1, kit=1, other_type=1,
                           other_number=3)  # 13 also names another number (and is old)
    assert m["found"] == m["accepted"] + sum(reasons.values()) == 12  # the bracket is another part and is not counted
    assert result["is_sale_price"] is False and m["currency"] == "UAH" and m["limited_sample"]
    assert "single_source" in m["confidence_reasons"] and m["confidence"] == "low"


def test_missing_oem_does_not_block_and_exact_oem_comes_first(make):
    engine = make(CARDS + [card("20", "Стартер Volvo XC90 16-22 Б/В", uah="2300.00"), card("21", "Стартер Volvo XC90 16-22 Б/В", uah="2400.00")])
    by_name = engine.run(ask(oem=[]))
    assert by_name["tiers"] == dict(exact_oem=0, name_model=4, compatible_link=0)
    exact = engine.run(ask())
    assert exact["tiers"] == dict(exact_oem=3, name_model=0, compatible_link=0)
    assert {r["reason"]: r["count"] for r in exact["rejections"]}["other_number"] == 3  # 2, 3 and 13 name another number


def test_no_offers_means_no_price(make):
    result = make().run(ask(canonical_type_id=MIRROR, name="Зовнішнє дзеркало заднього виду", oem=[]))
    m = result["market_reference"]
    assert result["status"] == "no_results" and m["accepted"] == 0 and m["confidence"] == "none"
    assert all(m[k] is None for k in ("minimum", "maximum", "average", "median", "recommended"))


def test_place_is_respected_but_one_number_seen_on_both_sides_is_one_part(make):
    title = "Дзеркало бічне {} у зборі Volvo XC90 16-24 Б/В"
    rows = [card("30", title.format("ліве"), oem="31385640"), card("31", title.format("праве"), oem="31385658"),
            card("32", title.format("ліве"), oem="31385999"), card("33", title.format("праве"), oem="31385999"), card("34", "Дзеркало бічне у зборі Volvo XC90 16-24 Б/В", oem="31385111")]
    request = dict(canonical_type_id=MIRROR, name="Зовнішнє дзеркало заднього виду", placement=dict(side="left"))
    result = make(rows).run(ask(oem=["31385640", "31385658", "31385999"], **request))
    assert {e["article"] for e in result["evidence"]} == {"30", "32", "33"}
    assert {r["reason"] for r in result["rejections"]} == {"other_place", "place_not_stated"}


def test_outliers_are_lone_prices_and_do_not_move_the_recommendation():
    assert pricing.outliers([Decimal(v) for v in (100, 105, 110, 108, 900)]) == {4}
    assert pricing.outliers([Decimal(v) for v in (100, 105, 110, 108, 900, 950)]) == set()  # another variant, not a mistake
    assert pricing.outliers([Decimal(v) for v in (100, 900)]) == set()


def test_limited_sample_old_data_and_broken_prices_are_marked(make):
    rows = [card("1", "Стартер Volvo XC90 16-22 Б/В", days=40), card("2", "Стартер Volvo XC90 16-22 Б/В", uah="9100.00", days=2)]
    rows += [card(str(100 + i), f"Генератор Volvo XC90 16-22 T6 Б/В", oem="", subcategory="Генератор", days=2) for i in range(25)]
    result = make(rows).run(ask())
    m = result["market_reference"]
    assert m["accepted"] == 1 and m["limited_sample"] and m["confidence"] == "low" and "older_observations" in m["confidence_reasons"]
    assert {r["reason"] for r in result["rejections"]} == {"unreliable_price"}


# ---------------------------------------------------------------- cache and accumulated data

def test_answer_is_reused_until_it_expires(make):
    moment = [NOW]
    engine = make(clock=lambda: moment[0])
    first = engine.run(ask())
    assert not first["search"]["cached"]
    again = engine.run(ask(name="  стартер ", oem=["3140 7197"]))
    assert again["search"]["cached"] and again["market_reference"] == first["market_reference"]
    assert not engine.run(ask(year=2017))["search"]["cached"]
    moment[0] += timedelta(hours=73)
    assert not engine.run(ask())["search"]["cached"]


def test_accumulated_databases_are_opened_read_only(make, tmp_path):
    engine = make()
    path = tmp_path / "studio.sqlite3"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    engine.run(ask())
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in tmp_path.glob("studio*")) == ["studio.sqlite3"]
    with closing(read_only(path)) as db, pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM parts")


def test_first_parser_schema_is_read(tmp_path):
    path = tmp_path / "aleto.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""CREATE TABLE products(article TEXT PRIMARY KEY,title TEXT,oem TEXT,condition TEXT,url TEXT,price_uah REAL,price_usd REAL,checked_at TEXT);
            CREATE TABLE product_models(article TEXT,model TEXT,category TEXT,subcategory TEXT,source_page TEXT);""")
        db.execute("INSERT INTO products VALUES ('7','Стартер Volvo XC90 16-22','31407197','Б/У','https://aleto.ua/detail/7/',2320.0,50.0,?)", ((NOW - timedelta(days=37)).isoformat(),))
        db.execute("INSERT INTO product_models VALUES ('7','Volvo XC90','Двигун','Стартер',?)", (STARTER_URL,))
    result = PriceEngine(StudioData([path, tmp_path / "missing.sqlite3"]), Store(tmp_path / "c.sqlite3"), clock=lambda: NOW).run(ask())
    assert result["market_reference"]["average"] == "2320.00"


# ---------------------------------------------------------------- the existing parser

def page(*rows):
    cards = "".join(f"""<div class="detail-item"><div class="detail-item-title"><a href="/ua/detail/{a}/">{t}</a></div>
        <div class="detail-item-chars"><small>Арт. <b>{a}</b></small><small>Ориг. номер <b>{o}</b></small></div><div class="detail-item-labels">Б/В</div>
        <div class="detail-item-uprice">{p} грн</div></div>""" for a, t, o, p in rows)
    return collector.HtmlBytes(f'<html><a class="detail-cat-item" href="{STARTER_URL}">Стартер</a>{cards}</html>'.encode(), "text/html; charset=utf-8")


class Site(collector.SourceClient):
    """The real client of the parser; only the transport is replaced."""

    def __init__(self, pages, robots="User-agent: *\nDisallow: /search/\n"):
        super().__init__()
        self.pages, self.robots, self.requested = pages, robots, []

    def _get(self, url, max_size, types):
        self._sleep()
        if url.endswith("/robots.txt"):
            return self.robots.encode()
        self.requested.append(url)
        answer = self.pages.get(url, "SOURCE_HTTP_404")
        if isinstance(answer, str):
            raise collector.SourceError(answer)
        return answer


FRESH = page(("501", "Стартер Volvo XC90 16-22 Б/В", "31407197", "2 600"), ("502", "Стартер Volvo XC90 16-22 Б/В", "31407197", "2 700"),
             ("503", "Стартер Volvo XC90 16-22 Б/В", "31407197", "2 800"))


def with_site(site, tmp_path, **options):
    return lambda store: LiveParser(store, tmp_path / "data", client=site, **options)


def current():
    return datetime.now(timezone.utc)


def test_vendored_parser_is_the_unchanged_studio_code():
    folder = Path(price_engine.__file__).parent / "vendor" / "local_aleto"
    listed = dict(reversed(line.split()) for line in (folder / "SHA256SUMS").read_text().splitlines())
    actual = {p.name: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest() for p in folder.glob("*.py")}
    assert actual == listed and "collector.py" in actual


def test_parser_runs_without_a_graphical_interface():
    code = "import sys, price_engine.worker; print(sorted({'tkinter','PySide6','qt_studio'} & set(sys.modules)))"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(price_engine.__file__).parents[1]).stdout.strip() == "[]"


def test_external_search_reads_only_pages_of_this_part_and_remembers_them(make, tmp_path):
    site = Site({"https://aleto.ua/ua/n/31407197/": FRESH})
    engine = make([card("1", "Стартер Volvo XC90 16-22 Б/В", days=60)], parser=with_site(site, tmp_path), clock=current, max_age_days=3650)
    result = engine.run(ask())
    assert site.requested == ["https://aleto.ua/ua/n/31407197/"]
    assert result["search"] | dict(local_offers=0) == dict(local_offers=0, external="used", external_pages=1, external_error="", cached=False)
    assert result["market_reference"]["average"] == "2700.00" and result["tiers"]["exact_oem"] == 3
    # A slightly different question finds the stored observations and does not ask the source again.
    assert engine.run(ask(year=2017))["search"]["external"] == "not_needed" and len(site.requested) == 1


def test_enough_local_data_or_a_disabled_switch_means_no_request(make, tmp_path):
    site = Site({})
    rows = [dict(r, source_article=f"{r['source_article']}{i}", oem="31407197", observed_at=current().isoformat()) for i, r in enumerate(CARDS[:3])]
    assert make(rows, parser=with_site(site, tmp_path), clock=current).run(ask())["search"]["external"] == "not_needed"
    assert make(rows).run(ask(canonical_type_id=MIRROR, name="Дзеркало", oem=[]))["search"]["external"] == "disabled"
    assert site.requested == []


def test_a_refusal_of_the_source_stops_requests_and_keeps_local_data(make, tmp_path):
    site = Site({"https://aleto.ua/ua/n/31407197/": "SOURCE_HTTP_403"})
    rows = [dict(CARDS[0], observed_at=current().isoformat())]
    engine = make(rows, parser=with_site(site, tmp_path), clock=current)
    result = engine.run(ask())
    assert result["status"] == "completed" and result["search"]["external_error"] == "source_blocked" and len(site.requested) == 1
    assert engine.run(ask())["search"] | dict(local_offers=0) == dict(local_offers=0, external="unavailable", external_pages=0, external_error="source_blocked", cached=False)
    assert len(site.requested) == 1


def test_robots_rules_and_the_daily_budget_are_obeyed(tmp_path):
    store = Store(tmp_path / "c.sqlite3")
    closed = Site({STARTER_URL: FRESH}, robots="User-agent: *\nDisallow: /ua/car/\n")
    with pytest.raises(parser_adapter.ExternalError, match="source_blocked"):
        LiveParser(store, tmp_path, client=closed).read(STARTER_URL, threading.Event())
    assert closed.requested == []
    with pytest.raises(parser_adapter.ExternalError, match="daily_budget"):
        LiveParser(Store(tmp_path / "d.sqlite3"), tmp_path, client=Site({}), daily_pages=0).read(STARTER_URL, threading.Event())
    assert all("search" not in url for url in LiveParser.oem_pages(["31407197", "bad/../x"]))


# ---------------------------------------------------------------- contract

@pytest.mark.parametrize("change", [dict(vin="YV1LFA2BCG1000001"), dict(name="Стартер YV1LFA2BCG1000001"), dict(modification="тел. +380 67 123 45 67"), dict(name="a@b.ua"),
                                    dict(oem=["YV1LFA2BCG1000001"]), dict(oem=["../../x"]), dict(canonical_type_id="4"), dict(year=1800), dict(customer="x")])
def test_personal_data_and_unknown_fields_are_refused(change):
    with pytest.raises(ValidationError):
        ask(**change)


def test_public_view_has_no_source_names_links_or_articles(make):
    result = make().run(ask())
    text = json.dumps(contract.public_result(result), ensure_ascii=False).casefold()
    assert "aleto" in json.dumps(result).casefold() and not any(w in text for w in ("aleto", "http", "article", "volvo"))


# ---------------------------------------------------------------- queue

class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


QUEUE_POSTGRES = os.getenv("PRICE_QUEUE_TEST_POSTGRES", "")  # a throw-away local database only; its schema price_queue is dropped


@pytest.fixture(params=["sqlite", "postgres"])
def queue(tmp_path, request):
    if request.param == "sqlite":
        return JobQueue(tmp_path / "queue.sqlite3", Limits(per_requester_hour=5), Clock())
    if not QUEUE_POSTGRES.endswith("_test"):
        pytest.skip("PRICE_QUEUE_TEST_POSTGRES is not a *_test database")
    import psycopg
    with psycopg.connect(QUEUE_POSTGRES, autocommit=True) as db:
        db.execute("DROP SCHEMA IF EXISTS price_queue CASCADE")
    return JobQueue(QUEUE_POSTGRES, Limits(per_requester_hour=5), Clock())


INSTANCE = "1" * 32


def test_one_action_is_one_job_and_ready_answers_are_reused(queue, make):
    result = contract.PriceResult.model_validate(make().run(ask()))
    first, created = queue.submit("w1", "k1", ask())
    assert created and first["state"] == "worker_offline" and not first["terminal"]
    assert queue.submit("w1", "k1", ask()) == (first, False)
    assert queue.submit("w1", "k2", ask())[0]["job_id"] == first["job_id"]  # a second click while the first is open
    with pytest.raises(QueueError, match="idempotency_key_reused"):
        queue.submit("w1", "k1", ask(year=2020))
    job = queue.claim("pc", INSTANCE, {})
    assert queue.get("w1", first["job_id"])["state"] == "running" and queue.claim("pc2", INSTANCE, {}) is None
    queue.complete(job["job_id"], job["lease"], result)
    queue.complete(job["job_id"], job["lease"], result)  # repeated delivery of the same answer
    assert queue.get("w1", first["job_id"])["state"] == "completed"
    again, _ = queue.submit("w1", "k3", ask())
    assert again["state"] == "completed" and again["reused"] and again["job_id"] != first["job_id"]
    assert queue.submit("w1", "k4", ask(), refresh=True)[0]["state"] == "queued"
    queue.clock.now += 73 * 3600
    assert queue.submit("w2", "k5", ask())[0]["state"] == "worker_offline"


def test_point_jobs_go_first_and_one_question_of_two_clients_is_searched_once(queue, make):
    result = contract.PriceResult.model_validate(make().run(ask()))
    bulk = queue.submit("mass", "b1", ask(name="Стартер", year=2017), priority="bulk")[0]
    first = queue.submit("w1", "k1", ask())[0]
    second = queue.submit("w2", "k1", ask())[0]  # another workspace asks the same question at the same time
    job = queue.claim("pc", INSTANCE, {})
    assert job["job_id"] == first["job_id"]  # the point job before the older bulk one
    assert queue.claim("pc2", INSTANCE, {})["job_id"] == bulk["job_id"]  # the twin waits, it is not searched twice
    queue.complete(job["job_id"], job["lease"], result)
    twin = queue.get("w2", second["job_id"])
    assert twin["state"] == "completed" and twin["reused"] and twin["result"]["fingerprint"] == result.fingerprint
    assert queue.status()["waiting"] == dict(point=0, bulk=0)


def test_worker_offline_recovers_and_a_forgotten_job_is_closed(queue):
    job_id = queue.submit("w1", "k1", ask())[0]["job_id"]
    queue.claim("pc", INSTANCE, {})
    queue.clock.now += 3000  # lease lost, worker silent
    assert queue.get("w1", job_id)["state"] == "worker_offline"
    queue.clock.now += 20
    assert queue.claim("pc", INSTANCE, {})["job_id"] == job_id
    queue.clock.now += 100
    queue.get("w1", job_id)
    queue.clock.now += 4000
    closed = queue.get("w1", job_id)
    assert (closed["state"], closed["error"]) == ("failed", "worker_offline_too_long")


def test_retries_are_limited_and_a_late_answer_is_refused(queue, make):
    job_id = queue.submit("w1", "k1", ask())[0]["job_id"]
    leases = []
    for attempt in (1, 2, 3):
        job = queue.claim("pc", INSTANCE, {})
        assert job["attempt"] == attempt
        leases.append(job["lease"])
        if attempt == 1:
            queue.fail(job_id, job["lease"], "worker_error")
            assert queue.claim("pc", INSTANCE, {}) is None  # waits before the next attempt
        queue.clock.now += 61 if attempt > 1 else 16
        queue.get("w1", job_id)
        queue.clock.now += 60
    assert (queue.get("w1", job_id)["state"], queue.get("w1", job_id)["error"]) == ("failed", "lease_expired")
    with pytest.raises(QueueError, match="lease_lost"):
        queue.complete(job_id, leases[0], contract.PriceResult.model_validate(make().run(ask())))


def test_job_time_limit_holds_even_with_renewals(queue):
    queue.submit("w1", "k1", ask())
    job = queue.claim("pc", INSTANCE, {})
    for _ in range(7):
        queue.clock.now += 40
        queue.renew(job["job_id"], job["lease"])
    queue.clock.now += 40
    with pytest.raises(QueueError, match="lease_lost"):
        queue.renew(job["job_id"], job["lease"])


def test_restarted_worker_releases_its_old_job(queue):
    job_id = queue.submit("w1", "k1", ask())[0]["job_id"]
    queue.claim("pc", INSTANCE, {})
    assert queue.claim("pc", "2" * 32, {}) is None and queue.get("w1", job_id)["state"] == "queued"


def test_cancel_abuse_limits_and_ownership(queue):
    job_id = queue.submit("w1", "k0", ask())[0]["job_id"]
    job = queue.claim("pc", INSTANCE, {})
    assert queue.cancel("w1", job_id)["state"] == "cancelled" == queue.cancel("w1", job_id)["state"]
    with pytest.raises(QueueError, match="cancelled"):
        queue.renew(job_id, job["lease"])
    with pytest.raises(QueueError, match="job_not_found"):
        queue.get("w2", job_id)
    for year in range(2000, 2004):
        queue.submit("w1", f"k{year}", ask(year=year))
    with pytest.raises(QueueError, match="too_many_requests"):
        queue.submit("w1", "kx", ask(year=2010))


def test_result_for_another_request_is_refused(queue, make):
    queue.submit("w1", "k1", ask(year=2018))
    job = queue.claim("pc", INSTANCE, {})
    with pytest.raises(QueueError, match="result_of_another_request"):
        queue.complete(job["job_id"], job["lease"], contract.PriceResult.model_validate(make().run(ask())))


# ---------------------------------------------------------------- HTTP and worker

@pytest.fixture
def app(tmp_path):
    return create_app(JobQueue(tmp_path / "http.sqlite3", Limits(retry_seconds=0)), **TOKENS)


def post(http, request=None, key="k1", token=TOKENS["client_token"], **body):
    return http.post("/v1/price-jobs", json=dict(request=(request or ask()).model_dump(mode="json"), **body),
                     headers={"Authorization": "Bearer " + token, "X-Requester": "w1", "Idempotency-Key": key})


class Wire(httpx.BaseTransport):
    """Worker <-> server without sockets; can lose connections at chosen calls."""

    def __init__(self, app):
        self.http, self.calls, self.drop, self.lose_answer, self.tamper = TestClient(app), [], set(), set(), False

    def handle_request(self, request):
        action = request.url.path.rsplit("/", 1)[-1]
        self.calls.append(action)
        if action in self.drop:
            self.drop.discard(action)
            raise httpx.ConnectError("offline")
        answer = self.http.request(request.method, request.url.path, content=request.read(), headers=dict(request.headers))
        if action in self.lose_answer:
            self.lose_answer.discard(action)
            raise httpx.ReadTimeout("lost")
        content = answer.content.replace(b'"year":2016', b'"year":2017') if self.tamper else answer.content
        return httpx.Response(answer.status_code, content=content, headers={"content-type": "application/json"})


def worker_for(app, engine):
    wire = Wire(app)
    return Worker(engine, "http://127.0.0.1", TOKENS["worker_token"], TOKENS["signing_key"], transport=wire, poll_seconds=0.01, max_pause=0.05), wire


def test_full_path_public_answer_and_audit(app, make):
    http = TestClient(app)
    job = post(http).json()
    assert job["state"] == "worker_offline"
    worker, _ = worker_for(app, make())
    assert worker.step() is True and worker.step() is False
    headers = {"Authorization": "Bearer " + TOKENS["client_token"], "X-Requester": "w1"}
    done = http.get("/v1/price-jobs/" + job["job_id"], headers=headers).json()
    assert done["state"] == "completed" and done["result"]["market_reference"]["average"] == "2275.00" and "evidence" not in done["result"]
    audit = http.get("/v1/audit/price-jobs/" + job["job_id"], headers={"Authorization": "Bearer " + TOKENS["audit_token"]}).json()
    assert {e["source"] for e in audit["result"]["evidence"]} == {"aleto"} and [e["event"] for e in audit["events"]] == ["queued", "running", "completed"]
    assert post(http, key="k2").json()["reused"] is True


def test_connection_losses_do_not_lose_or_duplicate_the_answer(app, make):
    http = TestClient(app)
    job_id = post(http).json()["job_id"]
    worker, wire = worker_for(app, make())
    wire.drop, wire.lose_answer = {"claim", "complete"}, set()
    thread = threading.Thread(target=worker.run, daemon=True)
    thread.start()
    headers = {"Authorization": "Bearer " + TOKENS["client_token"], "X-Requester": "w1"}
    for _ in range(400):
        job = http.get("/v1/price-jobs/" + job_id, headers=headers).json()
        if job["terminal"]:
            break
        threading.Event().wait(0.05)
    worker.stopping.set()
    thread.join(5)
    assert (job["state"], job["attempts"]) == ("completed", 1) and wire.calls[0] == "claim" and wire.calls.count("complete") == 2
    post(http, ask(year=2017), key="k9")
    again, wire = worker_for(app, make())
    wire.lose_answer = {"complete"}
    assert again.step() and wire.calls.count("complete") == 2
    assert http.get("/v1/status", headers=headers).json()["jobs"] == {"completed": 2}


def test_rights_are_separate_and_forged_messages_are_refused(app, make):
    http = TestClient(app)
    assert post(http, token=TOKENS["worker_token"]).status_code == 401 and post(http, token="x").status_code == 401
    job_id = post(http).json()["job_id"]
    bearer = lambda name: {"Authorization": "Bearer " + TOKENS[name], "X-Requester": "w1"}
    assert http.get("/v1/price-jobs/" + job_id, headers=bearer("worker_token")).status_code == 401
    assert http.get("/v1/audit/price-jobs/" + job_id, headers=bearer("client_token")).status_code == 401
    claim = dict(worker_id="pc", instance=INSTANCE)
    assert http.post("/v1/worker/claim", json=claim, headers=bearer("client_token")).status_code == 401
    worker, wire = worker_for(app, make())
    wire.tamper = True
    with pytest.raises(ValueError, match="signature"):
        worker.step()
    result = make().run(ask())
    answer = http.post(f"/v1/worker/jobs/{job_id}/complete", json=dict(lease="0" * 32, result=result, signature="0" * 64), headers=bearer("worker_token"))
    assert answer.status_code == 403


def test_rejected_values_are_not_echoed_and_bodies_are_limited(app):
    http = TestClient(app)
    headers = {"Authorization": "Bearer " + TOKENS["client_token"], "X-Requester": "w1", "Idempotency-Key": "k"}
    body = dict(request=ask().model_dump(mode="json") | dict(name="+380 67 123 45 67"))
    answer = http.post("/v1/price-jobs", json=body, headers=headers)
    assert answer.status_code == 422 and "380" not in answer.text
    assert http.post("/v1/price-jobs", content=b"x" * 600_000, headers=headers).status_code == 413
    with pytest.raises(ValueError):
        create_app(None, **{**TOKENS, "worker_token": TOKENS["client_token"]})


def test_worker_settings(tmp_path):
    for url in ("http://example.com", "ftp://x", "https://u:p@example.com"):
        with pytest.raises(ValueError):
            checked_url(url)
    path = tmp_path / "worker.json"
    path.write_text(json.dumps(dict(server_url="https://example.com/", policy=dict(fresh_days=7))), encoding="utf-8")
    config = load_config(path)
    assert config["policy"].fresh_days == 7 and not config["policy"].external_enabled and config["data_dir"] == (tmp_path / "data").resolve()
    path.write_text(json.dumps(dict(server_url="https://example.com/", token="x")), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown settings"):
        load_config(path)


def test_cancel_stops_a_running_search(tmp_path, make):
    app = create_app(JobQueue(tmp_path / "cancel.sqlite3", Limits(lease_seconds=1)), **TOKENS)
    http, engine, searching = TestClient(app), make(), threading.Event()

    def slow(request, *, refresh, stop):
        searching.set()
        assert stop.wait(10)
        raise InterruptedError("cancelled")
    engine.run = slow
    job_id = post(http).json()["job_id"]
    worker, wire = worker_for(app, engine)
    thread = threading.Thread(target=worker.step)
    thread.start()
    assert searching.wait(5)
    headers = {"Authorization": "Bearer " + TOKENS["client_token"], "X-Requester": "w1"}
    assert http.post(f"/v1/price-jobs/{job_id}/cancel", headers=headers).json()["state"] == "cancelled"
    thread.join(5)
    assert not thread.is_alive() and "complete" not in wire.calls and "fail" not in wire.calls
