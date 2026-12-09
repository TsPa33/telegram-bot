"""CP-01.7 OEM First: catalogue-name mapping, registry decisions, engine integration (pure, no database)."""
from app.recognition.catalogue_index import CatalogueIndex
from app.recognition.catalogue_names import CatalogueNames, split_name
from app.recognition.engine import RecognitionEngine, Sources
from app.recognition.knowledge import Knowledge
from app.recognition import equivalents
from app.recognition.registry import Evidence, OemRegistry, RegistryEntry, decide


def entry(key, *ev):
    return decide(RegistryEntry(key=key, scope=key.split(":")[0], code=key.split(":")[1], evidence=list(ev)))


def offer(title, oem="", make="VOLVO", **kw):
    return dict(source="test", article=kw.pop("article", "t1"), catalogue="volvo-xc90-16-", title=title, oem=oem, manufacturer=make,
                model="XC90", paths=[], **kw)


def test_split_catalogue_name_keeps_the_current_number():
    assert split_name("Fuel Rail - Volvo (31478556)") == ("Fuel Rail", "Volvo", "31478556")
    assert split_name("Fan &amp; Motor - Audi (4H0-959-455-AD)") == ("Fan & Motor", "Audi", "4H0-959-455-AD")
    assert split_name("Isolation") == ("Isolation", None, None)


def test_catalogue_names_are_head_final_and_generic_names_decide_nothing():
    n = CatalogueNames()
    assert n.map("Fuel Rail - Volvo (31478556)")["target"] == "Паливна рампа"
    assert n.map("Switch - Volvo (30644667)")["status"] == "generic"
    assert n.map("Something Unknown")["status"] == "unknown"
    assert n.map("Seat Lumbar Support Cushion - Volvo (1)")["status"] == "no_master_type"
    # a modifier never decides: "Door" alone is not in the table, so "Hinge R Front Door" is not a door
    assert n.map("Hinge R Front Door - Acura (1)")["target"] != "Двері кузова"


def test_registry_status_from_evidence():
    one = entry("VOLVO:31432775", Evidence(source="aleto_card", ref="676785", name="Fuel Rail", type_name="Паливна рампа"))
    assert one.status == "CATALOGUE" and one.type_name == "Паливна рампа"
    two = entry("VOLVO:31432775", Evidence(source="aleto_card", ref="1", type_name="Паливна рампа"),
                Evidence(source="oracle_tecdoc", ref="2", type_name="Паливна рампа"))
    assert two.status == "CONFIRMED"
    clash = entry("VOLVO:1", Evidence(source="aleto_card", ref="1", type_name="Стартер"), Evidence(source="oracle_tecdoc", ref="2", type_name="Генератор"))
    assert clash.status == "CONFLICT" and clash.type_name is None
    named = entry("VOLVO:2", Evidence(source="aleto_card", ref="1", name="Switch"))
    assert named.status == "CANDIDATE"
    human = entry("VOLVO:3", Evidence(source="aleto_card", ref="1", type_name="Стартер"), Evidence(source="human", ref="d1", type_name=None))
    assert human.status == "REJECTED"


def test_oem_first_decides_silent_titles_and_flags_contradictions():
    reg = OemRegistry([entry("VOLVO:36010011", Evidence(source="aleto_card", ref="657755", name="Caliper Support",
                                                         type_name="Кронштейн гальмівного супорта"))])
    eng = RecognitionEngine(Sources(registry=reg))
    silent = eng.recognise_offer(offer("Деталь задня ліва Volvo XC90 16-26 Б/В", "36010011"))
    assert silent["type"]["status"] == "HIGH_CONFIDENCE" and silent["type"]["name"] == "Кронштейн гальмівного супорта"
    assert silent["type"]["basis"].startswith("oem_registry:")
    assert silent["oem"]["status"] == "VERIFIED"
    wrong = eng.recognise_offer(offer("Стартер Volvo XC90 16-22 T6 Б/В", "36010011"))
    assert wrong["type"]["status"] == "CONFLICT"
    base = RecognitionEngine(Sources())
    assert base.recognise_offer(offer("Деталь задня ліва Volvo XC90 16-26 Б/В", "36010011"))["type"]["status"] == "UNRESOLVED"
    agree = eng.recognise_offer(offer("Скоба супорта задня ліва Volvo XC90 16-26 Б/В", "36010011"))
    assert agree["type"]["status"] == "VERIFIED"


def test_agreeing_title_and_registry_give_verified():
    reg = OemRegistry([entry("VOLVO:31480124", Evidence(source="aleto_card", ref="1", name="Starter", type_name="Стартер"))])
    r = RecognitionEngine(Sources(registry=reg)).recognise_offer(offer("Стартер Volvo XC60 18-21 T5, T6 Б/В", "31480124"))
    assert r["type"]["status"] == "VERIFIED"


def test_registry_conflict_blocks_an_automatic_answer():
    reg = OemRegistry([entry("VOLVO:31480124", Evidence(source="aleto_card", ref="1", type_name="Стартер"),
                             Evidence(source="oracle_tecdoc", ref="2", type_name="Генератор"))])
    r = RecognitionEngine(Sources(registry=reg)).recognise_offer(offer("Стартер Volvo XC60 18-21 T5, T6 Б/В", "31480124"))
    assert r["type"]["status"] == "CONFLICT"


def test_registry_number_of_another_make_format_is_verified_by_the_catalogue_link():
    reg = OemRegistry([entry("VOLVO:C47619103", Evidence(source="oracle_tecdoc", ref="x", name="Adjust Motor"))])
    r = RecognitionEngine(Sources(registry=reg)).recognise_offer(offer("Мотор сидіння Volvo XC90 Б/В", "C47619-103"))
    assert r["oem"]["status"] == "VERIFIED"           # the catalogue link decides, not the number format
    plain = RecognitionEngine(Sources()).recognise_offer(offer("Мотор сидіння Volvo XC90 Б/В", "C47619-103"))
    assert plain["oem"]["status"] == "CONFLICT"


def test_compatibility_is_not_verified_without_the_target_modification():
    idx = CatalogueIndex()
    idx.oracle["VOLVO:31480124"]["cars"].add(107555)
    idx.sources.append("oracle-graph:107555")
    eng = RecognitionEngine(Sources(catalogue=idx))
    no_target = eng.recognise_offer(offer("Стартер Volvo XC90 Б/В", "31480124"))
    assert no_target["compatibility"]["status"] == "CANDIDATE"
    hit = eng.recognise_offer(offer("Стартер Volvo XC90 Б/В", "31480124", modification_id=107555))
    assert hit["compatibility"]["status"] == "VERIFIED"
    miss = eng.recognise_offer(offer("Стартер Volvo XC90 Б/В", "31480124", modification_id=1))
    assert miss["compatibility"]["status"] == "CONFLICT"


def test_disabled_rules_and_phrase_decisions_change_behaviour_and_the_version_key():
    title = "Стартер Volvo XC60 18-21 T5, T6 Б/В"
    on = RecognitionEngine(Sources()).recognise_offer(offer(title))
    rules = {c["rule"] for c in on["type"]["candidates"]} | {c["source"] for c in on["type"]["candidates"]}
    off_eng = RecognitionEngine(Sources(knowledge=Knowledge(disabled_rules=frozenset(rules))))
    off = off_eng.recognise_offer(offer(title))
    assert off["type"]["status"] == "UNRESOLVED" and off["version_key"] != on["version_key"]
    from app.recognition.normalize import phrase_key
    kn = Knowledge(decisions={"phrase:" + phrase_key(title): dict(id="d1", verdict="confirmed", type_name="Генератор")})
    fixed = RecognitionEngine(Sources(knowledge=kn)).recognise_offer(offer(title))
    assert fixed["type"]["status"] == "VERIFIED" and fixed["type"]["name"] == "Генератор"


def test_source_versions_are_part_of_the_version_key():
    a = RecognitionEngine(Sources(registry=OemRegistry([])))
    b = RecognitionEngine(Sources(registry=OemRegistry([entry("VOLVO:1", Evidence(source="aleto_card", ref="1", type_name="Стартер"))])))
    assert a.version_key != b.version_key and a.versions["sources"]["registry"] != b.versions["sources"]["registry"]


def test_collective_fingerprint_handles_listings_without_a_decision():
    from app.recognition.collective import CollectiveIndex
    idx = CollectiveIndex()
    idx.add("VOLVO:1", source="aleto", article="1", phrase="a", type_name=None, side="unknown")
    idx.add("VOLVO:1", source="aleto", article="2", phrase="b", type_name="Стартер", side="left")
    assert len(idx.fingerprint()) == 16


CARD = """<div class="textblock">Рейка паливна Volvo XC60 31432775<br />Артикул: 676785<br />
Назва в каталозі: Fuel Rail - Volvo (31478556) <br />Опис в каталозі запчастин Volvo XC60: S90. XC90.<br />
<script>{"@type": "PropertyValue", "name": "Оригінальний номер", "value": "31432775" },
{"@type": "PropertyValue", "name": "Група", "value": "Паливна система" }</script>
<h3>Сумісність</h3><table><thead><tr><th>Рік</th></tr></thead><tr><td>2021</td><td>Volvo</td><td>S60</td><td>T8</td><td>2.0L L4</td></tr>
<tr><td>2019</td><td>Volvo</td><td>XC90</td><td>T6</td><td>2.0L L4</td></tr></table>"""


def test_aleto_card_gives_name_replacement_and_listed_applications():
    from app.recognition import aleto_card
    card = aleto_card.parse(CARD)
    assert card["catalog_name"] == "Fuel Rail" and card["catalog_number"] == "31478556" and card["group"] == "Паливна система"
    assert card["original_numbers"] == ["31432775"] and len(card["applications"]) == 2
    ev, repl, apps = aleto_card.evidence("676785", card, "31432775", names=CatalogueNames())
    assert ev.type_name == "Паливна рампа" and ev.replacement == "31478556"
    assert repl[0]["code"] == "31478556" and repl[0]["relation"] == "catalogue_shows_number"
    assert apps[0]["models"] == ["S60", "XC90"] and "not a verified fitment" in apps[0]["note"]


def test_registry_builder_scopes_numbers_and_rejects_aftermarket_articles():
    from app.recognition import oem_first
    offers = [dict(article="1", oem="31432775", manufacturer="VOLVO"), dict(article="2", oem="31432775", manufacturer="VOLVO"),
              dict(article="3", oem="0986494000", manufacturer="VOLVO")]
    entries, nums = oem_first.build(offers)
    by = {e.key: e for e in entries}
    assert nums["VOLVO:31432775"]["listings"] == 2 and by["VOLVO:31432775"].status == "UNRESOLVED"
    assert by["VOLVO:0986494000"].status == "REJECTED"


# ------------------------------------------------------------------------------------------------------------ 2.1.1
def test_compound_names_do_not_take_the_single_head_word():
    n = CatalogueNames()
    assert n.map("Lift Gate Bumper - Volkswagen (8X0-827-499)")["target"] != "Бампер"
    assert n.map("Front Bumper Cover - Acura (1)")["target"] == "Облицювання бампера"     # multi-word phrase still decides
    assert n.map("Caliper - Audi (1)")["target"] == "Гальмівний супорт"
    assert n.map("Rear Caliper - Audi (1)")["target"] == "Гальмівний супорт"             # position words are neutral


def test_reliable_catalogue_function_blocks_a_contradicting_title_type():
    ev = Evidence(source="aleto_card", ref="366063", name="Parking Brake Control", function="∅Важіль стоянкового гальма")
    reg = OemRegistry([entry("HONDA:47105TX6A82ZB", ev)])
    eng = RecognitionEngine(Sources(registry=reg))
    r = eng.recognise_offer(offer("Важіль стоянкового гальма Acura ILX 13-15 дорест Б/В", "47105TX6A82ZB", make="ACURA"))
    base = RecognitionEngine(Sources()).recognise_offer(offer("Важіль стоянкового гальма Acura ILX 13-15 дорест Б/В", "47105TX6A82ZB",
                                                              make="ACURA"))
    if base["type"]["status"] in ("VERIFIED", "HIGH_CONFIDENCE"):
        assert r["type"]["status"] == "CONFLICT" and r["type"]["registry_function"] == "∅Важіль стоянкового гальма"


def test_generic_or_contested_catalogue_names_block_nothing():
    reg = OemRegistry([entry("VOLVO:31480124", Evidence(source="aleto_card", ref="1", name="Switch")),
                       entry("VOLVO:31480125", Evidence(source="a", ref="1", function="∅X"), Evidence(source="b", ref="2", function="∅Y"))])
    eng = RecognitionEngine(Sources(registry=reg))
    for code in ("31480124", "31480125"):
        r = eng.recognise_offer(offer("Стартер Volvo XC60 18-21 T5, T6 Б/В", code))
        assert r["type"]["status"] in ("VERIFIED", "HIGH_CONFIDENCE")


# ------------------------------------------------------------------------------------------------------------ 2.1.2
import pytest  # noqa: E402

from app.recognition import families  # noqa: E402


def test_family_relates_members_but_never_makes_them_one_part():
    rel = families.relate("Маточина колеса", "Підшипник маточини")
    assert rel["family"] == "wheel_end" and rel["winner"] == "Маточина колеса"          # component never replaces assembly
    rel = families.relate("Насос охолоджувальної рідини", "Додатковий водяний насос")
    assert rel["winner"] == "Додатковий водяний насос"                                   # prefer=catalogue between parts
    rel = families.relate("Насос охолоджувальної рідини", "Комплект водяного насоса та ременя ГРМ")
    assert rel["winner"] == "Насос охолоджувальної рідини"                               # a kit never replaces the part
    assert families.relate("Масляний фільтр", "Корпус масляного фільтра") is None           # different families stay a conflict
    assert families.relate("Щітка склоочисника", "Важіль склоочисника") is None


def test_family_member_from_the_catalogue_is_high_confidence_never_verified():
    reg = OemRegistry([entry("VAG:7P0598611", Evidence(source="oracle_tecdoc", ref="3 suppliers", type_name="Підшипник маточини",
                                                       function="Підшипник маточини", support=3))])
    r = RecognitionEngine(Sources(registry=reg)).recognise_offer(offer("Маточина задня ліва VW Touareg Б/В", "7P0598611", make="AUDI"))
    assert r["type"]["status"] == "HIGH_CONFIDENCE" and r["type"]["name"] == "Маточина колеса" and r["type"]["family"]["family"] == "wheel_end"
    reg2 = OemRegistry([entry("VAG:1", Evidence(source="oracle_tecdoc", ref="x", type_name="Корпус масляного фільтра",
                                                function="Корпус масляного фільтра"))])
    r2 = RecognitionEngine(Sources(registry=reg2)).recognise_offer(offer("Фільтр масляний VW Б/В", "1", make="AUDI"))
    if r2["type"].get("name") or r2["type"]["status"] == "CONFLICT":
        assert r2["type"]["status"] != "VERIFIED"


@pytest.mark.parametrize("title,expected", [
    ("Підсилювач антени Audi Q3 8U 15-18 двері багажника Б/В", "Підсилювач антени"),
    ("Антена плавець Volvo XC60 18-24 Б/В", "Антена"),
    ("Кришка блока запобіжників підкапотна Volkswagen ID.4 21-26 Б/В", "Кришка блока запобіжників"),
    ("Корпус блока запобіжників підкапотний VW Golf 15-17 Новий оригінал", "Корпус блока запобіжників"),
    ("Обшивка спинки водійського сидіння Volvo XC60 шкіра чорна Б/В", "Оббивка сидіння"),
    ("Датчик нахилу кузова задній правий Volvo V90 17-25 Новий аналог", "Датчик рівня підвіски"),
    ("Ущільнювач скла внутрішній задній лівий Volvo XC40 19-26 Б/В", "Ущільнювач скла дверей"),
    ("Блок реле Audi A5 F5 17-25 Б/В", "Блок реле"),
    ("Лючок бензобака Audi A6 C8 19-25 Б/В", "Лючок паливного бака"),
    ("Насос для виявлення витоків парів палива Audi A6 C7 12-18 Б/В", "Насос діагностики витоку паливних парів"),
    ("Трубка охолодження АКПП Audi Q3 8U 15-18 обратка Б/В", "Шланг радіатора КПП"),
])
def test_2_1_2_separations(title, expected):
    r = RecognitionEngine(Sources()).recognise_offer(offer(title, make="AUDI"))
    assert r["type"]["status"] in ("VERIFIED", "HIGH_CONFIDENCE") and equivalents.canonical(r["type"]["name"]) == equivalents.canonical(expected)


@pytest.mark.parametrize("title", ["Керування фарами Audi A3 22-26 під задні птф Б/В", "Дифузор кожух радіатора правий Acura RDX 19-25",
                                   "Патрубок клапана ЕГР Alfa Romeo Giulia 17-21 2.0T Б/В", "Консоль центральна підлокітник та підсклянники Audi Q7"])
def test_2_1_2_dependent_words_are_not_confirmed(title):
    r = RecognitionEngine(Sources()).recognise_offer(offer(title, make="AUDI"))
    assert r["type"]["status"] not in ("VERIFIED", "HIGH_CONFIDENCE")
