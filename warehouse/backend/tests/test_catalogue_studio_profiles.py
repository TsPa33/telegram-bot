"""Isolated PostgreSQL integration acceptance for the four Studio import operations."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models.catalogue import CatalogueOffer, CataloguePath, CataloguePrice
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
    assert counts()['catalogue_paths']==1
    with Session(engine()) as db:
        offer = db.scalar(select(CatalogueOffer))
        assert offer.properties['oem']=='TEST-OEM'
        assert db.scalar(select(CataloguePrice)).price_uah==100
    price_count = counts()['catalogue_prices']
    oem = plan(platform,submit(platform,'oem',[entry]))
    assert oem['report']['counts']['offers']['unchanged']==1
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



def test_studio_listing_context_keeps_classification_as_unverified_evidence(platform, monkeypatch):
    import json
    from app.models.canonical import CanonicalFitment

    monkeypatch.setenv('WAREHOUSE_ENV', 'staging')
    monkeypatch.setenv('WAREHOUSE_PUBLIC_ORIGIN', 'https://testserver')
    platform.headers['Origin'] = 'https://testserver'
    entry = row(model='XC60', source_record=json.dumps({
        'association': 'listing_context_only',
        'master_type_id': 'master-reference-uuid',
        'classification_status': 'review_required',
        'fitment_status': 'confirmed',
    }))
    with Session(engine()) as db:
        before = original_fingerprints(db)
    confirm(platform, plan(platform, submit(platform, 'prices', [entry])))
    with Session(engine()) as db:
        path = db.scalar(select(CataloguePath))
        assert path.part_type_id is None
        assert path.raw['source_evidence']['master_type_id'] == 'master-reference-uuid'
        assert path.raw['source_evidence']['classification_status'] == 'review_required'
        assert path.raw['source_evidence']['association'] == 'listing_context_only'
        assert path.raw['source_evidence']['fitment_status'] == 'unverified'
        assert db.scalar(select(CanonicalFitment)) is None
        assert original_fingerprints(db) == before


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


def test_published_comparison_survives_rule_update_and_paginates(platform):
    from sqlalchemy.orm import Session
    from app.models.canonical import CanonicalState, CanonicalType, CanonicalPlacement, CanonicalMapping
    from app.services.canonical_rules import type_record, placement
    from app.db import engine

    with Session(engine()) as db:
        state = db.get(CanonicalState,1)
        state.snapshot_sha = 'c'*64
        state.policy = {'rules_sha':'obsolete'}
        for name in ('Крило','Двері'):
            record = type_record(name,'Кузов','Зовнішні деталі')
            position = placement({'type_id':record['id'],'installation':{'side':'unknown','position':'unknown'}})
            db.add(CanonicalType(**record))
            db.flush()
            db.add(CanonicalPlacement(**position))
            db.flush()
            db.add(CanonicalMapping(id=position['id'],snapshot_sha=state.snapshot_sha,source_kind='base',
                   source_key='base:'+name,source_sha='a'*64,type_id=record['id'],placement_id=position['id'],
                   quality='verified_rule',evidence={}))
        db.commit()
    route = '/api/v1/catalogue/canonical/candidates?manufacturer=Volvo&model=XC60&limit=1'
    original = platform.get(route)
    assert original.status_code == 409
    assert original.json()['detail']=='Версію правил змінено; власник має опублікувати нову нормалізацію'
    first = platform.get(route+'&published_only=true').json()
    second = platform.get(route+'&published_only=true&offset=1').json()
    assert first['rules_current'] is False and first['compatibility_scope']=='unverified'
    assert first['total']==second['total']==2
    assert first['snapshot_sha']==second['snapshot_sha']
    assert first['items'][0]['canonical_type_id']!=second['items'][0]['canonical_type_id']
def test_studio_oracle_comparison_is_paged_and_model_bound(platform, monkeypatch):
    from app.services.unified_catalogue import CatalogueAdapter
    from app.services import vin_source_directory as directory

    plan = {'payload': {'kind':'passenger','manufacturer_id':120,'model_id':37773,
            'source_snapshot_sha':'c'*64,'coverage':'partial','categories':[
                {'product_id':11,'name_uk':'Амортизатор','kind':'part'},
                {'product_id':22,'name_uk':'Колодки','kind':'part'},
                {'product_id':33,'name_uk':'Мастило','kind':'consumable'}]}}
    monkeypatch.setattr(CatalogueAdapter,'plan',lambda self, car_id, *, global_source:plan)
    monkeypatch.setattr(directory,'manufacturer_choices',lambda *args,**kwargs:{'items':[{'manufacturer_id':120}]})
    monkeypatch.setattr(directory,'source_page',lambda *args,**kwargs:
                        {'items':[{'id':37773,'name':'XC60 II (246)'}]})
    prefix = '/api/v1/catalogue/canonical/oracle-types?manufacturer=Volvo&modification_id=1&limit=1'
    first = platform.get(prefix+'&model=XC60%20II%20(246)')
    second = platform.get(prefix+'&model=XC60%20II%20(246)&offset=1')
    assert first.status_code==second.status_code==200
    assert first.json()['items'][0]['id']==11 and second.json()['items'][0]['id']==22
    assert first.json()['total']==2 and first.json()['fitment_verified'] is False
    assert platform.get(prefix+'&model=XC90').status_code==409


def test_studio_no_oem_label_requires_confirmed_other_characteristics():
    from types import SimpleNamespace
    from app.services.price_guidance import evidence_label,OEM_UNCONFIRMED

    part = SimpleNamespace(oem_number='')
    source = {'quality':'verified_owner','properties':{'oem':'123456'}}
    assert evidence_label(part,source,[OEM_UNCONFIRMED])=='verified_characteristics_without_oem'
    assert evidence_label(part,source,[OEM_UNCONFIRMED,'Рік не підтверджено']) is None
    assert evidence_label(SimpleNamespace(oem_number='654321'),source,[OEM_UNCONFIRMED]) is None
def test_studio_partial_apply_preserves_review_and_stale_token(platform, monkeypatch):
    from test_catalogue_v2 import finish_operation
    monkeypatch.setenv('WAREHOUSE_ENV','staging')
    monkeypatch.setenv('WAREHOUSE_PUBLIC_ORIGIN','https://testserver')
    platform.headers['Origin'] = 'https://testserver'
    clean = row('safe')
    disputed = row('conflict')
    job = submit(platform,'prices',[clean,disputed,{**disputed,'price_uah':'200.00'}])
    full = plan(platform,job)
    assert full['status']=='review'
    route = f"/api/v1/catalogue/admin/jobs/{job['id']}/preview"
    response = platform.post(route,json={'verified_only':True,'resolutions':{}})
    partial = finish_operation(platform,response,200)
    assert partial['status']=='ready'
    assert partial['report']['excluded_offers']==[['aleto','conflict']]
    assert partial['report']['excluded_rows']==2
    assert partial['report']['review_issues']
    confirm(platform,full,expected=409)
    applied = confirm(platform,partial)
    assert applied['report']['committed']
    assert confirm(platform,applied)['status']=='applied'
    retry_url = f"/api/v1/catalogue/admin/jobs/{job['id']}/retry-review"
    retried = platform.post(retry_url)
    assert retried.status_code==201,retried.text
    assert platform.post(retry_url).json()['id']==retried.json()['id']
    assert plan(platform,retried.json())['report']['input_rows']==2
    with Session(engine()) as db:
        assert db.scalars(select(CatalogueOffer.source_article)).all()==['safe']


def test_verified_subset_over_thousand_offers(platform, monkeypatch):
    from test_catalogue_v2 import finish_operation

    monkeypatch.setenv('WAREHOUSE_ENV','staging')
    monkeypatch.setenv('WAREHOUSE_PUBLIC_ORIGIN','https://testserver')
    platform.headers['Origin'] = 'https://testserver'
    clean = [row(f'bulk-{number}',model='XC90') for number in range(1100)]
    disputed = [row(f'review-{number}',model='XC90') for number in range(205)]
    package = submit(platform,'prices',clean+disputed+[{**item,'price_uah':'200.00'} for item in disputed])
    route = f"/api/v1/catalogue/admin/jobs/{package['id']}/preview"
    preview = finish_operation(platform,platform.post(route,json={'verified_only':True}),200)
    assert preview['status']=='ready'
    assert preview['report']['excluded_rows']==410
    assert len(preview['report']['excluded_offers'])==205
    assert counts()['catalogue_offers']==0
    assert confirm(platform,preview)['status']=='applied'
    assert counts()['catalogue_offers']==1100


def test_one_click_import_keeps_oem_prices_available_without_publication(platform, vehicle, monkeypatch):
    from app.models import Part, Vehicle
    from app.models.canonical import CanonicalState
    from app.services.price_guidance import guidance, utcnow
    from test_catalogue_v2 import finish_operation

    monkeypatch.setenv('WAREHOUSE_ENV','staging')
    monkeypatch.setenv('WAREHOUSE_PUBLIC_ORIGIN','https://testserver')
    platform.headers['Origin'] = 'https://testserver'
    common = dict(model='XC60', oem='3144-5621', condition='used', part_name='Модуль датчика')
    offers = [row('p'+str(i),**common,price_uah=str(i*100),observed_at=utcnow().isoformat())
              for i in range(1,4)]
    offers.extend([{**offers[0],'source_article':'bad'},{**offers[0],'source_article':'bad','oem':'98765'}])
    batch = submit(platform,'prices',offers)
    url = f"/api/v1/catalogue/admin/jobs/{batch['id']}/preview"
    command = dict(verified_only=True, auto_apply=True)
    result = finish_operation(platform,platform.post(url,json=command),200)
    assert result['status']=='applied'
    assert result['report']['counts']['prices']['inserted']==3
    assert result['report']['excluded_rows']==2
    assert finish_operation(platform,platform.post(url,json=command),200)['report']==result['report']
    with Session(engine()) as db:
        donor=db.get(Vehicle,vehicle['id'])
        donor.manufacturer,donor.model='Volvo','XC60'
        part=Part(account_id=donor.account_id,vehicle_id=donor.id,name='Модуль датчика',
                  oem_number='3144 5621',condition='used')
        state=db.get(CanonicalState,1)
        state.snapshot_sha=None
        db.add(part)
        db.flush()
        result=guidance(db,[part],donor.account_id)[part.id]
        assert result['level']=='A',result
        assert result['cohorts'][0]['median']=='200.00'
        assert part.selling_price is None and part.quantity==0
        donor.manufacturer='Audi'
        assert guidance(db,[part],donor.account_id)[part.id]['level']=='D'


def test_one_click_catalogue_queues_atomic_publication(platform, monkeypatch):
    from app.models.canonical import CanonicalRun, CanonicalState
    from app.services.canonical_jobs import process_one
    from test_catalogue_v2 import finish_operation

    monkeypatch.setenv('WAREHOUSE_ENV','staging')
    monkeypatch.setenv('WAREHOUSE_PUBLIC_ORIGIN','https://testserver')
    platform.headers['Origin'] = 'https://testserver'
    job = submit(platform,'catalogue',[row('catalogue-one-click')])
    result = finish_operation(platform,platform.post(
        f"/api/v1/catalogue/admin/jobs/{job['id']}/preview",
        json={'verified_only':True,'auto_apply':True}),200)
    assert result['status']=='applied'
    with Session(engine()) as db:
        run = db.scalar(select(CanonicalRun))
        assert run.status=='queued'
        assert db.get(CanonicalState,1).snapshot_sha is None
    assert process_one(engine())
    with Session(engine()) as db:
        run = db.scalar(select(CanonicalRun))
        assert run.status=='done'
        assert run.report['committed'] and not run.report['fitment_inferred']
        assert db.get(CanonicalState,1).snapshot_sha==run.snapshot_sha
