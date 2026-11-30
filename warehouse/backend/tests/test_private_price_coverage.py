from fastapi.testclient import TestClient
from app.main import app
from app.services.price_coverage import permitted
from types import SimpleNamespace

BASE='/api/v1/catalogue/admin/audit/price-coverage'

def test_private_audit_closed_by_default(logged,monkeypatch):
    owner=logged.get('/api/v1/auth/me').json()['id']
    monkeypatch.delenv('WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS',raising=False)
    monkeypatch.delenv('WAREHOUSE_PRICE_AUDIT_OWNER_ID',raising=False)
    assert logged.get(BASE+'/access').status_code==403
    assert logged.get(BASE+'/donors').status_code==403
    monkeypatch.setenv('WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS',owner)
    assert logged.get(BASE+'/access').json()=={'enabled':True}
    assert logged.get(BASE+'/donors').status_code==200
    monkeypatch.setenv('WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS',owner+',other')
    assert logged.get(BASE+'/access').json()=={'enabled':False}
    assert logged.get(BASE+'/donors').status_code==404
    monkeypatch.setenv('WAREHOUSE_PRICE_AUDIT_OWNER_ID',owner)
    assert logged.get(BASE+'/access').json()=={'enabled':True}
    with TestClient(app) as anonymous:
        assert anonymous.get(BASE+'/donors').status_code==401

def test_private_audit_explicit_identity(monkeypatch):
    monkeypatch.setenv('WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS','a,b')
    monkeypatch.setenv('WAREHOUSE_PRICE_AUDIT_OWNER_ID','a')
    assert permitted(SimpleNamespace(id='a'))
    assert not permitted(SimpleNamespace(id='b'))
    assert not permitted(SimpleNamespace(id='c'))
