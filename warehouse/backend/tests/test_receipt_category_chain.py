"""Receipt category resolution stays stable, so bulk intake never fails at 0%.

Runs against the dedicated PostgreSQL test database only; no provider requests.
"""
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import Category
from app.services import dismantling


@pytest.fixture
def xc90(logged):
    result = logged.post('/api/v1/vehicles', json={'manufacturer': 'Volvo', 'model': 'XC90', 'year': 2016, 'status': 'planned'})
    assert result.status_code == 201, result.text
    return result.json()


def path(vehicle):
    return '/api/v1/vehicles/' + vehicle['id'] + '/dismantling'


def chain(db, account, source, category_key, category, subcategory_key, subcategory, leaf_key, leaf_name, **kwargs):
    return dismantling.category_chain(db, account, source, category_key, category, subcategory_key,
                                      subcategory, leaf_key, leaf_name, **kwargs)


def test_name_reuse_does_not_flip_when_an_equal_name_appears(xc90):
    account = xc90['account_id']
    with Session(engine()) as db:
        local = Category(account_id=account, source='local.test', external_key='category:local', name='Двигун', kind='category')
        db.add(local)
        db.flush()
        root1, sub1, leaf1 = chain(db, account, 'carpot.catalogue.v1', 'oracle:d', 'Двигун', 'oracle:e', 'Охолодження',
                                   'oracle-receipt:1', 'Радіатор', reuse_root=True, reuse_sub=True)
        assert root1.id == local.id
        # Another source now has a category with the same name. The next receipt of
        # the same base keys must still use the stored category and subcategory.
        db.add(Category(account_id=account, source='imported.test', external_key='category:imported', name='Двигун', kind='category'))
        db.flush()
        root2, sub2, leaf2 = chain(db, account, 'carpot.catalogue.v1', 'oracle:d', 'Двигун', 'oracle:e', 'Охолодження',
                                   'oracle-receipt:2', 'Помпа', reuse_root=True, reuse_sub=True)
        assert (root2.id, sub2.id) == (root1.id, sub1.id)
        assert leaf2.id != leaf1.id
        db.commit()
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(Category).where(Category.name == 'Двигун')) == 2


def test_existing_part_node_keeps_its_stored_path(xc90):
    account = xc90['account_id']
    with Session(engine()) as db:
        root1, sub1, leaf1 = chain(db, account, 'local.test', 'k1', 'Кузов', 's1', 'Двері', 'part:1', 'Двері · ліва')
        root2, sub2, leaf2 = chain(db, account, 'local.test', 'k2', 'Салон', 's2', 'Сидіння', 'part:1', 'Двері · ліва')
        assert (root2.id, sub2.id, leaf2.id) == (root1.id, sub1.id, leaf1.id)
        db.commit()
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(Category)) == 3


def test_archived_category_still_blocks_intake(xc90):
    account = xc90['account_id']
    with Session(engine()) as db:
        root, sub, leaf = chain(db, account, 'local.test', 'k1', 'Кузов', 's1', 'Двері', 'part:1', 'Двері')
        root.archived = True
        db.flush()
        for leaf_key in ('part:1', 'part:2'):
            with pytest.raises(HTTPException) as caught:
                chain(db, account, 'local.test', 'k1', 'Кузов', 's1', 'Двері', leaf_key, 'Двері')
            assert caught.value.status_code == 409
        db.rollback()


def test_bulk_receipt_survives_part_node_filed_under_another_path(logged, xc90):
    assert logged.post(path(xc90) + '/start').status_code == 200
    rows = logged.get(path(xc90)).json()['items']
    assert len(rows) == 33
    target = rows[0]
    with Session(engine()) as db:
        root = Category(account_id=xc90['account_id'], source=target['source'], external_key='category:seed-root',
                        name='Інша категорія', kind='category')
        db.add(root)
        db.flush()
        sub = Category(account_id=xc90['account_id'], source=target['source'], external_key='subcategory:seed-root:seed-sub',
                       name='Інша підкатегорія', kind='subcategory', parent_id=root.id)
        db.add(sub)
        db.flush()
        db.add(Category(account_id=xc90['account_id'], source=target['source'], external_key='part:' + target['catalog_key'],
                        name='Раніше створена', kind='part', parent_id=sub.id))
        db.commit()
        seeded_root = root.id
    ids = [row['id'] for row in rows]
    assert logged.post(path(xc90) + '/actions', json={'ids': ids, 'action': 'dismantled'}).status_code == 200
    first = logged.post(path(xc90) + '/actions', json={'ids': ids, 'action': 'receipt', 'quantity': 1})
    assert first.status_code == 200, first.text
    assert first.json()['updated'] == 33
    assert logged.get('/api/v1/parts').json()['total'] == 33
    by_id = {row['id']: row for row in logged.get(path(xc90)).json()['items']}
    part = logged.get('/api/v1/parts/' + by_id[target['id']]['part_id']).json()
    assert part['category_id'] == seeded_root
    again = logged.post(path(xc90) + '/actions', json={'ids': ids, 'action': 'receipt', 'quantity': 1})
    assert again.status_code == 200 and again.json()['updated'] == 0
    assert logged.get('/api/v1/parts').json()['total'] == 33


def test_part_nodes_filed_directly_under_a_shared_category_are_kept(xc90):
    account = xc90['account_id']
    with Session(engine()) as db:
        shared = Category(account_id=account, source='local.test', external_key='category:shared',
                          name='Спільна категорія', kind='category')
        db.add(shared)
        db.flush()
        for key, name in (('part:p1', 'Стартер'), ('part:p2', 'Генератор')):
            db.add(Category(account_id=account, source='local.test', external_key=key, name=name,
                            kind='part', parent_id=shared.id))
        db.flush()
        for key in ('part:p1', 'part:p2'):
            root, sub, leaf = chain(db, account, 'local.test', 'new-cat', 'Електрика', 'new-sub', 'Запуск', key, 'ignored')
            assert root.id == shared.id and sub is None and leaf.external_key == key
        db.commit()
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(Category).where(Category.account_id == account)) == 3


def test_bulk_receipt_with_part_nodes_filed_directly_under_a_category(logged, xc90):
    assert logged.post(path(xc90) + '/start').status_code == 200
    rows = logged.get(path(xc90)).json()['items']
    assert len(rows) == 33
    with Session(engine()) as db:
        shared = Category(account_id=xc90['account_id'], source=rows[0]['source'], external_key='category:shared-legacy',
                          name='Стара спільна категорія', kind='category')
        db.add(shared)
        db.flush()
        for row in rows[:10]:
            db.add(Category(account_id=xc90['account_id'], source=row['source'], external_key='part:' + row['catalog_key'],
                            name='Стара деталь', kind='part', parent_id=shared.id))
        db.commit()
        shared_id = shared.id
    ids = [row['id'] for row in rows]
    assert logged.post(path(xc90) + '/actions', json={'ids': ids, 'action': 'dismantled'}).status_code == 200
    first = logged.post(path(xc90) + '/actions', json={'ids': ids, 'action': 'receipt', 'quantity': 1})
    assert first.status_code == 200, first.text
    assert first.json()['updated'] == 33
    parts = logged.get('/api/v1/parts').json()
    assert parts['total'] == 33
    by_id = {row['id']: row for row in logged.get(path(xc90)).json()['items']}
    legacy = logged.get('/api/v1/parts/' + by_id[rows[0]['id']]['part_id']).json()
    assert legacy['category_id'] == shared_id and not legacy.get('subcategory_id')
    again = logged.post(path(xc90) + '/actions', json={'ids': ids, 'action': 'receipt', 'quantity': 1})
    assert again.status_code == 200 and again.json()['updated'] == 0
    assert logged.get('/api/v1/parts').json()['total'] == 33
