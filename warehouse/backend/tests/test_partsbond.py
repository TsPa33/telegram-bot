"""Vehicle data adapter without a database and without a network. Every sample is invented."""
import copy
import hashlib
import json

import httpx
import pytest

import partsbond_sample as sample
from app.partsbond import PartsBondError, archive, catalogue, conditions, media, parts, service, transport, tree, vehicle
from app.partsbond.compare import compare
from app.partsbond.master import Evidence, Rules, map_occurrence
from app.partsbond.store import Store, cache_key, estimate, run_batch

NODE = dict(brandCode=sample.BRAND, mcid=sample.MCID, num="3", mid="N1", subgroup="35", vin=sample.VIN)
LIVE = {"PARTSBOND_LIVE": "true", "PARTSBOND_OPEN_ID": "open-1", "PARTSBOND_SECRET_KEY": "secret-1"}


class Fake:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def get(self, method, params):
        self.calls.append((method, params))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer).encode()


# transport

def test_token_is_hashed_once_and_a_ready_token_is_used_as_it_is():
    assert transport.credentials(LIVE) == ("open-1", hashlib.md5(b"open-1secret-1").hexdigest())
    ready = "a" * 32
    assert transport.credentials({"PARTSBOND_OPEN_ID": "o", "PARTSBOND_API_TOKEN": ready}) == ("o", ready)
    for wrong in ({}, {"PARTSBOND_OPEN_ID": "o"}, {**LIVE, "PARTSBOND_API_TOKEN": ready}, {"PARTSBOND_OPEN_ID": "o", "PARTSBOND_API_TOKEN": "short"}):
        with pytest.raises(PartsBondError):
            transport.credentials(wrong)


def test_client_is_off_by_default_and_never_shows_a_secret():
    with pytest.raises(PartsBondError):
        transport.Client({k: v for k, v in LIVE.items() if k != "PARTSBOND_LIVE"})

    def broken(request):
        raise httpx.ConnectError(str(request.url))

    with pytest.raises(PartsBondError) as error:
        transport.Client(LIVE, httpx.MockTransport(broken)).get("vin", {"vin": sample.VIN})
    token = transport.credentials(LIVE)[1]
    assert token not in str(error.value) and "open-1" not in str(error.value) and error.value.__cause__ is None
    assert transport.redact(f"https://x/?token={token}&vin=1&open_id=abc") == "https://x/?token=[REDACTED]&vin=1&open_id=[REDACTED]"


def test_opaque_identifiers_are_sent_unchanged_and_redirects_are_refused():
    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, json=dict(code=1, data=[1]))

    transport.Client(LIVE, httpx.MockTransport(answer)).get("group", dict(mcid=sample.MCID, brandCode=sample.BRAND, vin=sample.VIN))
    assert seen[0].url.params["mcid"] == sample.MCID and seen[0].url.scheme == "https" and len(seen) == 1
    elsewhere = httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "http://127.0.0.1"}))
    with pytest.raises(PartsBondError):
        transport.Client(LIVE, elsewhere).get("vin", {"vin": sample.VIN})


def test_only_documented_methods_and_parameters():
    for method, params in (("p__path", {}), ("vin", {}), ("vin", {"vin": "1", "p__method": "x"})):
        with pytest.raises(PartsBondError):
            transport.request_params(method, params)


@pytest.mark.parametrize("raw, code", [(b"<html>", None), (b"[]", None), (b'{"code":true,"data":[1]}', None), (b'{"code":400}', 400),
                                       (b'{"code":1,"data":[]}', 0), (b'{"code":4,"data":{"a":1}}', 4)])
def test_http_200_is_not_a_success(raw, code):
    with pytest.raises(transport.Refused) as error:
        transport.validate(raw)
    assert error.value.code == code and error.value.stops_batch == (code in (None, 400, 401))


# cache and cost

def test_cache_key_covers_every_parameter_but_no_credentials():
    key = cache_key("part", NODE)
    assert all(cache_key("part", {**NODE, name: "other"}) != key for name in NODE)
    assert cache_key("part", NODE, integration="sdk") != key
    assert cache_key("part", dict(reversed(NODE.items()))) == key


def test_a_paid_answer_is_bought_once(tmp_path):
    store, client = Store(tmp_path), Fake(sample.vin_answer())
    assert store.fetch(client, "vin", {"vin": sample.VIN}, max_credits=80)[1] == 80
    assert store.fetch(None, "vin", {"vin": sample.VIN}, max_credits=0)[1] == 0
    assert len(client.calls) == 1 and [e["event"] for e in store.ledger()] == ["sent", "saved"]


def test_an_unanswered_request_is_never_repeated_by_itself(tmp_path):
    """The same mark stops a second process that asks at the same time."""
    store, client = Store(tmp_path), Fake(PartsBondError("timeout"), sample.vin_answer())
    for _ in range(2):
        with pytest.raises(PartsBondError):
            store.fetch(client, "vin", {"vin": sample.VIN}, max_credits=80)
    assert len(client.calls) == 1


def test_budget_and_unknown_tariffs_stop_before_sending(tmp_path):
    store, client = Store(tmp_path), Fake()
    requests = [("part", {**NODE, "mid": f"N{i}"}) for i in range(3)]
    for limits in (dict(max_calls=2, max_credits=9), dict(max_calls=9, max_credits=2)):
        with pytest.raises(PartsBondError):
            run_batch(store, client, requests, **limits)
    with pytest.raises(PartsBondError):
        run_batch(store, client, [("oem_replace", dict(pid="1", brandCode="x"))], max_calls=9, max_credits=999)
    assert not client.calls and estimate(store, requests)["credits"] == 3


def test_batch_stops_on_balance_and_continues_from_the_first_missing(tmp_path):
    store = Store(tmp_path)
    requests = [("part", {**NODE, "mid": f"N{i}"}) for i in range(4)]
    answer = dict(code=1, data=dict(mid="x"))
    first = Fake(answer, dict(code=0), dict(code=400))
    with pytest.raises(transport.Refused):
        run_batch(store, first, requests, max_calls=4, max_credits=4)
    assert len(first.calls) == 3
    second = Fake(dict(code=0), answer, answer)
    result = run_batch(store, second, requests, max_calls=4, max_credits=4)
    assert result == dict(calls=2, credits_by_tariff=2, refused=[dict(method="part", code=0)])


def test_a_damaged_file_is_noticed(tmp_path):
    store = Store(tmp_path)
    archive.import_package(store, sample.package())
    path = next((tmp_path / "raw" / "vehicle").iterdir())
    path.write_text(path.read_text("utf-8").replace("DEM20", "DEM21"), "utf-8")
    with pytest.raises(PartsBondError):
        store.get("vin", {"vin": sample.VIN})


# import

def test_import_is_complete_and_idempotent(tmp_path):
    store = Store(tmp_path)
    first, second = (archive.import_package(store, sample.package()) for _ in range(2))
    assert (first["saved"], first["structures"], first["parts"], first["not_loaded"]) == (9, 4, 3, 1)
    assert (second["saved"], second["already_saved"]) == (0, 9)


def test_import_rejects_a_foreign_or_unknown_file(tmp_path):
    files = sample.package()
    files["responses/" + "0" * 64 + ".json"] = b'{"code":1,"data":[1]}'
    with pytest.raises(PartsBondError):
        archive.import_package(Store(tmp_path / "a"), files)
    files = sample.package()
    name = "responses/" + hashlib.sha256(b"part:3:35:N1").hexdigest() + ".json"
    files[name] = files[name].replace(b'"mid": "N1"', b'"mid": "N7"')
    with pytest.raises(PartsBondError):
        archive.import_package(Store(tmp_path / "b"), files)


# vehicle

def test_vehicle_facts_keep_the_original_and_invent_nothing():
    car = vehicle.normalize(sample.vin_answer(), options=sample.OPTIONS)
    facts = {f["key"]: f for f in car["facts"]}
    assert (facts["fuel"]["value"], facts["fuel"]["raw"]) == ("Бензин", "gasoline")
    assert facts["transmission"]["value"] == "Автомат" and facts["drive"]["value"] == "Повний" and facts["seats"]["value"] == "7"
    assert facts["produced"]["value"] == "15 тиждень 2016 року"
    assert not {"power", "transmission_code", "trim"} & set(facts)
    assert "SERIAL-1" not in json.dumps(car["facts"]) and "SERIAL-1" in {p["value"] for p in car["private"]}
    assert car["equipment"]["Кузов"][0]["present"] is False and car["equipment_service"] == 1


# tree

def test_child_request_is_built_from_the_parent():
    row = sample.STRUCTURE["structure:3:root"][0]
    request = tree.child_request(row, mcid=sample.MCID, brand=sample.BRAND, vin=sample.VIN)
    assert request["p_name"] == "lighting" and request["full_condition_path"] == "35" and request["mcid"] == sample.MCID


@pytest.mark.parametrize("change", [dict(level=1), dict(level="2"), dict(level=99), dict(has_child=2), dict(colorvalue=5), dict(num="8")])
def test_a_tree_that_cannot_be_trusted_is_refused(change):
    rows = [{**sample.STRUCTURE["structure:3:35:1:35"][0], **change}]
    root = sample.STRUCTURE["structure:3:root"]
    with pytest.raises(PartsBondError):
        tree.normalize(sample.GROUPS, [("group:3", root), (tree.node_key(root[0]), rows)])


def test_repeated_nodes_are_refused():
    root = sample.STRUCTURE["structure:3:root"]
    with pytest.raises(PartsBondError):
        tree.normalize(sample.GROUPS, [("group:3", root + root)])


def test_a_missing_branch_is_not_reported_as_complete(tmp_path):
    stats = sample.built(tmp_path)["stats"]["tree"]
    assert (stats["groups"], stats["leaves"], stats["loaded"], stats["not_loaded"], stats["complete"]) == (2, 4, 3, 1, False)
    store = Store(tmp_path / "roots")
    store.put("vin", {"vin": sample.VIN}, sample.package()["VIN.json"], origin="test")
    store.put("group", dict(mcid=sample.MCID, brandCode=sample.BRAND, vin=sample.VIN), json.dumps(dict(code=1, data=sample.GROUPS)).encode(), origin="test")
    partial = catalogue.build(store, vin=sample.VIN, rules=Rules(sample.NAMES), evidence=Evidence())["stats"]["tree"]
    assert partial["unexpanded"] == 2 and partial["complete"] is False


# parts

def test_oem_keeps_the_original_and_its_suffix(tmp_path):
    rows = {r["oem_raw"]: r for r in sample.built(tmp_path)["rows"]}
    assert rows["900 1001"]["oem"] == "9001001" and rows["9001004-A"]["oem"] == "9001004-A"
    assert rows["9001004-A"]["quantity"] is None and rows["9001003"]["quantity"] == 6


@pytest.mark.parametrize("label, node, expected", [
    ("Headlight,  Left", "Headlight LED,  L.H.D", ("left", "unknown")), ("cover", "Air supply, L.H.D $ , R.H.D", ("unknown", "unknown")),
    ("pad", "front brake 18", ("unknown", "front")), ("lock,  Right rear", "Front door", ("right", "rear")),
    ("strip,  Left,  right", "node", ("unknown", "unknown"))])
def test_side_and_position_are_read_never_guessed(label, node, expected):
    row = parts.occurrence(dict(key="k", name=node), sample.part("1", "1", label), 0)
    assert (row["side"], row["position"]) == expected


def test_hotspots_scale_and_link_only_inside_their_node():
    key = "part:3:35:N1"
    _, picture = parts.normalize_node(dict(key="k", name="n", mid="N1"), sample.node_answer(key, sample.NODES[key]))
    first, label, edge = picture["hotspots"]  # the fourth one is outside the picture
    assert (first["x"], first["y"], first["w"], first["h"], first["linked"]) == (.1, .1, .02, .04, True)
    assert label["linked"] is False and edge["x"] + edge["w"] == pytest.approx(1)


# applicability

FACTS = dict(codes={"JB05", "VP02"}, chassis=1500, factory="21", interior="RA20", colour="707")


@pytest.mark.parametrize("remark, met", [
    ("Variant code: JB05", True), ("Variant code: TJ01 and (VP01 or VP02)", False), ("Variant code: JB05 and (VP01 or VP02)", True),
    ("Variant code: __import__('os')", None), ("CH 1000-2000", True), ("CH -1499", False), ("CH 1501-", False), ("CH 1-, FC 22", False),
    ("Interior code: RXXX", True), ("Interior code: RB20", False), ("Colour code: 614, 707", True)])
def test_conditions_are_checked_against_the_vin(remark, met):
    assert conditions.evaluate(remark + ".", FACTS) == [(remark, met)]


def test_a_provider_mark_is_not_fitment(tmp_path):
    rows = {r["oem"]: r for r in sample.built(tmp_path)["rows"]}
    assert rows["9001001"]["applicability"] == "condition_matched"
    assert rows["9001011"]["marked"] and rows["9001011"]["applicability"] == "conflict"  # another chassis range
    assert rows["9002001"]["marked"] and rows["9002001"]["applicability"] == "conflict"  # halogen node, the car has LED lights
    assert rows["9003001"]["applicability"] == "marked" and rows["9001004-A"]["applicability"] == "not_marked"


# mapping and plan

def test_mapping_uses_the_current_master_and_creates_nothing(tmp_path):
    rows = {r["oem"]: r["mapping"] for r in sample.built(tmp_path)["rows"]}
    assert rows["9001002"]["status"] == "confirmed" and rows["9001002"]["sources"] == ["oracle"]
    assert rows["9001001"]["status"] == "candidate"  # the name alone
    assert rows["9001003"]["status"] == "excluded_from_sale" and rows["9001003"]["part_class"] == "fastener"
    assert rows["9003003"]["status"] == "unresolved" and rows["9003003"]["type_id"] is None and rows["9003003"]["proposed"]
    with pytest.raises(PartsBondError):
        Rules("x~~Такого типу в Master немає\n")


def test_sources_that_disagree_are_never_confirmed():
    rules, evidence = Rules(sample.NAMES), Evidence()
    for name in ("Двері кузова", "Замок дверей"):
        evidence.add_type("1", rules.by_name[name], "used_offer")
    assert map_occurrence(dict(oem="1", base="unknown"), "", evidence, rules)["status"] == "candidate"


def test_plan_counts_places_not_catalogue_rows(tmp_path):
    plan = sample.built(tmp_path)["plan"]
    doors = [p for p in plan if p["name"] == "Двері кузова"]
    assert len(doors) == 1 and doors[0]["oem"] == ["9003001", "9003009"] and doors[0]["alternatives"] == 1
    lamps = [p for p in plan if p["name"] == "Основна фара"]
    assert sorted((p["side"], tuple(p["oem"])) for p in lamps) == [("left", ("9001001",)), ("right", ("9001002",))]
    assert not any("9001003" in p["oem"] for p in plan)


def test_plan_shows_saved_market_references_only_where_they_exist(tmp_path):
    data = sample.built(tmp_path)
    data["node_ids"] = {key: f"n{i}" for i, key in enumerate(data["tree"]["order"])}
    assert service.plan_view(data)["priced"] == 0 and service.plan_view(data, priced=True)["items"] == []
    chosen = data["plan"][0]
    chosen["reference"] = dict(status="limited", recommended="10.00", currency="USD")
    view = service.plan_view(data, priced=True)
    assert view["priced"] == view["total"] == 1 and view["items"][0]["id"] == chosen["id"] and view["items"][0]["reference"]["recommended"] == "10.00"
    assert service.plan_view(data)["total"] == len(data["plan"])


def test_comparison_keeps_the_denominators_apart(tmp_path):
    data = sample.built(tmp_path)
    lamp = Rules(sample.NAMES).by_name["Основна фара"]
    contract = dict(types=[dict(canonical_type_id=lamp, category="x", oem=[dict(code="9001002"), dict(code="777")], positions=[{}, {}]),
                           dict(canonical_type_id="t2", category="y", oem=[], positions=[])])
    result = compare(contract, data)
    assert result["a"]["positions"] == 3 and result["overlap"]["oem_in_both"] == 1 and result["overlap"]["only_current"] == 1
    assert result["c"]["oem"] == result["b"]["oem"] + 1 and result["b"]["oem_all"] > result["b"]["oem_catalogue"] > result["b"]["oem"]


# media and provider switch

def test_only_transparent_margins_are_cut():
    data = sample.render()
    info = media.inspect(media.trimmed(data))
    assert (info["width"], info["height"], info["transparent"]) == (100, 60, True) and media.inspect(data)["width"] == 200
    with pytest.raises(PartsBondError):
        media.inspect(b"<svg/>")


@pytest.mark.parametrize("url, address", [("http://bigfiles.007vin.com/a", "8.8.8.8"), ("https://evil.test/a", "8.8.8.8"),
                                          ("https://bigfiles.007vin.com:8443/a", "8.8.8.8"), ("https://bigfiles.007vin.com@evil.test/a", "8.8.8.8"),
                                          ("https://bigfiles.007vin.com/a", "127.0.0.1"), ("https://bigfiles.007vin.com/a", "10.0.0.5")])
def test_image_addresses_cannot_reach_the_internal_network(url, address):
    with pytest.raises(PartsBondError):
        media.check_url(url, lambda *a, **k: [(0, 0, 0, "", (address, 443))])


def test_plan_parts_stays_the_default_and_nothing_falls_back(tmp_path):
    env = {"WAREHOUSE_PARTSBOND_DIR": str(tmp_path), "WAREHOUSE_PARTSBOND_ACCOUNTS": "a1, a2"}
    assert service.provider({}) == "plan_parts" and service.folder("a1", env) is None
    env["WAREHOUSE_VEHICLE_DATA_PROVIDER"] = "partsbond_cache"
    assert service.folder("a2", env) == tmp_path and service.folder("a3", env) is None
    env["WAREHOUSE_VEHICLE_DATA_PROVIDER"] = "typo"
    assert service.folder("a1", env) is None
    with pytest.raises(PartsBondError):
        service.provider(env)


def test_a_catalogue_belongs_to_one_vin(tmp_path):
    sample.built(tmp_path)
    assert service.load(tmp_path, sample.VIN)["vehicle"]["vin"] == sample.VIN
    other = "ZZZDEM0PK2G100002"
    assert all(service.load(tmp_path, vin) is None for vin in (other, "../../x", None, ""))
    service.catalogue_path(tmp_path, other).write_bytes(service.catalogue_path(tmp_path, sample.VIN).read_bytes())
    assert service.load(tmp_path, other) is None


def test_building_twice_gives_the_same_result(tmp_path):
    first = copy.deepcopy(sample.built(tmp_path))
    saved = service.catalogue_path(tmp_path, sample.VIN).read_bytes()
    assert sample.built(tmp_path) == first and service.catalogue_path(tmp_path, sample.VIN).read_bytes() == saved
