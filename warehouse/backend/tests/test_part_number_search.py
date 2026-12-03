import pytest


@pytest.fixture
def stock(logged, vehicle):
    def add(name, **numbers):
        created = logged.post("/api/v1/parts", json={"name": name, "vehicle_id": vehicle["id"], **numbers})
        assert created.status_code == 201, created.text
        return created.json()
    return add("Важіль", oem_number="1K0 407 151 BC"), add("Фільтр", article_number="OC-90/1"), add("Бампер 2016")


@pytest.mark.parametrize("query,found", [
    ("1K0407151BC", "Важіль"), ("1k0-407-151 bc", "Важіль"), ("1K0 407 151 BC", "Важіль"), ("407151", "Важіль"),
    ("oc901", "Фільтр"), ("OC 90/1", "Фільтр"), ("Бампер 2016", "Бампер 2016"), ("бампер", "Бампер 2016"),
])
def test_stock_is_found_by_any_spelling_of_the_number(logged, stock, query, found):
    result = logged.get("/api/v1/parts", params={"q": query}).json()
    assert [part["name"] for part in result["items"]] == [found] and result["total"] == 1


def test_the_number_is_stored_as_entered_and_is_optional(logged, stock):
    assert stock[0]["oem_number"] == "1K0 407 151 BC" and stock[2]["oem_number"] == ""
    received = logged.post(f"/api/v1/parts/{stock[2]['id']}/operations", json={"type": "receipt", "quantity": 1, "reason": "Без OEM"})
    assert received.status_code == 200, received.text
    assert logged.get("/api/v1/parts", params={"q": "1K0407151B_"}).json()["total"] == 1  # a wildcard of LIKE is not a wildcard here
