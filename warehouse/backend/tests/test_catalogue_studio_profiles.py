"""Isolated PostgreSQL integration acceptance for the four Studio import operations."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models.catalogue import CatalogueOffer, CataloguePrice
from test_catalogue_v2 import confirm, counts, csv_bytes, original_fingerprints, plan, platform, row


def submit(client, scope, values, expected=201):
    result = client.post(
        f'/api/v1/catalogue/admin/jobs?profile={scope}',
        content=csv_bytes(values),
        headers={'Content-Type':'application/octet-stream','X-Catalogue-Filename':'xc60-fixture.csv'},
    )
    assert result.status_code == expected,result.text
    return result.json()


def test_studio_price_initial_oem_catalogue_and_combined(platform, monkeypatch):
    entry = row(model='XC60')
    capabilities = platform.get('/api/v1/catalogue/admin/studio-profiles')
    assert capabilities.status_code==200,capabilities.text
    assert not capabilities.json()['studio_profiles']
    submit(platform,'prices',[entry],expected=403)
    monkeypatch.setenv('WAREHOUSE_ENV','staging')
    monkeypatch.setenv('WAREHOUSE_PUBLIC_ORIGIN','https://testserver')
    platform.headers['Origin'] = 'https://testserver'
    assert platform.get('/api/v1/catalogue/admin/studio-profiles').json()['studio_profiles']==[
        'prices','oem','catalogue','all']
    with Session(engine()) as db:
        before = original_fingerprints(db)
    loaded = submit(platform,'prices',[entry])
    assert loaded['id'] == submit(platform,'prices',[entry])['id']
    preview = plan(platform,loaded)
    assert preview['status']=='ready'
    assert counts()['catalogue_offers']==0
    assert preview['report']['counts']['offers']['inserted']==1
    assert preview['report']['counts']['prices']['inserted']==1
    assert confirm(platform,preview)['report']['committed']
    assert counts()['catalogue_paths']==0
    with Session(engine()) as db:
        offer = db.scalar(select(CatalogueOffer))
        assert offer.properties['oem']==''
        assert db.scalar(select(CataloguePrice)).price_uah==100
    price_count = counts()['catalogue_prices']
    oem = plan(platform,submit(platform,'oem',[entry]))
    assert oem['report']['counts']['offers']['updated']==1
    confirm(platform,oem)
    with Session(engine()) as db:
        assert db.scalar(select(CatalogueOffer)).properties['oem']=='TEST-OEM'
    assert counts()['catalogue_prices']==price_count
    catalogue = plan(platform,submit(platform,'catalogue',[entry]))
    assert catalogue['report']['counts']['paths']['inserted']==1
    confirm(platform,catalogue)
    assert counts()['catalogue_prices']==price_count
    both = plan(platform,submit(platform,'all',[row('combined',model='XC60')]))
    assert both['status']=='ready'
    assert both['report']['counts']['offers']['inserted']==1
    confirm(platform,both)
    assert counts()['catalogue_prices']==price_count+1
    with Session(engine()) as db:
        assert original_fingerprints(db)==before


def test_studio_oem_conflict_is_preview_only(platform, monkeypatch):
    monkeypatch.setenv('WAREHOUSE_ENV','staging')
    monkeypatch.setenv('WAREHOUSE_PUBLIC_ORIGIN','https://testserver')
    platform.headers['Origin'] = 'https://testserver'
    original = row(model='XC60')
    inserted = plan(platform,submit(platform,'all',[original]))
    confirm(platform,inserted)
    disputed = plan(platform,submit(platform,'oem',[{**original,'oem':'DIFFERENT'}]))
    assert disputed['status']=='review'
    assert disputed['report']['unresolved_total']==1
    with Session(engine()) as db:
        assert db.scalar(select(CatalogueOffer)).properties['oem']=='TEST-OEM'
