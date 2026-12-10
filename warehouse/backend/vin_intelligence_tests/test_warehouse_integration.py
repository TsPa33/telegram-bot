"""Warehouse path of VIN Intelligence without a database: decode -> signed context ->
vin_resolution.search (delegated) -> choice token -> selected_candidate revalidation."""
from types import SimpleNamespace

import pytest

from app.services import unified_catalogue
from app.services import vin_resolution as resolution
from app.services.vin_intelligence import engine as eng
from app.services.vin_intelligence import stored, warehouse
from app.services.vin_intelligence import vin as vinmod
from app.services.vin_intelligence.providers import astra
from app.services.vin_intelligence.providers.base import NO_DATA, UNAVAILABLE

from fixtures import FakeProvider, astra_daf_rows, daf_candidates

DAF = "XLRTE47MS0E774889"


class DafDirectory:
    """catalogue-api fixture shaped like the Oracle directory endpoints."""

    def __init__(self):
        self.rows = daf_candidates()
        self.calls = []

    def get(self, path, params):
        endpoint = path.split("/")[-1]
        self.calls.append(endpoint)
        kind = params.get("kind")
        if endpoint in ("manufacturers", "manufacturer-directory"):
            items = [{"id": 24, "name": "DAF"}] if kind == "commercial" and "daf".startswith(params.get("name", "").casefold()[:3]) else []
        elif endpoint == "models":
            items = [{"id": 5539, "name": "XF 105", "construction_interval": "10.2005 - "}] if kind == "commercial" else []
        elif endpoint == "modifications":
            items = [{"id": r["source_modification_id"], "model_id": 5539, "name": r["modification"],
                      "construction_interval": r["construction_interval"]} for r in self.rows]
        elif endpoint == "attributes":
            row = next(r for r in self.rows if r["source_modification_id"] == params["car_id"])
            items = row["attributes"]
        else:
            raise unified_catalogue.CatalogueUnavailable("not in fixture")
        items = sorted([i for i in items if i.get("id", 1) > params.get("after", 0)], key=lambda i: i.get("id", 0))
        return dict(source="oracle", kind=kind, vehicle_identity_only=True, fitment_verified=False, items=items,
                    next_after=None, truncated=False, source_modification_id=params.get("car_id"))


@pytest.fixture
def daf_engine(monkeypatch):
    rows, positional = astra_daf_rows()
    observations, kept, _, _ = astra.analyse(vinmod.validate(DAF), rows, positional)
    engine = eng.Engine([FakeProvider("astra_tas_targa", observations, kept),
                         FakeProvider("nhtsa_vpic_local", status=NO_DATA)], catalogue=None)
    monkeypatch.setattr(warehouse, "get_engine", lambda: engine)
    monkeypatch.setattr(stored, "read", lambda db, who, vin: ([], {"vin": vin, "vehicle": {}}, []))
    warehouse.clear_cache()
    directory = DafDirectory()
    monkeypatch.setattr(unified_catalogue.CatalogueAdapter, "get", lambda self, path, params: directory.get(path, params))
    return engine


def who():
    return SimpleNamespace(workspace_account_id="workspace-1", actor_id="actor-1",
                           session=SimpleNamespace(token_hash="session-1"))


def clarify(**answers):
    from app.schemas import VinClarifications
    return VinClarifications(answers=answers)


def test_decode_keeps_existing_contract_and_never_invents_year(daf_engine):
    decoded = warehouse.decode(None, who(), DAF)
    assert decoded["vehicle"]["manufacturer"] == "DAF" and decoded["vehicle"]["body_class"] == "Сідельний тягач"
    assert "year" not in decoded["vehicle"]
    assert decoded["intelligence"]["status"] == "recognised" and decoded["intelligence"]["paid_requests"] == 0
    context = resolution.trusted_context(resolution.issue_context(decoded, who()), who())
    assert context["details"]["intelligence"]["contract"] == "vin-intelligence/1.0"


def test_search_offers_three_signed_choices_and_power_question(daf_engine):
    from app.services.unified_catalogue import CatalogueAdapter
    decoded = warehouse.decode(None, who(), DAF)
    context = resolution.trusted_context(resolution.issue_context(decoded, who()), who())
    page = resolution.search(CatalogueAdapter(), context, clarify(), who())
    assert sorted(i["source_modification_id"] for i in page["items"]) == [8387, 8388, 8389]
    assert page["questions"][0]["field"] == "engine_power_kw"
    assert page["questions"][0]["options"] == ["300 kW", "340 kW", "375 kW"]
    assert page["automatic"] is None and page["intelligence"]["legacy_disagreements"] == 0


def test_power_answer_leaves_8387_and_its_token_is_revalidated(daf_engine):
    from app.services.unified_catalogue import CatalogueAdapter
    decoded = warehouse.decode(None, who(), DAF)
    context = resolution.trusted_context(resolution.issue_context(decoded, who()), who())
    answers = clarify(engine_power_kw="340 kW")
    page = resolution.search(CatalogueAdapter(), context, answers, who())
    assert [i["source_modification_id"] for i in page["items"]] == [8387]
    candidate, _ = resolution.selected_candidate(CatalogueAdapter(), context, answers, page["items"][0]["choice"], who())
    assert candidate["source_modification_id"] == 8387 and candidate["kind"] == "commercial"


def test_token_of_another_workspace_or_changed_answers_is_rejected(daf_engine):
    from fastapi import HTTPException
    from app.services.unified_catalogue import CatalogueAdapter
    decoded = warehouse.decode(None, who(), DAF)
    context = resolution.trusted_context(resolution.issue_context(decoded, who()), who())
    page = resolution.search(CatalogueAdapter(), context, clarify(engine_power_kw="340 kW"), who())
    token = page["items"][0]["choice"]
    with pytest.raises(HTTPException):
        resolution.selected_candidate(CatalogueAdapter(), context, clarify(engine_power_kw="300 kW"), token, who())
    other = SimpleNamespace(workspace_account_id="workspace-2", actor_id="actor-2", session=SimpleNamespace(token_hash="s2"))
    with pytest.raises(HTTPException):
        resolution.selected_candidate(CatalogueAdapter(), context, clarify(engine_power_kw="340 kW"), token, other)


def test_not_found_and_outage_messages(monkeypatch):
    monkeypatch.setattr(stored, "read", lambda db, who, vin: ([], {"vin": vin, "vehicle": {}}, []))
    for status, expected in ((NO_DATA, "not_found"), (UNAVAILABLE, "unavailable")):
        warehouse.clear_cache()
        engine = eng.Engine([FakeProvider("a", status=status)], catalogue=None)
        monkeypatch.setattr(warehouse, "get_engine", lambda engine=engine: engine)
        decoded = warehouse.decode(None, who(), DAF)
        assert decoded["intelligence"]["status"] == expected and decoded["vehicle"] == {}
    assert "Вибачте" in eng.MESSAGES[eng.NOT_FOUND]


def test_outage_is_not_cached(monkeypatch):
    warehouse.clear_cache()
    down = FakeProvider("a", status=UNAVAILABLE)
    engine = eng.Engine([down], catalogue=None)
    warehouse._public_decode(DAF, engine)
    warehouse._public_decode(DAF, engine)
    assert down.calls == 2


def test_stored_factory_observations_are_exact_vin_evidence():
    obs = stored.observations({"live_data_received": True, "cache_source": "partsbond",
                               "vehicle": {"manufacturer": "Volvo", "model": "XC60", "engine_code": "B4204T",
                                           "engine_displacement_l": "2.0", "fuel_type": "Бензин"}})
    by = {o.field: o for o in obs}
    assert by["manufacturer"].value == "VOLVO" and by["engine_code"].reliability == 88
    assert by["displacement_cc"].value == 2000 and by["displacement_cc"].precision == 100


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("WAREHOUSE_VIN_INTELLIGENCE", raising=False)
    assert not warehouse.enabled()


def test_remote_decoder_requires_private_or_tls_url_and_uses_proxy():
    import httpx
    from app.services.vin_intelligence.providers.remote import RemoteDecoder
    with pytest.raises(ValueError):
        RemoteDecoder("http://203.0.113.5:8640", "t" * 40)                  # public plain HTTP refused
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"status": "ok", "observations": [
            {"field": "manufacturer", "value": "DAF", "source": "astra_tas_targa", "evidence_type": "pattern_consensus",
             "reliability": 65, "group": "astra"}], "configurations": []})
    r = RemoteDecoder("http://d13-srv.example.ts.net:8640", "t" * 40, transport=httpx.MockTransport(handler)).lookup(vinmod.validate(DAF))
    assert r.status == "ok" and r.observations[0].value == "DAF" and seen["auth"] == "Bearer " + "t" * 40
    assert RemoteDecoder("https://vin.example", "t" * 40, proxy="http://relay.railway.internal:1056").proxy


def test_remote_outage_is_unavailable_not_no_data():
    import httpx
    from app.services.vin_intelligence.providers.remote import RemoteDecoder
    down = RemoteDecoder("https://vin.example", "t" * 40, transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    assert down.lookup(vinmod.validate(DAF)).status == UNAVAILABLE
