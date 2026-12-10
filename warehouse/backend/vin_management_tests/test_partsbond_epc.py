"""Factory catalogue of PartsBond in the Warehouse: invented vehicle, SQLite, a fake provider. No network, no shared database."""
# Issue #634: paid providers are denied by default. This module exercises paid flows only against
# mocked transports (no credentials, no network), so it allows the guard in its own test process.
import os as _os
_os.environ.setdefault("CARPOT_PAID_PROVIDERS_ALLOWED", "partsbond,plan_parts,vincario,carapi,vinstate,tecalliance")
_os.environ.setdefault("CARPOT_PAID_PROVIDERS_OWNER_APPROVED", "true")
import gzip
import json
import os
import re
import sys
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

sys.path.insert(0, os.path.dirname(__file__))
import partsbond_sample as sample  # noqa: E402
from app.models.vin_evidence import VinEvidenceSnapshot as Evidence
from app.partsbond import PartsBondError
from app.services import partsbond_epc as epc, plan_parts_vin, vehicle_source, vin_management as vm

OWNER = SimpleNamespace(actor_id="owner-actor", workspace_account_id="owner-company")
OTHER = SimpleNamespace(actor_id="other-actor", workspace_account_id="other-company")
CANDIDATE = dict(kind="passenger", manufacturer_id=11, model_id=22, source_modification_id=33, manufacturer="DEMO", model="D90", modification="2.0 AT")
NODES = {**sample.NODES, "part:3:35:N9": [[sample.part("1", "9009001", "Fog lamp", mark=0)]]}


def answer_for(method, params):
    if method == "vin":
        return sample.vin_answer()
    if method == "group":
        return dict(code=1, data=sample.GROUPS)
    if method == "structure":
        key = f"structure:{params['num']}:root" if "subgroup" not in params else f"structure:{params['num']}:{params['subgroup']}:{params['level']}:{params['full_condition_path']}"
        return dict(code=1, data=sample.STRUCTURE[key])
    key = f"part:{params['num']}:{params['subgroup']}:{params['mid']}"
    return sample.node_answer(key, NODES[key])


class Provider:
    """Counts what would be charged. ``fail``: request keys that get no answer (a broken connection)."""

    def __init__(self):
        self.calls, self.fail = [], set()

    def __call__(self, env):
        provider = self

        class Client:
            http = SimpleNamespace(close=lambda: None)

            def get(self, method, params):
                provider.calls.append((method, params))
                if (method, params.get("mid")) in provider.fail:
                    provider.fail.discard((method, params.get("mid")))
                    raise PartsBondError("PartsBond не відповів: ReadTimeout")
                return json.dumps(answer_for(method, params)).encode()

        return Client()


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "epc.sqlite"))
    Evidence.__table__.create(engine)
    __import__('app.models', fromlist=['Account']).Account.__table__.create(engine)   # e-mails of the paid-access list
    monkeypatch.setattr(plan_parts_vin, "_lock", lambda *_: None)    # SQLite has no advisory locks
    monkeypatch.setattr(vm, "_lock", lambda *_: None)
    for key, value in dict(WAREHOUSE_ENV="staging", WAREHOUSE_VEHICLE_SOURCES_ENABLED="true", WAREHOUSE_VIN_PARTSBOND_LIVE="true",
                           WAREHOUSE_VIN_PARTSBOND_OPEN_ID="synthetic", WAREHOUSE_VIN_PARTSBOND_API_TOKEN="a" * 32,
                           WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS="200", WAREHOUSE_VIN_PARTSBOND_DAILY_LIMIT="5",
                           WAREHOUSE_VIN_PARTSBOND_ACCOUNTS="owner-actor:owner-company").items():
        monkeypatch.setenv(key, value)
    factory = lambda: Session(engine, expire_on_commit=False)
    with factory() as session, session.begin():
        mapping = {"names.tsv": sample.NAMES, "equipment.tsv": "\n".join(f"{o['code']}|{o['group']}|{'+' if o['present'] else '-'}|{o['name']}" for o in sample.OPTIONS),
                   "node_conflicts.tsv": "headlight halogen|JB05|авто зі світлодіодними фарами"}
        session.add(Evidence(provider="partsbond", vin=epc.CONFIG_VIN, contract_version=epc.MAPPING_VERSION, source=epc.MAPPING, status="configured",
                             vehicle=dict(files={k: epc._gz(v) for k, v in mapping.items()}), missing=[], logo_field_available=False))
    vehicle_source._packages.clear()
    from app.partsbond import media

    def offline(url, *_, **__):
        raise PartsBondError("no network in tests")
    monkeypatch.setattr(media, "download", offline)
    yield factory
    engine.dispose()


def start(factory, who, provider, **kw):
    with factory() as session:
        return epc.start(session, who, sample.VIN, background=False, session_factory=factory, client_factory=provider, **kw)


def job(factory):
    with factory() as session:
        return epc.job_row(session, sample.VIN).vehicle


def test_only_the_named_account_and_company_may_buy(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_ENV", "staging")
    monkeypatch.setenv("WAREHOUSE_VIN_PARTSBOND_ACCOUNTS", "owner-actor:owner-company")
    assert epc.paid_allowed(OWNER)
    assert not epc.paid_allowed(OTHER)
    assert not epc.paid_allowed(SimpleNamespace(actor_id="owner-actor", workspace_account_id="other-company"))   # same person, other company
    monkeypatch.setenv("WAREHOUSE_ENV", "production")
    assert not epc.paid_allowed(OWNER)


def test_the_whole_catalogue_is_bought_once_and_shared(db):
    provider = Provider()
    start(db, OWNER, provider, max_credits=200)
    state = job(db)
    assert state["status"] == "ready", state
    assert [m for m, _ in provider.calls] == ["vin", "group", "structure", "structure", "structure", "structure", "part", "part", "part", "part"]
    assert state["package"]["tree"]["complete"] and state["package"]["parts"] > 0 and state["spent"] == 80 + 9
    with db() as session:
        package = vehicle_source.find(session, sample.VIN)
        own = package["identities"][0]
        assert own["source"] == "partsbond_vin" and (own["brand"], own["mcid"], own["model"]) == (sample.BRAND, sample.MCID, "D90") and package["epc"]["complete"] is True
        assert not {"manufacturer_id", "model_id", "source_modification_id"} & set(own)      # no directory id is invented
        assert vm.settings(session)["epc_reserved_credits"] == 89          # the shared CRM budget sees the catalogue requests
        assert session.scalar(select(Evidence).where(Evidence.source == epc.CATALOGUE)) is not None
    # another company, the same VIN: everything comes from the shared catalogue, nothing is bought
    other = Provider()
    with db() as session:
        seen = epc.view(session, OTHER, sample.VIN)
    assert seen["paid_allowed"] is False and seen["package"]["parts"] > 0 and seen["saved"]["complete"] and seen["estimate"]["credits"] == 0
    assert "budget" not in seen
    start(db, OTHER, other)
    assert other.calls == [] and job(db)["status"] == "ready"


def test_a_stopped_walk_continues_from_the_first_missing_answer(db, monkeypatch):
    monkeypatch.setenv("WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS", "84")     # VIN 80 + group + three branches
    provider = Provider()
    start(db, OWNER, provider, max_credits=200)
    assert job(db)["status"] == "stopped" and job(db)["reason"] == "budget"
    assert len(provider.calls) == 5
    monkeypatch.setenv("WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS", "200")
    again = Provider()
    start(db, OWNER, again, max_credits=200)
    assert job(db)["status"] == "ready"
    assert [m for m, _ in again.calls] == ["structure", "part", "part", "part", "part"]   # nothing already saved is bought again


def test_the_agreed_sum_is_not_exceeded(db):
    provider = Provider()
    start(db, OWNER, provider, max_credits=82)
    assert job(db)["reason"] == "confirm" and job(db)["spent"] == 82 and len(provider.calls) == 3


def test_an_unanswered_request_is_sent_again_only_when_the_person_continues(db):
    provider = Provider()
    provider.fail.add(("part", "N2"))
    start(db, OWNER, provider, max_credits=200)
    assert job(db)["reason"] == "uncertain" and len(provider.calls) == 9           # stopped at once, nothing repeated by itself
    with db() as session:
        assert epc.view(session, OWNER, sample.VIN)["uncertain"] == 1
    again = Provider()
    start(db, OWNER, again, max_credits=200)                                        # the person pressed «Продовжити»
    assert job(db)["status"] == "ready"
    assert [(m, p.get("mid")) for m, p in again.calls] == [("part", "N2"), ("part", "N9")]   # breadth-first: N3, N1, N2, N9
    with db() as session:
        row = epc.raw_row(session, sample.VIN, epc.cache_key("part", dict(brandCode=sample.BRAND, mcid=sample.MCID, vin=sample.VIN, num="3", mid="N2", subgroup="35")))
        assert row.status == "saved" and row.vehicle["credits"] == 2 and row.vehicle["history"][0]["status"] == "uncertain"
        assert vm.settings(session)["epc_reserved_credits"] == 90                  # the unanswered request stays counted


def test_a_definite_refusal_is_not_bought_again(db, monkeypatch):
    answers = {"N9": dict(code=0, data=[])}
    original = answer_for

    def refusing(method, params):
        return answers.get(params.get("mid")) or original(method, params)
    monkeypatch.setattr(sys.modules[__name__], "answer_for", refusing)
    start(db, OWNER, Provider(), max_credits=200, allow_partial=False)
    again = Provider()
    start(db, OWNER, again, max_credits=200)
    assert again.calls == [] and job(db)["reason"] == "incomplete"


def test_nothing_is_bought_for_an_account_without_paid_access(db):
    provider = Provider()
    with pytest.raises(HTTPException) as refused:
        start(db, OTHER, provider)
    assert refused.value.status_code == 403 and provider.calls == []


def test_saved_data_stay_available_when_the_provider_is_off(db, monkeypatch):
    start(db, OWNER, Provider(), max_credits=200)
    monkeypatch.setenv("WAREHOUSE_VIN_PARTSBOND_LIVE", "false")
    monkeypatch.setenv("WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS", "0")
    vehicle_source._packages.clear()                                         # as after a restart: nothing kept in memory
    with db() as session:
        assert vehicle_source.find(session, sample.VIN)["parts"]
        assert epc.view(session, OTHER, sample.VIN)["saved"]["complete"]
    provider = Provider()
    start(db, OTHER, provider)
    assert provider.calls == [] and job(db)["status"] == "ready"


def test_a_missing_answer_with_the_provider_off_stops_without_a_request(db, monkeypatch):
    monkeypatch.setenv("WAREHOUSE_VIN_PARTSBOND_LIVE", "false")
    provider = Provider()
    start(db, OWNER, provider, max_credits=200)
    assert job(db)["reason"] == "disabled" and provider.calls == []


def test_a_car_missing_from_tecdoc_gets_its_package_without_any_modification(db):
    start(db, OWNER, Provider(), max_credits=200)
    with db() as session:
        package = vehicle_source.find(session, sample.VIN)
    assert vehicle_source.speaks_about(package, None)                                 # no directory choice at all
    assert vehicle_source.speaks_about(package, dict(kind="passenger", source_modification_id=44))
    assert vehicle_source.directory_identities(package) == []                         # nothing to pick in TecDoc
    assert {p["type_id"] for p in package["parts"]} and all(p["oem"] for p in package["parts"])


def test_a_partial_catalogue_is_never_called_complete(db):
    provider = Provider()
    provider.fail.add(("part", "N9"))
    start(db, OWNER, provider, max_credits=200)
    with db() as session:
        assert vm.settings(session)["epc_reserved_credits"] == 89               # the unanswered request stays counted
        view = epc.view(session, OWNER, sample.VIN)
    assert view["saved"]["nodes_loaded"] == 3 and view["saved"]["nodes_total"] == 4 and not view["saved"]["complete"] and view["package"] is None
    with db() as session:
        epc.start(session, OTHER, sample.VIN, max_credits=0, allow_partial=True, background=False, session_factory=db, client_factory=Provider())
        package = vehicle_source.find(session, sample.VIN)
    assert package["epc"] == dict(package["epc"], complete=False, leaves=4, loaded=3)


def test_answers_are_kept_as_received():
    text = json.dumps(sample.vin_answer(), ensure_ascii=False)
    values = epc.raw_values(sample.VIN, "vin", {"vin": sample.VIN}, text, origin="test")
    row = Evidence(**values)
    assert epc.body_of(row) == sample.vin_answer() and gzip.decompress(__import__("base64").b64decode(values["vehicle"]["body"])).decode() == text
    row.vehicle = {**row.vehicle, "sha256": "0" * 64}
    with pytest.raises(PartsBondError):
        epc.body_of(row)


def test_a_name_is_confirmed_only_by_the_same_number_from_an_independent_source():
    payload = dict(types=[dict(canonical_type_id="T1", oem=[dict(code="111", source="oracle")]), dict(canonical_type_id="T2", oem=[dict(code="222", source="aleto")])])
    parts = [dict(type_id="T1", status="candidate", oem=["111"]), dict(type_id="T1", status="candidate", oem=["222"]),
             dict(type_id="T1", status="candidate", oem=["333"]), dict(type_id=None, status="new_type", oem=["111"])]
    out = vehicle_source.confirmed_by_others(payload, parts)
    assert [p["status"] for p in out] == ["confirmed", "candidate", "candidate", "new_type"]


def test_a_list_is_prefetched_without_vehicles_and_estimated(db):
    provider = Provider()
    with db() as session:
        before = epc.estimate_list(session, [sample.VIN])
    assert before["vins"][0]["vin_saved"] is False and before["credits"] == 80 + epc.TYPICAL_REQUESTS - 1 and not before["vins"][0]["exact"]
    epc.run(sample.VIN, "owner-actor", paid=True, build=False, max_credits=200, session_factory=db, client_factory=provider)
    assert job(db)["status"] == "fetched" and len(provider.calls) == 10
    with db() as session:
        after = epc.estimate_list(session, [sample.VIN])["vins"][0]
        assert vehicle_source.find(session, sample.VIN) is None                   # nothing is formed until a person adds the car
        assert session.scalar(select(Evidence).where(Evidence.source == epc.JOB)).vehicle["loaded"] == 4
    assert after == dict(after, vin_saved=True, nodes="4/4", package=False, credits=0, exact=True)
    with db() as session:
        assert epc.view(session, OTHER, sample.VIN)["saved"]["complete"]          # the next client forms it without a request


def test_an_old_package_without_completeness_is_judged_by_the_saved_answers(db, monkeypatch):
    provider = Provider()
    provider.fail.add(("part", "N9"))
    start(db, OWNER, provider, max_credits=200)
    with db() as session:
        epc.start(session, OWNER, sample.VIN, allow_partial=True, background=False, session_factory=db, client_factory=Provider())
    found = dict(vehicle_source.find(db(), sample.VIN))
    found.pop("epc")
    monkeypatch.setattr(vehicle_source, "find", lambda *_: found)               # as the package bought before 2026-12-09
    with db() as session:
        package = epc.view(session, OWNER, sample.VIN)["package"]
    assert (package["complete"], package["nodes_loaded"], package["nodes_total"]) == (False, 3, 4)


def test_a_busy_vin_answer_is_repeated_by_one_click_and_each_request_counts(db, monkeypatch):
    """Code 5 (provider busy): the next click sends one new paid request; the earlier reservation is not returned."""
    import httpx
    from app.partsbond.transport import Client

    answers = [dict(code=5, data=[], msg="busy"), sample.vin_answer()]
    sent = []

    def handler(request):
        sent.append(request.url.path)
        return httpx.Response(200, json=answers.pop(0))

    client = lambda env: Client(env, transport=httpx.MockTransport(handler))
    with pytest.raises(HTTPException):
        vm.paid(sample.VIN, "owner-actor", "request-0000000001", session_factory=db, client_factory=client, repeat=True)
    with pytest.raises(HTTPException) as blocked:                                  # the CRM path keeps its reconciliation
        vm.paid(sample.VIN, "owner-actor", "request-0000000002", session_factory=db, client_factory=client)
    assert "звірка" in blocked.value.detail and len(sent) == 1
    with db() as session:
        state = epc.view(session, OWNER, sample.VIN)
        assert state["vin_attempt"] == dict(status="refused", provider_code=5, provider_message="сервіс зайнятий", busy=True, can_retry=True)
        assert vm.settings(session)["reserved_credits"] == 80
    with pytest.raises(HTTPException) as again:                                    # the same click twice is one request
        vm.paid(sample.VIN, "owner-actor", "request-0000000001", session_factory=db, client_factory=client, repeat=True)
    assert again.value.status_code == 409 and len(sent) == 1
    result = vm.paid(sample.VIN, "owner-actor", "request-0000000003", session_factory=db, client_factory=client, repeat=True)
    assert result["status"] == "saved" and len(sent) == 2
    with db() as session:
        history = vm.attempts(session, sample.VIN)
        assert [a.status for a in history] == ["success", "refused"] and history[0].vehicle["retry_of"] == history[1].id
        assert vm.settings(session)["reserved_credits"] == 160                     # both requests stay in the budget


def test_diagrams_of_the_numbers_are_kept_once_from_the_saved_nodes(db, monkeypatch):
    import io

    from PIL import Image

    from app.partsbond import media
    from app.services import part_reference

    fetched = []

    def diagram(url, *_, **__):
        fetched.append(url)
        out = io.BytesIO()
        Image.new("RGB", (1000, 500), (255, 255, 255)).save(out, "PNG")
        return out.getvalue()
    monkeypatch.setattr(media, "download", diagram)
    start(db, OWNER, Provider(), max_credits=200)
    state = job(db)
    assert state["status"] == "ready" and state["schemes"]["numbers"] > 0 and state["schemes"]["failed"] == 0
    assert len(fetched) == len(set(fetched))                                          # one file per diagram
    with db() as session:
        package = vehicle_source.find(session, sample.VIN)
        found = part_reference.find(session, [(package["report"]["manufacturer"], c) for p in package["parts"] for c in p["oem"]])
    scheme = next(iter(found.values()))["schemes"][0]
    assert scheme["url"].startswith(part_reference.URL) and all(0 <= c <= 1 for p in scheme["points"] for c in p)
    again = Provider()
    start(db, OTHER, again)                                                           # another client: nothing bought, nothing fetched again
    assert again.calls == [] and job(db)["schemes"]["numbers"] == 0 and job(db)["schemes"]["already"] > 0


def big_catalogue(nodes=40, rows=300, hyphen=False, odd=False):
    """A synthetic modern car: 40 nodes x 300 rows = 12 000 raw rows, numbers in the provider's own spelling."""
    names = ["Headlight,  Left", "Headlight,  right", "front door,  Left", "lock,  Left Front"]
    branch = [sample.branch("3", "35", 1, f"node {n}", f"35/{n}", 0, f"B{n}") for n in range(nodes)]
    if odd:                                            # what a real tree can contain: a repeated node and numbers written as text
        branch.append(dict(branch[0]))
        branch[1] = {**branch[1], "level": "1", "has_child": "0", "colorvalue": "1"}
    answers = {}
    for n in range(nodes):
        answers[f"B{n}"] = sample.node_answer(f"part:3:35:B{n}", [[sample.part(str(r % 90 + 1), (f"52{n:03d}-{r:05d}" if hyphen else f"9{n:03d}{r:05d}"),
                                                                       names[r % 4], quantity="120" if r == 0 else "1") for r in range(rows)]])
    return dict(groups=[dict(num="3", label="electrical system")], branch=branch, answers=answers)


def big_provider(data):
    provider = Provider()

    def answer(method, params):
        if method == "vin":
            return sample.vin_answer()
        if method == "group":
            return dict(code=1, data=data["groups"])
        if method == "structure":
            return dict(code=1, data=data["branch"])
        return data["answers"][params["mid"]]
    return provider, answer


def test_a_catalogue_of_more_than_ten_thousand_rows_is_kept_and_formed(db, monkeypatch):
    data = big_catalogue(hyphen=True, odd=True)
    provider, answer = big_provider(data)
    monkeypatch.setattr(sys.modules[__name__], "answer_for", answer)
    started = time.time()
    start(db, OWNER, provider, max_credits=200)
    state = job(db)
    assert state["status"] == "ready", state
    summary = state["package"]
    assert summary["rows"] == 12_000 and summary["tree"]["loaded"] == summary["tree"]["leaves"] == 40
    assert summary["parts"] > 0 and summary["oem"] > 1000 and time.time() - started < 120
    with db() as session:
        package = vehicle_source.find(session, sample.VIN)
        saved = epc.saved_catalogue(session, sample.VIN)
    assert all(re.fullmatch("[A-Z0-9]{3,40}", c) for p in package["parts"] for c in p["oem"])          # 52000-00001 -> 5200000001
    assert any("-" in r["oem"] for r in saved["rows"])                                               # the raw spelling is kept
    assert all(p["quantity"] is None or p["quantity"] <= 99 for p in package["parts"])
    assert saved["stats"]["anomalies"] >= 1 and len(saved["rows"]) == 12_000


def test_a_vin_answer_without_a_year_still_forms_a_package(db, monkeypatch):
    plain = sample.vin_answer()
    plain["data"].pop("year", None)
    plain["standard"].pop("produced_year", None)
    original = answer_for
    monkeypatch.setattr(sys.modules[__name__], "answer_for", lambda m, p: plain if m == "vin" else original(m, p))
    start(db, OWNER, Provider(), max_credits=200)
    with db() as session:
        package = vehicle_source.find(session, sample.VIN)
    assert job(db)["status"] == "ready" and "year" not in package["report"] and package["parts"]


def test_the_platform_owner_grants_paid_access_in_the_crm(db):
    from app.models import Account

    with db() as session, session.begin():
        session.add(Account(id="crm-user", email="Pavlo@Example.test", name="Pavlo", password_hash="x", role="DIRECTOR"))
    user = SimpleNamespace(actor_id="crm-user", workspace_account_id="crm-user")
    owner = lambda action, args, reason="Тест власника": SimpleNamespace(role="Owner", workspace_id=None, action=action, args=args, actor_id="owner", reason=reason)
    with db() as session:
        assert not epc.paid_allowed(user, session)
    with db() as session, session.begin():
        with pytest.raises(HTTPException):
            vm.operation(session, SimpleNamespace(role="Administrator", workspace_id=None, action="vinbase.access", args={}, actor_id="x"))
        state = vm.operation(session, owner("vinbase.access", dict(email="pavlo@example.test", enabled=True)))
        assert [a["email"] for a in state["paid_accounts"] if a["source"] == "crm"] == ["Pavlo@Example.test"]
    with db() as session:
        assert epc.paid_allowed(user, session) and epc.view(session, user, sample.VIN)["paid_allowed"]
    with db() as session, session.begin():
        vm.operation(session, owner("vinbase.access", dict(email="pavlo@example.test", enabled=False)))
        with pytest.raises(HTTPException):
            vm.operation(session, owner("vinbase.access", dict(email="nobody@example.test", enabled=True)))
    with db() as session:
        assert not epc.paid_allowed(user, session)


@pytest.mark.parametrize("change,needle", [
    (dict(WAREHOUSE_VIN_PARTSBOND_LIVE="false"), "вимкнено"),
    (dict(WAREHOUSE_VIN_PARTSBOND_API_TOKEN=""), "ключі"),
    (dict(WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS="10"), "бюджету"),
    (dict(WAREHOUSE_VIN_PARTSBOND_DAILY_LIMIT="0"), "денний ліміт"),
])
def test_every_block_names_its_reason(db, monkeypatch, change, needle):
    for key, value in change.items():
        monkeypatch.setenv(key, value)
    with db() as session:
        reason = vm.settings(session)["blocked_reason"]
        assert needle in reason and epc.view(session, OWNER, sample.VIN)["budget"]["blocked_reason"] == reason
    with pytest.raises(HTTPException) as refused:
        vm.paid(sample.VIN, "owner-actor", "request-0000000099", session_factory=db, client_factory=Provider(), repeat=True)
    assert needle in refused.value.detail
