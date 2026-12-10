"""P0 of issue #634: zero calls to paid transports, even with every flag and key enabled,
on retries, direct calls and errors. Transports are mocked; nothing leaves the process."""
import pathlib
import re
import urllib.request

import httpx
import pytest

from app.services.vin_intelligence import paid_guard

LIVE_ENV = {
    "PARTSBOND_LIVE": "true", "PARTSBOND_OPEN_ID": "test-open-id", "PARTSBOND_API_TOKEN": "0" * 32,
    "PLAN_PARTS_ENABLED": "true", "PLAN_PARTS_API_KEY": "test-key",
    "WAREHOUSE_VINCARIO_ENABLED": "true", "WAREHOUSE_VINCARIO_API_KEY": "k", "WAREHOUSE_VINCARIO_SECRET_KEY": "s",
    "WAREHOUSE_CARAPI_ENABLED": "true", "WAREHOUSE_CARAPI_TOKEN": "t",
    "WAREHOUSE_VINSTATE_TEST_ENABLED": "true", "WAREHOUSE_VINSTATE_API_KEY": "v", "WAREHOUSE_ENV": "staging",
}


@pytest.fixture
def everything_enabled(monkeypatch):
    for k, v in LIVE_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("CARPOT_PAID_PROVIDERS_ALLOWED", raising=False)
    monkeypatch.delenv("CARPOT_PAID_PROVIDERS_OWNER_APPROVED", raising=False)
    paid_guard.reset_counters()
    calls = []

    def no_network(*args, **kwargs):
        calls.append(args)
        raise AssertionError("network call attempted")
    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    return calls


def counting_transport(calls):
    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={"code": 1, "data": {"x": 1}})
    return httpx.MockTransport(handler)


def test_default_is_deny_for_every_paid_provider():
    for name in paid_guard.PAID_PROVIDERS:
        assert not paid_guard.is_allowed(name, env={})
        with pytest.raises(paid_guard.PaidProviderBlocked):
            paid_guard.require_allowed(name, env={})


def test_flags_alone_do_not_allow():
    env = {**LIVE_ENV, "CARPOT_PAID_PROVIDERS_ALLOWED": "partsbond"}
    assert not paid_guard.is_allowed("partsbond", env)                       # no owner approval
    env["CARPOT_PAID_PROVIDERS_OWNER_APPROVED"] = "true"
    assert paid_guard.is_allowed("partsbond", env)                           # explicit, both needed
    assert not paid_guard.is_allowed("plan_parts", env)


def test_url_of_a_paid_host_is_blocked_even_under_another_name():
    env = {"CARPOT_PAID_PROVIDERS_ALLOWED": "vincario", "CARPOT_PAID_PROVIDERS_OWNER_APPROVED": "true"}
    with pytest.raises(paid_guard.PaidProviderBlocked) as e:
        paid_guard.require_allowed("vincario", url="https://api.partsbond.com/api/cars/vin", env=env)
    assert e.value.provider == "partsbond"
    with pytest.raises(paid_guard.PaidProviderBlocked):
        paid_guard.require_allowed("", env=env)


def test_partsbond_client_never_reaches_transport(everything_enabled):
    from app.partsbond import PartsBondError
    from app.partsbond.transport import Client
    sent = []
    for _ in range(3):                                                       # retries change nothing
        with pytest.raises(PartsBondError):
            Client(env=LIVE_ENV, transport=counting_transport(sent)).get("vin", {"vin": "YV4A22PK2G1092943"})
    assert sent == []
    assert paid_guard.blocked_attempts()["partsbond"] == 3


def test_partsbond_images_are_blocked(everything_enabled):
    from app.partsbond import PartsBondError, media
    sent = []
    with pytest.raises(PartsBondError):
        media.download("https://img.partsbond.com/x.png", transport=counting_transport(sent),
                       resolve=lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])
    assert sent == []


def test_plan_parts_catalogue_never_reaches_transport(everything_enabled):
    from app.services.plan_parts import PlanPartsClient, PlanPartsError
    sent = []
    client = PlanPartsClient(transport=counting_transport(sent))
    with pytest.raises(PlanPartsError):
        client.brands("workspace-1")
    assert sent == []


def test_vincario_carapi_vinstate_blocked(everything_enabled):
    from app.services import vin_carapi, vin_europe, vin_vincario_balance, vin_vinstate
    assert vin_europe.europe_vin("YV4A22PK2G1092943") is None
    assert vin_carapi.decode("YV4A22PK2G1092943") is None
    assert vin_vincario_balance.fetch_balance()["status"] == "paid_provider_blocked"
    with pytest.raises(RuntimeError):
        vin_vinstate.decode("YV4A22PK2G1092943")
    assert everything_enabled == []                                          # urlopen never called


def test_vincario_trial_preview_blocked(everything_enabled):
    from app.services import vin_vincario_trial
    vin = next(iter(vin_vincario_trial.CONTROL_VINS))
    assert vin_vincario_trial.preview(vin, acknowledged=True)["status"] == "paid_provider_blocked"
    assert everything_enabled == []


PAID_HOST = re.compile(r"api\.partsbond\.com|plan\.parts/|api\.vincario\.com|carapi\.dev|vinstate\.com/api")


def test_every_module_naming_a_paid_host_uses_the_guard():
    """Static gate: a new paid transport cannot be added without the central guard."""
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    offenders = sorted(str(path.relative_to(root)).replace("\\", "/") for path in root.rglob("*.py")
                       if PAID_HOST.search(path.read_text(encoding="utf-8", errors="ignore"))
                       and path.name != "paid_guard.py"
                       and not any(m in path.read_text(encoding="utf-8", errors="ignore")
                                   for m in ("paid_guard", "_paid_guard()")))
    assert offenders == []
