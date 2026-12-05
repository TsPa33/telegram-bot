from fastapi import APIRouter,HTTPException,Query
from sqlalchemy import select, text
from pydantic import BaseModel, Field
from app.api.catalogue import DB,Auth
from app.api.secure_route import SecureRoute
from app.schemas import VinSourceIdentity
from app.models import Account, Vehicle, DismantlingItem
from app.services.inventory import owned, record, snapshot
from app.permissions import require_permission
from app.services import dismantling_plan_v3 as service
from app.schemas.dismantling_v3 import PlanPreview,PlanSave,PlanDecision,PlanQuick,BulkSelection,BulkCommand
from app.services.catalogue_import import LOCK
router=APIRouter(route_class=SecureRoute,tags=['Managed dismantling plan v3'])


class ContractPublication(BaseModel):
    payload: dict
    expected_active: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    attach: bool = False


class ContractModification(BaseModel):
    identity: VinSourceIdentity
    manufacturer: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=100)


class ContractRefinement(BaseModel):
    expected: str = Field(pattern=r"^[a-f0-9]{64}$")
    answers: dict[str, bool | int | str | list[str] | None] = Field(default_factory=dict, max_length=500)
    modification: ContractModification | None = None


class ContractActivation(BaseModel):
    target: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_active: str = Field(pattern=r"^[a-f0-9]{64}$")


def contract_vehicle(id, db, who, required=True):
    from app.services import catalogue_contract

    require_permission(who, 'vehicles.view', 'vehicles.edit', 'catalog.import', 'dismantling.manage')
    if not catalogue_contract.enabled():
        raise HTTPException(409, 'Публікацію каталогу Data Engine не увімкнено')
    db.scalar(select(Account.id).where(Account.id == who.workspace_account_id).with_for_update())
    vehicle = owned(db, Vehicle, id, who.workspace_account_id, lock=True, active=True)
    identity = (vehicle.dismantling_v3 or {}).get('oracle_vehicle_identity')
    if not identity and required:
        raise HTTPException(409, 'Підтвердьте модифікацію автомобіля')
    return vehicle, identity


@router.get('/api/v1/vehicles/{id}/catalogue-contract')
def read_contract(id: str, db: DB, who: Auth):
    from app.services import catalogue_contract as contracts, constructive_catalogue as constructive

    require_permission(who, 'vehicles.view', 'catalog.view')
    vehicle = owned(db, Vehicle, id, who.workspace_account_id)
    pinned = (vehicle.dismantling_v3 or {}).get(contracts.KEY)
    identity = (vehicle.dismantling_v3 or {}).get('oracle_vehicle_identity')
    version = contracts.stored(db, vehicle.account_id, pinned['scope'], pinned['content_sha']) if pinned else None
    scope = contracts.vehicle_scope(vehicle)
    active = contracts.active(db, vehicle.account_id, scope) if scope else None
    result = {'active': active.content_sha if active else None, 'pinned': version.payload if version else None}
    if constructive.enabled():
        sources = contracts.active(db, vehicle.account_id, contracts.scope_for(vehicle, identity)) if identity else None
        result.update(generator=constructive.NAME, sources_active=sources.content_sha if sources else None)
    return result


@router.get('/api/v1/vehicles/{id}/catalogue-refinement')
def read_refinement(id: str, db: DB, who: Auth, q: str = Query('', max_length=100)):
    """Counts by certainty and optional questions about one vehicle. Reading changes nothing."""
    from app.services import catalogue_contract as contracts, constructive_catalogue as constructive

    require_permission(who, 'vehicles.view', 'catalog.view')
    vehicle = owned(db, Vehicle, id, who.workspace_account_id)
    pinned = (vehicle.dismantling_v3 or {}).get(contracts.KEY)
    if not pinned or pinned.get('generator') != constructive.NAME:
        return {'available': False}
    version = contracts.stored(db, vehicle.account_id, pinned['scope'], pinned['content_sha'])
    return {'available': True, **constructive.overview(db, vehicle, version.payload, search=q)}


@router.get('/api/v1/vehicles/{id}/modification-candidates')
def modification_candidates(id: str, db: DB, who: Auth):
    """Preselection for a later choice of the modification: no VIN request and no change of the vehicle."""
    from app.services import vin_resolution
    from app.services.unified_catalogue import CatalogueAdapter

    require_permission(who, 'vehicles.view', 'catalog.view')
    return vin_resolution.for_vehicle(CatalogueAdapter(), owned(db, Vehicle, id, who.workspace_account_id), who)


@router.post('/api/v1/vehicles/{id}/catalogue-refinement')
def refine_contract(id: str, data: ContractRefinement, db: DB, who: Auth):
    from app.services import constructive_catalogue as constructive

    require_permission(who, 'vehicles.view', 'vehicles.edit', 'dismantling.manage')
    selected = None
    if data.modification:                                   # source requests are finished before any lock
        require_permission(who, 'catalog.view')
        selected = constructive.selected_modification(owned(db, Vehicle, id, who.workspace_account_id, active=True), data.modification)
    vehicle = constructive.lock(db, who, id)
    db.refresh(vehicle)
    result = constructive.refine(db, who, vehicle, data.answers, data.expected, selected=selected)
    db.commit()
    return result


@router.post('/api/v1/vehicles/{id}/catalogue-contract')
def publish_contract(id: str, data: ContractPublication, db: DB, who: Auth):
    from app.services import catalogue_contract as contracts, constructive_catalogue as constructive

    vehicle, identity = contract_vehicle(id, db, who)
    if data.payload.get('extensions'):
        raise HTTPException(409, 'Конструктивний каталог формує сервер. Опублікуйте каталог Data Engine, і нові автомобілі отримають його дані')
    if data.attach and constructive.enabled():
        raise HTTPException(409, 'Опублікуйте каталог без закріплення: новий автомобіль отримає його дані автоматично')
    scope = contracts.scope_for(vehicle, identity)
    before = snapshot(vehicle)
    version, published = contracts.publish(db, vehicle.account_id,
        contracts.Candidate(scope, data.payload, None, data.expected_active), contracts.profile_for(vehicle, identity))
    if data.attach:
        pinned = (vehicle.dismantling_v3 or {}).get(contracts.KEY)
        if not pinned or pinned['content_sha'] != version.content_sha or pinned['scope'] != scope:
            head = contracts.active(db, vehicle.account_id, scope)
            if not head or head.content_sha != version.content_sha:
                raise HTTPException(409, 'Можна закріпити лише активний каталог')
            contracts.attach(db, vehicle, version)
    if published:
        record(db, vehicle.account_id, vehicle, 'catalogue_contract_publish', 'Опубліковано каталог Data Engine', before,
               after_extra={'content_sha256': version.content_sha, 'previous_sha256': data.expected_active})
    db.commit()
    return {'content_sha256': version.content_sha, 'published': published}


@router.post('/api/v1/vehicles/{id}/catalogue-contract/activate')
def activate_contract(id: str, data: ContractActivation, db: DB, who: Auth):
    from app.services import catalogue_contract as contracts, constructive_catalogue as constructive

    vehicle, identity = contract_vehicle(id, db, who, required=not constructive.enabled())
    # The target itself says which generator's history is switched.
    scope = next((s for s in (contracts.vehicle_scope(vehicle), contracts.scope_for(vehicle, identity) if identity else None)
                  if s and contracts.stored(db, vehicle.account_id, s, data.target)), contracts.vehicle_scope(vehicle))
    current = contracts.active(db, vehicle.account_id, scope)
    target = contracts.activate(db, vehicle.account_id, scope, data.target, data.expected_active)
    built_here = target.payload['engine'].startswith(constructive.FAMILY)
    contracts.validate(target.payload, constructive.expected_profile(vehicle, identity, ((vehicle.dismantling_v3 or {}).get(constructive.STATE) or {}).get('answers'))
                       if built_here else contracts.profile_for(vehicle, identity))
    if current and current.content_sha != target.content_sha:
        record(db, vehicle.account_id, vehicle, 'catalogue_contract_activate', 'Перемкнено активний каталог', snapshot(vehicle),
               after_extra={'content_sha256': target.content_sha, 'previous_sha256': current.content_sha})
    db.commit()
    return {'content_sha256': target.content_sha}


@router.get('/api/v1/vehicles/{id}/dismantling-v3')
def read(id:str,db:DB,who:Auth):
    v = owned(db, Vehicle, id, who.workspace_account_id)
    result = service.listing(db, v)
    if result['master_catalogue_enabled'] and 'catalog.import' in who.permissions:
        from app.services.dismantling_catalog import import_summary
        result['local_imports'] = import_summary(db, who.workspace_account_id)
    return result
@router.get('/api/v1/vehicles/{id}/dismantling-v3/items/{item_id}/references')
def item_references(id: str, item_id: str, db: DB, who: Auth):
    from app.services.plan_source_references import references

    require_permission(who, 'vehicles.view', 'catalog.view')
    vehicle = owned(db, Vehicle, id, who.workspace_account_id)
    item = owned(db, DismantlingItem, item_id, who.workspace_account_id)
    if item.vehicle_id != vehicle.id:
        raise HTTPException(404, 'Позицію автомобіля не знайдено')
    origin = (item.plan_v3 or {}).get('catalogue_contract')
    result = {'catalogue_contract': origin} if origin else references(db, vehicle, item)
    from app.price_engine import warehouse as price_engine
    if price_engine.enabled():
        # One reference instead of the previous price list; articles and OEM stay as they are.
        result = {**result, 'price_references': [], 'market_reference': price_engine.for_plan_row(db, vehicle, item)}
    return result


@router.get('/api/v1/vehicles/{id}/dismantling-v3/market')
def market(id: str, db: DB, who: Auth, ids: str = Query(max_length=1000)):
    """Market guidance of a few visible rows: {item id: amount and currency, or null}. Reads the stored price base only."""
    from app.price_engine import warehouse as price_engine

    require_permission(who, 'vehicles.view', 'catalog.view')
    vehicle = owned(db, Vehicle, id, who.workspace_account_id)
    wanted = [x for x in dict.fromkeys(ids.split(',')) if x][:25]
    if not price_engine.enabled():
        return {}
    out = {}
    for row in db.scalars(select(DismantlingItem).where(DismantlingItem.account_id == who.workspace_account_id, DismantlingItem.vehicle_id == vehicle.id,
                                                        DismantlingItem.id.in_(wanted))):
        found = price_engine.for_plan_row(db, vehicle, row)
        if found['status'] == 'preparing':
            break                                           # the rows left out are asked again by the page
        out[row.id] = dict(amount=str(found['recommended']), currency=found['currency']) if found['recommended'] is not None else None
    return out


@router.post('/api/v1/vehicles/{id}/dismantling-v3/preview')
def preview(id:str,data:PlanPreview,db:DB,who:Auth):return service.make_preview(db,owned(db,Vehicle,id,who.workspace_account_id),who,data)
@router.post('/api/v1/vehicles/{id}/virtual-dismantling/coverage-preview')
def virtual_coverage_preview(id:str,db:DB,who:Auth):
    """Read-only prospective virtual plan summary. No paid supplier requests or writes."""
    vehicle=owned(db,Vehicle,id,who.workspace_account_id)
    if vehicle.archived:raise HTTPException(409,'Архівний автомобіль не можна розбирати')
    report=service.make_preview(db,vehicle,who,PlanPreview(facts=[]),virtual_base=True)
    proposals=report['proposals']
    return {
        'etag':report['etag'],
        'candidates':report['counts']['proposed'],
        'new':report['counts']['new'],
        'existing':report['counts']['existing'],
        'review':report['counts']['review'],
        'skipped':report['counts']['skipped'],
        'categories':len({p['item']['category'] for p in proposals}),
        'limited':not report['catalogue_status']['published'],
        'message':'Оцінка конструктивних позицій, а не підтверджена комплектація за VIN.',
    }


@router.post('/api/v1/vehicles/{id}/dismantling-v3/save')
def save(id:str,data:PlanSave,db:DB,who:Auth):
    v=owned(db,Vehicle,id,who.workspace_account_id,lock=True,active=True)
    cached,_=service.replay(db,v,who,data,'save')
    if cached is not None:return cached
    if not db.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'),{'key':LOCK}):raise HTTPException(409,'Каталог оновлюється; повторіть збереження після завершення операції')
    result=service.save(db,v,who,data);db.commit();return result
@router.post('/api/v1/vehicles/{id}/dismantling-v3/decisions')
def decisions(id:str,data:PlanDecision,db:DB,who:Auth):
    v=owned(db,Vehicle,id,who.workspace_account_id,lock=True,active=True)
    result=service.decide(db,v,who,data);db.commit();return result

@router.post('/api/v1/vehicles/{id}/dismantling-v3/quick')
def quick(id:str,data:PlanQuick,db:DB,who:Auth):
    v=owned(db,Vehicle,id,who.workspace_account_id,lock=True,active=True)
    cached,_=service.replay(db,v,who,data,'quick')
    if cached is not None:return cached
    if not db.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'),{'key':LOCK}):raise HTTPException(409,'Каталог оновлюється; повторіть формування після завершення операції')
    result=service.quick(db,v,who,data);db.commit();return result

@router.get('/api/v1/vehicles/{id}/dismantling-v3/selection')
def selection(id:str,db:DB,who:Auth,q:str=Query('',max_length=200),category:str=Query('',max_length=100),subcategory:str=Query('',max_length=100),status:str=Query('all',max_length=50),offset:int=Query(0,ge=0),limit:int=Query(1000,ge=1,le=1000)):
    from app.services.dismantling_bulk import select_ids
    return select_ids(db,owned(db,Vehicle,id,who.workspace_account_id),q=q,category=category,subcategory=subcategory,status=status,offset=offset,limit=limit)

@router.post('/api/v1/vehicles/{id}/dismantling-v3/bulk/preview')
def bulk_preview(id:str,data:BulkSelection,db:DB,who:Auth):
    from app.services.dismantling_bulk import preview
    return preview(db,owned(db,Vehicle,id,who.workspace_account_id),data.ids,data.action,data.confirm_physical)

@router.post('/api/v1/vehicles/{id}/dismantling-v3/bulk')
def bulk_command(id:str,data:BulkCommand,db:DB,who:Auth):
    from app.services.dismantling_bulk import execute
    v=owned(db,Vehicle,id,who.workspace_account_id,lock=True,active=True)
    result=execute(db,v,who,data);db.commit();return result

from app.services import virtual_inventory as virtual
from app.schemas.dismantling_v3 import VirtualAvailability

@router.get('/api/v1/vehicles/{id}/virtual-dismantling')
def virtual_read(id:str,db:DB,who:Auth):
    return virtual.listing(db,owned(db,Vehicle,id,who.workspace_account_id))

@router.post('/api/v1/vehicles/{id}/virtual-dismantling/activate')
def virtual_activate(id:str,data:PlanQuick,db:DB,who:Auth):
    virtual.lock_workspace(db,who.workspace_account_id)
    v=owned(db,Vehicle,id,who.workspace_account_id,lock=True,active=True)
    old,_=service.replay(db,v,who,data,'virtual_activation')
    if old is not None:return old
    if not db.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'),{'key':LOCK}):raise HTTPException(409,'Каталог оновлюється; повторіть після завершення')
    result=virtual.activate(db,v,who,data);db.commit();return result

@router.post('/api/v1/vehicles/{id}/virtual-dismantling/availability')
def virtual_availability(id:str,data:VirtualAvailability,db:DB,who:Auth):
    virtual.lock_workspace(db,who.workspace_account_id)
    v=owned(db,Vehicle,id,who.workspace_account_id,lock=True,active=True)
    result=virtual.availability(db,v,who,data);db.commit();return result

@router.get('/api/v1/vehicles/{id}/dismantling-v3/sources')
def sources(id:str,db:DB,who:Auth):
    from app.services.catalogue_import import platform_admin
    from app.services.dismantling_access import source_report
    if not platform_admin(who.user):raise HTTPException(403,'Деталі підбору доступні лише адміністратору платформи')
    v=owned(db,Vehicle,id,who.workspace_account_id)
    return source_report(service.rows_for(db,v))
