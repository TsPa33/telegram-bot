"""Review-bucket cards move to their section by one universal mapping, and nothing else changes."""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import Category, DismantlingItem, Operation, Part
from app.services import catalogue_articles, catalogue_categories


def test_source_root_names_map_to_sections_for_any_make():
    f = catalogue_categories.section_for
    assert f('Тормозная система') == 'Гальмівна система'
    assert f('Автоматическая коробка передач') == 'Трансмісія та привід'
    assert f('Головна передача') == 'Трансмісія та привід'
    assert f('Смазывание') == 'Двигун та його системи'
    assert f('Подвеска колеса') == 'Підвіска та ходова частина'
    assert f('Кондиционер') == 'Кліматична система'
    assert f('Гальмівна система') == 'Гальмівна система'
    assert f('Невідома група', 'Невідома деталь') is None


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


def test_only_review_cards_move_and_user_data_is_kept(stocked):
    vehicle, ids = stocked
    account = vehicle['account_id']
    with Session(engine()) as db:
        review = Category(account_id=account, source='t', external_key='category:review', name='Потребує уточнення', kind='category')
        brake = Category(account_id=account, source='t', external_key='category:brake', name='Гальмівна система', kind='category')
        db.add_all([review, brake])
        db.flush()
        discs = Category(account_id=account, source='t', external_key='sub:discs', name='Дискові гальма', kind='subcategory', parent_id=brake.id)
        db.add(discs)
        rows = {r.id: r for r in db.scalars(select(DismantlingItem).where(DismantlingItem.id.in_(ids)))}
        first, second, third = (db.get(Part, rows[i].part_id) for i in ids)
        for part, row in ((first, rows[ids[0]]), (second, rows[ids[1]])):
            row.category_name, row.subcategory_name = 'Тормозная система', ('Дискові гальма' if part is first else 'Потребує уточнення')
            part.category_id, part.subcategory_id = review.id, None
        third.category_id = brake.id  # already filed by the user: must stay
        first.selling_price, first.quantity = 555, 1
        db.commit()
        ids_parts = (first.id, second.id, third.id, brake.id, discs.id)
    assert catalogue_articles.backfill_vehicle(engine(), account, vehicle['id']) >= 0
    with Session(engine()) as db:
        first, second, third = (db.get(Part, i) for i in ids_parts[:3])
        assert first.category_id == ids_parts[3] and first.subcategory_id == ids_parts[4]
        assert second.category_id == ids_parts[3] and second.subcategory_id is None
        assert third.category_id == ids_parts[3]
        assert float(first.selling_price) == 555 and first.quantity == 1
        moves = db.scalars(select(Operation).where(Operation.part_id == first.id, Operation.type == 'part_update')).all()
        assert any('automatic_category' in str(op.after) for op in moves)
    with Session(engine()) as db:
        from app.models import Vehicle
        vehicle_row = db.get(Vehicle, vehicle['id'])
        assert catalogue_categories.refile_vehicle(db, vehicle_row) == 0
