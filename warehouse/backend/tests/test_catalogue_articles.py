"""Catalogue articles reach stock cards from the OEM provenance, without overwriting user data."""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import DismantlingItem, Part
from app.services import catalogue_articles


@pytest.fixture
def stocked(logged):
    result = logged.post('/api/v1/vehicles', json={'manufacturer': 'Volvo', 'model': 'XC90', 'year': 2016, 'status': 'planned'})
    assert result.status_code == 201, result.text
    vehicle = result.json()
    path = '/api/v1/vehicles/' + vehicle['id'] + '/dismantling'
    assert logged.post(path + '/start').status_code == 200
    ids = [row['id'] for row in logged.get(path).json()['items']][:3]
    assert logged.post(path + '/actions', json={'ids': ids, 'action': 'dismantled'}).status_code == 200
    assert logged.post(path + '/actions', json={'ids': ids, 'action': 'receipt', 'quantity': 1}).status_code == 200
    return vehicle, ids


def provenance(row_id, article='ABC-1', brand='BOSCH'):
    return dict(source='carpot.catalogue', status='auto_selected_cross_reference', plan_item_id=row_id,
                oem_number='31316123', source_article=article, source_brand=brand, supplier_id=5,
                source_modification_id=107555, product_id=9, snapshot_sha='a' * 64)


def test_article_follows_oem_provenance_once_and_keeps_user_data(stocked):
    vehicle, ids = stocked
    with Session(engine()) as db:
        rows = {r.id: r for r in db.scalars(select(DismantlingItem).where(DismantlingItem.id.in_(ids)))}
        first, second, third = (db.get(Part, rows[i].part_id) for i in ids)
        first.oem_number, first.oem_provenance = '31316123', provenance(ids[0])
        second.oem_number, second.oem_provenance = '31316124', provenance(ids[1], 'XYZ-2', 'LEMFORDER')
        second.article_number, second.article_brand = 'MINE-1', 'MY BRAND'
        second.article_provenance = dict(source='manual', status='user_confirmed')
        third.oem_number, third.oem_provenance = '31316125', provenance('another-row', 'ZZZ-3', 'SKF')
        third.selling_price = 777
        db.commit()
        first_id, second_id, third_id = first.id, second.id, third.id
    assert catalogue_articles.backfill_vehicle(engine(), vehicle['account_id'], vehicle['id']) == 1
    with Session(engine()) as db:
        first, second, third = (db.get(Part, i) for i in (first_id, second_id, third_id))
        assert (first.article_number, first.article_brand) == ('ABC-1', 'BOSCH')
        assert first.article_provenance['status'] == catalogue_articles.STATUS
        assert first.article_provenance['physical_number_confirmed_by_user'] is False
        assert first.oem_number == '31316123'
        assert (second.article_number, second.article_brand) == ('MINE-1', 'MY BRAND')
        assert second.article_provenance['source'] == 'manual'
        assert not third.article_number and float(third.selling_price) == 777
    assert catalogue_articles.backfill_vehicle(engine(), vehicle['account_id'], vehicle['id']) == 0


def test_provenance_without_a_complete_article_is_ignored():
    assert catalogue_articles.article_from_provenance(None) is None
    assert catalogue_articles.article_from_provenance({'source': 'manual', 'source_article': 'A', 'source_brand': 'B'}) is None
    assert catalogue_articles.article_from_provenance({'source': 'carpot.catalogue', 'source_article': 'A'}) is None
    assert catalogue_articles.article_from_provenance({'source': 'carpot.catalogue', 'source_article': ' A ', 'source_brand': 'B'}) == ('A', 'B')
