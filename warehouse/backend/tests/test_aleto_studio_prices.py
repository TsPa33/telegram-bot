from fastapi.testclient import TestClient

from app.main import app
from test_catalogue_v2 import confirm, counts, csv_bytes, plan, platform, row, upload

URL = '/api/v1/catalogue/admin/jobs?price_only=true'


def price_upload(client, rows, expected=201):
    response = client.post(URL, content=csv_bytes(rows), headers={
        'Content-Type': 'application/octet-stream', 'X-Catalogue-Filename': 'prices.csv',
    })
    assert response.status_code == expected, response.text
    return response.json()


def test_studio_price_mode_is_scoped_and_idempotent(platform, monkeypatch, part):
    staged = row(oem='', condition='used')
    original = plan(platform, upload(platform, [staged]))
    assert original['status'] == 'ready'
    confirm(platform, original)
    before = counts()
    inventory_before = platform.get('/api/v1/parts/' + part['id']).json()
    updated = {**staged, 'observed_at': '2026-11-27T10:00:00+00:00', 'price_uah': '220.00', 'price_usd': '5.25',
               'category': 'Ринкові ціни', 'subcategory': 'Цінове спостереження'}
    unknown = {**updated, 'source_article': 'unmapped-offer'}
    monkeypatch.setenv('WAREHOUSE_ENV', 'production')
    price_upload(platform, [updated], expected=403)
    monkeypatch.setenv('WAREHOUSE_ENV', 'staging')
    platform.headers['Origin'] = 'https://warehouse-studio.test'
    with TestClient(app, headers={'Origin': 'https://warehouse-studio.test'}) as anonymous:
        price_upload(anonymous, [updated], expected=401)
    csrf = platform.headers.pop('X-CSRF-Token')
    try:
        price_upload(platform, [updated], expected=403)
    finally:
        platform.headers['X-CSRF-Token'] = csrf
    job = price_upload(platform, [updated, unknown])
    assert job['format'] == 'v2-price'
    assert price_upload(platform, [updated, unknown])['id'] == job['id']
    result = plan(platform, job)
    assert result['status'] == 'ready'
    assert result['report']['counts']['prices']['inserted'] == 1
    assert result['report']['skipped_rows'] == 1
    assert counts() == before
    result = confirm(platform, result)
    assert result['report']['committed'] is True
    assert counts() == {**before, 'catalogue_prices': before['catalogue_prices'] + 1}
    assert confirm(platform, result)['status'] == 'applied'
    assert price_upload(platform, [updated, unknown])['status'] == 'applied'
    if inventory_before:
        assert platform.get('/api/v1/parts/' + part['id']).json() == inventory_before
