"""Price references must honour a side stated by the offer, without guessing a missing one."""
from types import SimpleNamespace

from app.services.plan_source_references import _same_position


def row(name, position=''):
    return SimpleNamespace(name=name, position=position)


def offer(title, **placement):
    return {'properties': {'part_name': title}, 'placement': placement}


def test_offer_naming_the_same_side_is_accepted_when_the_type_name_has_no_side():
    product = {'name_uk': 'Гальмівний диск'}
    assert _same_position(row('Гальмівний диск', 'передній'), product, offer('Диск гальмівний передній Volvo XC90'))


def test_offer_naming_another_side_is_rejected():
    product = {'name_uk': 'Гальмівний диск'}
    assert not _same_position(row('Гальмівний диск', 'передній'), product, offer('Диск гальмівний задній Volvo XC90'))


def test_missing_side_on_both_offer_and_type_still_fails():
    product = {'name_uk': 'Гальмівний диск'}
    assert not _same_position(row('Гальмівний диск', 'передній'), product, offer('Диск гальмівний Volvo XC90'))


def test_type_name_side_still_counts_and_sideless_rows_pass():
    assert _same_position(row('Супорт', 'лівий'), {'name_uk': 'Супорт лівий'}, offer('Супорт Volvo'))
    assert _same_position(row('Стартер'), {'name_uk': 'Стартер'}, offer('Стартер Volvo XC90'))


def test_declared_side_of_the_source_row_is_used():
    product = {'name_uk': 'Амортизатор'}
    assert _same_position(row('Амортизатор', 'задній'), product, offer('Амортизатор Volvo', position='rear'))
    assert not _same_position(row('Амортизатор', 'задній'), product, offer('Амортизатор Volvo', position='front'))


def test_shared_code_needs_the_stock_relevance_proof(monkeypatch):
    from app.services import plan_source_references as module

    vehicle = SimpleNamespace(manufacturer='Volvo', model='XC90 II', generation='II', year=2016,
                              engine=None, fuel_type=None, transmission=None)
    candidate = {'properties': {'part_name': 'Датчик', 'condition': 'б/у'}}
    seen = {}

    def relevance(part, ctx, source):
        seen['part'], seen['ctx'] = part, ctx
        return seen['answer']

    monkeypatch.setattr(module.price_guidance, 'exact_oem_relevance', relevance)
    seen['answer'] = ([], None)
    assert module._function_proven(vehicle, row('Датчик температури'), candidate)
    assert seen['part'].name == 'Датчик температури'
    assert seen['ctx']['values']['model'] == 'XC90 II'
    seen['answer'] = (['Не уточнено engine'], None)
    assert not module._function_proven(vehicle, row('Датчик температури'), candidate)
    seen['answer'] = (None, 'function_conflict')
    assert not module._function_proven(vehicle, row('Датчик температури'), candidate)


def test_shared_code_proof_runs_the_real_relevance_rules_without_errors():
    """The context given to the stock-card rules must carry every key they read."""
    from app.services import plan_source_references as module

    vehicle = SimpleNamespace(manufacturer='Volvo', model='XC90 II', generation='II', year=2016,
                              engine=None, fuel_type=None, transmission=None)
    candidate = {'properties': {'part_name': 'Датчик температури', 'condition': 'б/у'}, 'manufacturer': 'Volvo',
                 'model': 'XC90 II', 'raw': {}, 'placement': {}}
    assert module._function_proven(vehicle, row('Датчик температури'), candidate) in (True, False)
    other = dict(candidate, manufacturer='BMW')
    assert module._function_proven(vehicle, row('Датчик температури'), other) is False
