"""«Взнати ціни»: two references, a shared answer, the queue and the paid budget. All data are synthetic; no network, no credits."""
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import Part, Vehicle
from app.models.price_lookup import PriceLookupSpend, SharedPriceReference
from app.services import part_reference, price_lookup
from test_part_reference import another
from test_catalogue_v2 import finish_operation, platform, row  # noqa: F401
from test_price_engine_warehouse import FORBIDDEN, add_part, load, offer, shop  # noqa: F401
from test_stage13_vin_resolution import VIN

GEN = "36011427"


class FakeQueue:
    """The Price Engine queue as the Warehouse sees it (client token only)."""

    def __init__(self):
        self.jobs, self.submitted, self.down, self.online = {}, [], False, True

    def submit(self, who, key, request, refresh=False):
        if self.down:
            raise price_lookup.httpx.ConnectError("down")
        self.submitted.append((who, key, request))
        job_id = f"00000000-0000-4000-8000-{len(self.submitted):012d}"
        self.jobs[job_id] = dict(job_id=job_id, state="queued", terminal=False, error="", result=None)
        return self.read(who, job_id)

    def read(self, who, job_id):
        if self.down:
            raise price_lookup.httpx.ConnectError("down")
        job = dict(self.jobs[job_id])
        if job["state"] == "queued" and not self.online:
            job["state"] = "worker_offline"
        return job

    def answer(self, *amounts):
        for job in self.jobs.values():
            if not job["terminal"]:
                job.update(state="completed" if amounts else "no_results", terminal=True, result=dict(market_reference=dict(
                    currency="USD", found=len(amounts) + 2, accepted=len(amounts), recommended=str(sum(amounts) / len(amounts)) if amounts else None,
                    minimum=str(min(amounts)) if amounts else None, maximum=str(max(amounts)) if amounts else None, confidence="low",
                    limited_sample=len(amounts) < 3, searched_at="2026-12-05T10:00:00+00:00", observed_from="2026-12-04T09:00:00+00:00",
                    observed_to="2026-12-05T09:00:00+00:00")))


@pytest.fixture
def queue(monkeypatch):
    fake = FakeQueue()
    monkeypatch.setattr(price_lookup, "QUEUE", lambda: fake)
    monkeypatch.setattr(price_lookup, "PAID_PROVIDERS", {})
    monkeypatch.setenv("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "true")
    return fake


def lookup(client, part, method="post", **body):
    r = client.post(f"/api/v1/parts/{part}/price-lookup", json=body) if method == "post" else client.get(f"/api/v1/parts/{part}/price-lookup")
    assert r.status_code == 200, r.text
    assert not [word for word in FORBIDDEN if word in r.text.lower()], r.text
    return r.json()


def test_the_shared_base_answers_without_a_search(shop, vehicle, queue):
    load(shop, [offer(1, 2000), offer(2, 2400), offer(3, 2500)])
    part = add_part(shop, vehicle, oem_number=GEN)
    answer = lookup(shop, part)
    used = answer["used"]
    assert (used["state"], used["label"], used["amount"], used["minimum"], used["maximum"], used["offer_count"]) == (
        "found", "Ціна знайдена", "2300.00", "2000.00", "2500.00", 3)
    assert used["is_sale_price"] is False and used["provenance"] == "shared_base"  # the platform owner sees where it came from
    assert queue.submitted == [] and answer["refresh_after"] is None


def test_a_missing_price_is_one_queued_job_shared_by_every_workspace(shop, vehicle, queue):
    part = add_part(shop, vehicle, "Генератор", oem_number=GEN)
    assert lookup(shop, part, "get")["used"]["state"] == "unavailable" and queue.submitted == []  # reading never starts a search
    first = lookup(shop, part)
    assert (first["used"]["state"], first["used"]["label"], first["refresh_after"]) == ("searching", "Пошук ціни", 5)
    assert lookup(shop, part)["used"]["state"] == "searching" and len(queue.submitted) == 1  # a second click waits for the same job
    with Session(engine()) as db:
        row = db.scalar(select(SharedPriceReference).where(SharedPriceReference.kind == "used"))
        text = str(row.question)
        account = db.get(Part, part).account_id
    assert part not in text and account not in text and VIN not in text and "selling" not in text  # the question names no workspace
    queue.answer(Decimal("410"))
    done = lookup(shop, part, "get")["used"]
    assert (done["state"], done["amount"], done["single_offer"], done["minimum"], done["offer_count"]) == ("found", "410.00", True, None, 1)
    # Another workspace with the same donor and part reads the stored answer: no second job.
    other = another("price-lookup-second@example.com")
    car = other.post("/api/v1/vehicles", json=dict(manufacturer="Volvo", model="XC90 II", year=2016, engine="T6"))
    assert car.status_code == 201, car.text
    with Session(engine()) as db:
        mine, theirs = db.get(Vehicle, vehicle["id"]), db.get(Vehicle, car.json()["id"])
        for key in ("fuel_type", "drive_type"):
            setattr(theirs, key, getattr(mine, key))
        db.commit()
    their_part = add_part(other, car.json(), "Генератор", oem_number=GEN)
    theirs = lookup(other, their_part)["used"]
    assert theirs["amount"] == "410.00" and "provenance" not in theirs and len(queue.submitted) == 1  # a client never sees the source


def test_debian_offline_keeps_the_job_and_an_unreachable_queue_blocks_nothing(shop, vehicle, queue):
    part = add_part(shop, vehicle, "Генератор", oem_number=GEN)
    queue.online = False
    waiting = lookup(shop, part)["used"]
    assert (waiting["state"], waiting["label"]) == ("waiting", "Очікується оновлення") and waiting["pending"]
    queue.online = True
    queue.answer(Decimal("400"), Decimal("420"), Decimal("440"))
    assert lookup(shop, part, "get")["used"]["amount"] == "420.00"
    second = add_part(shop, vehicle, "Стартер", oem_number="31407197")
    queue.down = True
    down = lookup(shop, second)
    assert down["used"]["state"] == "unavailable" and down["used"]["label"] == "Ціна тимчасово недоступна"


def test_no_offers_is_said_plainly(shop, vehicle, queue):
    part = add_part(shop, vehicle, "Генератор", oem_number=GEN)
    lookup(shop, part)
    queue.answer()
    used = lookup(shop, part, "get")["used"]
    assert (used["state"], used["label"], used["amount"]) == ("not_enough", "Немає достатньо пропозицій", None)


def catalogue(oem, amount="1250.00", currency="CNY"):
    with Session(engine()) as db:
        part_reference.store(db, dict(provider="fixture", vin=VIN, manufacturer="Volvo", oem=oem, observed="2026-12-01", pictures=[], schemes=[],
                                      price=dict(amount=amount, currency=currency, kind="new"), attributes=[]))
        db.commit()


def test_new_price_comes_from_the_catalogue_in_its_own_currency(shop, vehicle, queue):
    catalogue(GEN)
    part = add_part(shop, vehicle, "Генератор", oem_number=GEN)
    new = lookup(shop, part)["new"]
    assert (new["state"], new["amount"], new["currency"], new["price_kind"]) == ("found", "1250.00", "CNY", "new_original_catalogue")
    assert new["equivalent"] is None and "не гарантована" in new["note"] and new["provenance"] == "partsbond_catalogue"


def test_paid_lookup_needs_a_budget_one_number_and_is_made_once(shop, vehicle, queue, monkeypatch):
    calls = []

    def provider(maker, oem):
        calls.append(oem)
        return dict(provider="fixture", vin=VIN, manufacturer=maker, oem=oem, observed="2026-12-05", pictures=[], schemes=[],
                    price=dict(amount="99.00", currency="CNY", kind="new"), attributes=[])

    monkeypatch.setattr(price_lookup, "PAID_PROVIDERS", {"partsbond": provider})
    two = add_part(shop, vehicle, "Генератор", oem_number="31407197, 31407198")
    assert lookup(shop, two)["new"]["reason"] == "choose_one_oem" and calls == []  # never pay for a guess between numbers
    part = add_part(shop, vehicle, "Генератор", oem_number="31407199")
    off = lookup(shop, part)["new"]
    assert (off["state"], off["label"]) == ("unavailable", "Ціна тимчасово недоступна") and calls == []  # no budget set
    with Session(engine()) as db:
        db.query(SharedPriceReference).filter(SharedPriceReference.kind == "new").delete()
        db.commit()
    monkeypatch.setenv("WAREHOUSE_PARTSBOND_DAILY_LIMIT", "1")
    monkeypatch.setenv("WAREHOUSE_PARTSBOND_WORKSPACE_DAILY_LIMIT", "1")
    found = lookup(shop, part)["new"]
    assert (found["state"], found["amount"], found["currency"]) == ("found", "99.00", "CNY") and calls == ["31407199"]
    again = add_part(shop, vehicle, "Генератор", oem_number="31407199")
    assert lookup(shop, again)["new"]["amount"] == "99.00" and calls == ["31407199"]  # the stored answer, not a second payment
    third = add_part(shop, vehicle, "Генератор", oem_number="31407200")
    assert lookup(shop, third)["new"]["state"] == "unavailable" and calls == ["31407199"]  # the daily budget is spent
    with Session(engine()) as db:
        assert db.scalar(select(func.max(PriceLookupSpend.count))) == 1


def test_own_selling_price_is_never_changed(shop, vehicle, queue):
    part = add_part(shop, vehicle, "Генератор", oem_number=GEN, selling_price="777.00", currency="UAH")
    with Session(engine()) as db:
        before = db.get(Part, part).selling_price
    answer = lookup(shop, part)
    queue.answer(Decimal("10"))
    lookup(shop, part, "get")
    with Session(engine()) as db:
        assert db.get(Part, part).selling_price == before == Decimal("777.00")
    assert answer["own"] == dict(amount="777.00", currency="UAH")
