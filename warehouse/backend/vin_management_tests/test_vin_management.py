"""Offline synthetic unit/SQLite tests. PostgreSQL locking needs its own integration test."""
# Issue #634: paid providers are denied by default. This module exercises paid flows only against
# mocked transports (no credentials, no network), so it allows the guard in its own test process.
import os as _os
_os.environ.setdefault("CARPOT_PAID_PROVIDERS_ALLOWED", "partsbond,plan_parts,vincario,carapi,vinstate,tecalliance")
_os.environ.setdefault("CARPOT_PAID_PROVIDERS_OWNER_APPROVED", "true")
from types import SimpleNamespace
from uuid import uuid4
import json
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.services import vin_management as vm, control_peer, plan_parts_vin, vehicle_source
from app.models.vin_evidence import VinEvidenceSnapshot as Evidence
from app.partsbond.transport import Client
import httpx

VIN='ZZZDEM0PK2G100001'
OTHER='ZZZDEM0PK2G100002'

def answer(vin=VIN):
    return {'code':1,'data':{'vin':vin,'brandCode':'demo','mcid':'opaque','year':'2019','maindata':{'engine':'DEMO1','Transmission':'AT-1','Engine part number':'000123','Production Week':'201821'},'new_maindata':{},'subdata':{'A1':'HEADLIGHTS, LED','B2':'SEATS, Heated'}},'standard':{'brand':'Demo','series':'D40','displacement':'2.0T','fuel_type':'gasoline','drive_mode':'All wheel drive','transmission_description':'Automatic'},'token':'synthetic-secret'}

@pytest.fixture
def db(tmp_path,monkeypatch):
    engine=create_engine('sqlite:///'+str(tmp_path/'vin.sqlite'))
    Evidence.__table__.create(engine)
    __import__('app.models', fromlist=['Account']).Account.__table__.create(engine)   # e-mails of the paid-access list
    monkeypatch.setattr(vm,'_lock',lambda *_:None) # SQLite does not provide PostgreSQL advisory locks.
    monkeypatch.setattr(vehicle_source,'find',lambda *_:None)
    monkeypatch.setattr(vehicle_source,'announce',lambda *_:None)
    monkeypatch.setattr(plan_parts_vin,'cached_identities',lambda *_:None)
    monkeypatch.setenv('WAREHOUSE_ENV','staging')
    monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_LIVE','true')
    monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_OPEN_ID','synthetic')
    monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_API_TOKEN','a'*32)
    monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS','160')
    monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_DAILY_LIMIT','2')
    yield lambda: Session(engine,expire_on_commit=False)
    engine.dispose()


def test_normalize_without_oracle():
    r=vm.prepare(VIN,answer()); assert r['vehicle']['engine_code']=='DEMO1';assert r['vehicle']['engine_displacement_l']=='2.0';assert 'oracle_id' not in r['vehicle'];assert r['raw']['token']=='[REDACTED]';assert len(r['details'])>=2

def test_invalid_vin_and_code():
    for payload in [answer(OTHER),{'code':5,'data':{}},{'code':1,'data':[]}]:
        with pytest.raises(HTTPException) as exc: vm.prepare(VIN,payload)
        assert exc.value.status_code==422

@pytest.mark.parametrize('role',['Administrator','Manager','Support','DIRECTOR','Worker','Owner-fake'])
def test_role(role):
    assert all(not control_peer.permitted(role,a) for a in vm.ACTIONS)
    with pytest.raises(HTTPException) as exc:vm.operation(None,SimpleNamespace(role=role,workspace_id=None))
    assert exc.value.status_code==403

def test_owner_only_global():
    assert all(control_peer.permitted('Owner',a) for a in vm.ACTIONS)
    with pytest.raises(HTTPException):vm.operation(None,SimpleNamespace(role='Owner',workspace_id='customer'))

def test_import_cache_and_restart(db):
    with db() as s,s.begin():
        first=vm.save(s,VIN,answer(),'owner','crm_json_import');assert first['status']=='saved'
        assert vm.save(s,VIN,answer(),'owner','crm_json_import')==first
    with db() as s:
        item=vm.report(s,VIN);assert item and item.vehicle['raw']['data']['vin']==VIN
        assert vm.settings(s)['reserved_credits']==0
        r=vm.local_decode(s,SimpleNamespace(workspace_account_id='other'),VIN)
        assert r['cached'] and r['vehicle']['manufacturer']=='Demo' and r['plan_parts_identities']==[]
        assert 'raw' not in r and 'details' not in r
        assert not vm.local_decode(s,SimpleNamespace(workspace_account_id='other'),OTHER)['cached']

def mock_client(calls,body):
    def factory(env):
        def send(req):
            calls.append(req); assert req.url.path=='/api/cars/vin';assert req.method=='GET'
            return httpx.Response(200,json=body)
        return Client(env,transport=httpx.MockTransport(send))
    return factory

def test_paid_once_and_durable_budget(db):
    calls=[];client=mock_client(calls,answer())
    assert vm.paid(VIN,'owner',str(uuid4()),session_factory=db,client_factory=client)['status']=='saved'
    assert vm.paid(VIN,'owner',str(uuid4()),session_factory=db,client_factory=client)['status']=='saved'
    assert len(calls)==1
    with db() as s:assert vm.settings(s)['reserved_credits']==80;assert vm.row(s,VIN,vm.ATTEMPT).status=='success'

def test_refused_not_success_no_retry(db):
    calls=[];client=mock_client(calls,{'code':5,'data':{}})
    for _ in range(2):
        with pytest.raises(HTTPException):vm.paid(VIN,'owner',str(uuid4()),session_factory=db,client_factory=client)
    with db() as s:assert vm.report(s,VIN) is None;assert vm.row(s,VIN,vm.ATTEMPT).status=='refused';assert vm.settings(s)['reserved_credits']==80
    assert len(calls)==1

def test_budget_and_kill_switch(db,monkeypatch):
    calls=[];client=mock_client(calls,answer())
    monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS','79')
    with pytest.raises(HTTPException):vm.paid(VIN,'owner','r1',session_factory=db,client_factory=client)
    monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS','160');monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_LIVE','false')
    with pytest.raises(HTTPException):vm.paid(VIN,'owner','r2',session_factory=db,client_factory=client)
    assert not calls

def test_pending_reservation_blocks_retry(db):
    with db() as s,s.begin():
        s.add(Evidence(provider=vm.PROVIDER,vin=VIN,contract_version=vm.ATTEMPT,source='crm_paid_reservation',status='pending',vehicle={'reserved_credits':80},missing=[],logo_field_available=False))
    calls=[]
    with pytest.raises(HTTPException):vm.paid(VIN,'owner','r',session_factory=db,client_factory=mock_client(calls,answer()))
    assert calls==[]

def test_nonstaging_no_paid(db,monkeypatch):
    monkeypatch.setenv('WAREHOUSE_ENV','production');calls=[]
    with pytest.raises(HTTPException):vm.paid(VIN,'owner','r',session_factory=db,client_factory=mock_client(calls,answer()))
    assert calls==[]


def test_customer_decode_routes_never_call_provider(db, monkeypatch):
    from app.api import routes
    from fastapi import Response
    from app.services import vin_lookup
    def forbidden(*a,**kw): raise AssertionError('External decoder called')
    monkeypatch.setenv('PLAN_PARTS_ENABLED','true')
    monkeypatch.setattr(plan_parts_vin,'lookup',forbidden)
    monkeypatch.setattr(vin_lookup,'lookup',forbidden)
    who=SimpleNamespace(workspace_account_id='customer',actor_id='customer',session=SimpleNamespace(token_hash='synthetic'),permissions={'vehicles.create','catalog.view','vehicles.view'})
    with db() as s,s.begin(): vm.save(s,VIN,answer(),'owner','crm_json_import')
    with db() as s:
        for endpoint in [routes.vehicle_vin_decode,routes.vehicle_vin_decode_legacy]:
            assert endpoint(who,Response(),s,VIN)['vehicle']['manufacturer']=='Demo'
            assert endpoint(who,Response(),s,OTHER)['vehicle']=={}


def test_crm_owner_gate_and_large_import(monkeypatch):
    from app.control_center import api as crm, security as sec, warehouse_peer
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    monkeypatch.setenv('CONTROL_CENTER_ENABLED','true')
    monkeypatch.setenv('CONTROL_CENTER_SOURCE_ENVIRONMENT','local')
    monkeypatch.setenv('CONTROL_CENTER_ORIGIN','http://testserver')
    app=FastAPI(); sub=crm.create_app();app.mount('/api/control',sub)
    calls=[]
    def peer(workspace,staff,action,command):
        calls.append((workspace,staff.role,action));return {'status':'saved'}
    monkeypatch.setattr(warehouse_peer,'call',peer)
    current={'role':'Administrator'}
    sub.dependency_overrides[sec.identity]=lambda:SimpleNamespace(role=current['role'],id=str(uuid4()))
    payload={'request_id':str(uuid4()),'args':{'vin':VIN,'body':{'padding':'x'*20000}},'reason':'offline synthetic import'}
    c=TestClient(app);h={'Origin':'http://testserver'}
    assert c.post('/api/control/vin-management/import',headers=h,json=payload).status_code==403
    assert not calls
    current['role']='Owner'
    assert c.post('/api/control/vin-management/import',headers=h,json=payload).status_code==200
    assert calls==[(None,'Owner','vinbase.import')]
    assert c.post('/api/control/vin-management/read',headers=h,json=payload).status_code==413


def test_actual_postgres_concurrency(monkeypatch):
    """Run only in explicitly isolated local PostgreSQL (CI supplies it)."""
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sqlalchemy.engine import make_url
    from sqlalchemy import text
    url=os.getenv('VIN_MANAGEMENT_PG_TEST_URL','')
    if not url: pytest.skip('Local disposable PostgreSQL not available')
    cfg=make_url(url)
    assert cfg.host in {'127.0.0.1','localhost'} and cfg.database.endswith('_test') and cfg.drivername=='postgresql+psycopg'
    base=create_engine(url);schema='vin_test_'+uuid4().hex
    with base.begin() as c:c.execute(text('CREATE SCHEMA '+schema))
    e=base.execution_options(schema_translate_map={None:schema})
    Evidence.__table__.create(e)
    factory=lambda:Session(e,expire_on_commit=False)
    monkeypatch.setattr(vehicle_source,'find',lambda *_:None)
    monkeypatch.setenv('WAREHOUSE_ENV','staging');monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_LIVE','true')
    monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_OPEN_ID','synthetic');monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_API_TOKEN','a'*32)
    monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS','80');monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_DAILY_LIMIT','5')
    entered,release=Event(),Event();calls=[]
    def transport(req):
        calls.append(req);entered.set();assert release.wait(8)
        return httpx.Response(200,json=answer())
    def client(env):return Client(env,transport=httpx.MockTransport(transport))
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(vm.paid,VIN,'owner','first',session_factory=factory,client_factory=client)
            try:
                assert entered.wait(8)
                for vin in [VIN,OTHER]:
                    with pytest.raises(HTTPException) as err:vm.paid(vin,'owner','second',session_factory=factory,client_factory=client)
                    assert err.value.status_code==409
            finally:release.set()
            assert first.result(timeout=10)['status']=='saved'
        assert len(calls)==1
        with factory() as s:assert vm.settings(s)['reserved_credits']==80
    finally:
        with base.begin() as c:c.execute(text('DROP SCHEMA '+schema+' CASCADE'))
        base.dispose()


def volvo_shape(vin=VIN):
    # Reduced synthetic fixture reproducing the observed empty standard/new_maindata format.
    return {"code":1,"brandCode_cn":"VOLVO","standard":{},"data":{"vin":vin,"brandCode":"volvos","mcid":"opaque","name":"EX40 / XC40","year":"2019","maindata":{"Vehicle model":"EX40 / XC40","engine":"B4204T18","Transmission":"TG-81SC AWD"},"new_maindata":{},"subdata":{"CF27":"ENGINE, VEP4 MP 2.0L 252/350","CG01":"FUEL, Petrol","DB04":"GEARBOX, AWF22AWD, Automatic 8-speed AWD","DF02":"GEARBOX,TYPE, Automatic gearbox"}}}


def test_empty_standard_real_shape(db):
    data=vm.prepare(VIN,volvo_shape())["vehicle"]
    assert data["manufacturer"]=="VOLVO" and data["model"]=="EX40 / XC40"
    assert data["engine_displacement_l"]=="2.0" and data["fuel_type"]=="Бензин"
    assert data["drive_type"]=="Повний привід (AWD)" and data["transmission"]=="8-ступенева автоматична"
    calls=[]
    assert vm.paid(VIN,"owner","r",session_factory=db,client_factory=mock_client(calls,volvo_shape()))["status"]=="saved"
    with db() as s:
        assert vm.row(s,VIN,vm.ATTEMPT).vehicle["raw_response"]["standard"]=={}
    assert len(calls)==1


def test_paid_response_survives_failed_normalization_and_reprocess(db, monkeypatch):
    original=vm.prepare
    def broken(*args): raise HTTPException(422,"synthetic normalization error")
    monkeypatch.setattr(vm,"prepare",broken)
    calls=[]
    with pytest.raises(HTTPException):
        vm.paid(VIN,"owner","r",session_factory=db,client_factory=mock_client(calls,answer()))
    with db() as s:
        attempt=vm.row(s,VIN,vm.ATTEMPT)
        assert attempt.status=="uncertain" and attempt.vehicle["diagnostic"]=="normalization_failed"
        assert attempt.vehicle["raw_response"]["token"]=="[REDACTED]"
        assert vm.report(s,VIN) is None
    monkeypatch.setattr(vm,"prepare",original)
    with db() as s,s.begin():
        result=vm.operation(s,SimpleNamespace(role="Owner",workspace_id=None,action="vinbase.reprocess",args={"vin":VIN},actor_id="owner"))
        assert result["status"]=="saved"
    with db() as s:
        assert vm.report(s,VIN) and vm.settings(s)["reserved_credits"]==80
    assert len(calls)==1


def test_release_legacy_refusal_then_explicit_retry(db):
    calls=[]
    with pytest.raises(HTTPException,match='сервіс зайнятий'):
        vm.paid(VIN,'owner','old',session_factory=db,client_factory=mock_client(calls,{'code':5,'data':{}}))
    with db() as s,s.begin():
        old=vm.latest_attempt(s,VIN);aid=old.id
        assert old.status=='refused' and old.vehicle['raw_response']['code']==5
        r=vm.operation(s,SimpleNamespace(role='Owner',workspace_id=None,action='vinbase.release',args={'vin':VIN,'attempt_id':aid,'confirmed_no_charge':True},actor_id='owner',reason='Звірено баланс, списання 0'))
        assert r['status']=='released' and r['provider_code']==5 and r['prior_status']=='refused'
        assert vm.settings(s)['reserved_credits']==0 and vm.settings(s)['daily_attempts']==1
        vm.release(s,VIN,aid,'owner','Повтор звірки не змінює аудит')
        assert vm.settings(s)['released_credits']==80
    with pytest.raises(HTTPException):vm.paid(VIN,'owner','not-explicit',session_factory=db,client_factory=mock_client(calls,answer()))
    with pytest.raises(HTTPException):vm.paid(VIN,'owner','old',session_factory=db,client_factory=mock_client(calls,answer()),retry_attempt_id=aid)
    assert vm.paid(VIN,'owner','retry',session_factory=db,client_factory=mock_client(calls,answer()),retry_attempt_id=aid)['status']=='saved'
    with db() as s:
        a=vm.attempts(s,VIN);assert len(a)==2 and a[0].status=='success' and a[1].status=='released'
        assert a[0].vehicle['retry_of']==aid and a[1].vehicle['release_reason']=='Звірено баланс, списання 0'
        assert vm.settings(s)['reserved_credits']==80 and vm.settings(s)['daily_attempts']==2
        h=vm.operation(s,SimpleNamespace(role='Owner',workspace_id=None,action='vinbase.list',args={'q':VIN},actor_id='owner'))
        assert len(h['items'])==3 and all('raw_response' not in item for item in h['items'])
    assert len(calls)==2


def test_release_rejects_pending_success_or_successful_raw(db):
    with db() as s,s.begin():
        item=Evidence(provider=vm.PROVIDER,vin=VIN,contract_version=vm.ATTEMPT,source='crm_paid_reservation',status='pending',vehicle={'reserved_credits':80},missing=[],logo_field_available=False)
        s.add(item);s.flush()
        for status,raw in [('pending',None),('response_received',{'code':5}),('success',None),('uncertain',answer()),('uncertain',{'code':'1','data':[]})]:
            item.status=status;item.vehicle={'reserved_credits':80,'raw_response':raw};s.flush()
            with pytest.raises(HTTPException):vm.release(s,VIN,item.id,'owner','No charge claimed')
        assert vm.settings(s)['reserved_credits']==80


def test_configuration_durable_and_kill_switch(db,monkeypatch):
    with db() as s,s.begin():
        r=vm.configure(s,{'budget_credits':80,'daily_limit':4},'owner','Test authorized limit')
        assert r['budget_source']=='crm' and r['budget_credits']==80 and r['daily_limit']==4
        for args in [{'budget_credits':True,'daily_limit':3},{'budget_credits':-1,'daily_limit':3},{'budget_credits':80,'daily_limit':10001}]:
            with pytest.raises(HTTPException):vm.configure(s,args,'owner','invalid input')
    with db() as s:
        assert vm.settings(s)['budget_credits']==80
        config=vm.row(s,vm.CONFIG_VIN,vm.CONFIG);assert config.vehicle['audit'][0]['before']['budget_credits']==160
        monkeypatch.setenv('WAREHOUSE_VIN_PARTSBOND_LIVE','false');assert not vm.settings(s)['live_enabled']
        assert vm.operation(s,SimpleNamespace(role='Owner',workspace_id=None,action='vinbase.list',args={},actor_id='owner'))['items']==[]


def test_release_after_import_does_not_permit_paid_call(db):
    calls=[]
    with pytest.raises(HTTPException):vm.paid(VIN,'owner','bad',session_factory=db,client_factory=mock_client(calls,{'code':401}))
    with db() as s,s.begin():
        vm.save(s,VIN,answer(),'owner','crm_json_import')
        aid=vm.latest_attempt(s,VIN).id
        vm.release(s,VIN,aid,'owner','Verified zero charge')
    assert vm.paid(VIN,'owner','retry',session_factory=db,client_factory=mock_client(calls,answer()),retry_attempt_id=aid)['status']=='saved'
    assert len(calls)==1


def test_release_keeps_daily_limit_and_requires_confirmation(db):
    calls=[]
    with pytest.raises(HTTPException):vm.paid(VIN,'owner','first',session_factory=db,client_factory=mock_client(calls,{'code':5}))
    with db() as s,s.begin():
        a=vm.latest_attempt(s,VIN)
        for confirmed in [False,1,None]:
            with pytest.raises(HTTPException):vm.operation(s,SimpleNamespace(role='Owner',workspace_id=None,action='vinbase.release',args={'vin':VIN,'attempt_id':a.id,'confirmed_no_charge':confirmed},actor_id='owner',reason='No charge'))
        vm.release(s,VIN,a.id,'owner','No charge confirmed')
        vm.configure(s,{'budget_credits':80,'daily_limit':1},'owner','Keep one actual attempt per day')
        assert vm.settings(s)['daily_attempts']==1 and not vm.settings(s)['live_enabled']
    assert len(calls)==1


def test_reprocess_committed_raw_after_interrupted_worker(db):
    with db() as s,s.begin():
        a=Evidence(provider=vm.PROVIDER,vin=VIN,contract_version=vm.ATTEMPT,source='crm_paid_reservation',status='response_received',vehicle={'reserved_credits':80,'raw_response':vm.scrub(answer())},missing=[],logo_field_available=False)
        s.add(a);s.flush()
        with pytest.raises(HTTPException):vm.release(s,VIN,a.id,'owner','Do not release an existing response')
        assert vm.reprocess(s,VIN,'owner')['status']=='saved'
        assert a.status=='success'
    with db() as s:assert vm.report(s,VIN) and vm.settings(s)['reserved_credits']==80
