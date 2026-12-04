"""Bounded bulk commands over the existing Part/Operation ledger.

Each command is atomic for its eligible subset. No ineligible row is mutated.
More than 1000 IDs must be explicit, checkpointed client batches.
"""
from collections import Counter
from types import SimpleNamespace
from fastapi import HTTPException
from app.services import dismantling_plan_v3 as plan
from app.services.catalogue_format import digest
from app.services.plan_item_binding import KEY, active_binding, recoverable_bindings
from app.services import unified_catalogue as catalogue
NOT_IN_PLAN='Запис попереднього каталогу. Оновіть план розбору автомобіля'
ACTIONS=('present','absent','not_applicable','unchecked','exclude','restore','dismantled','receipt')


def source_receipt_block_reason(vehicle, row, products=None, recovered=None):
    """Explain the exact existing source-receipt gate without weakening it."""
    if (row.source != 'carpot.catalogue.v1' or row.part_id or row.received_at
            or not row.included or row.status == 'absent' or vehicle.archived
            or (row.plan_v3 or {}).get('placement_id')):
        return 'Позиція не є доступним джерельним рядком'
    saved = catalogue.saved_state(vehicle)
    if not saved:
        return 'Немає збереженого джерельного каталогу'
    if catalogue.needs_review(vehicle):
        return 'Характеристики автомобіля змінилися; потрібна звірка каталогу'
    payload = saved.get('payload') or {}
    source_sha = payload.get('source_snapshot_sha')
    if not isinstance(source_sha, str) or len(source_sha) != 64:
        return 'Не закріплено версію джерельного каталогу'
    product_id = catalogue.row_product_id(row)
    if product_id is None or row.catalog_key != f"car:{payload.get('car_id')}:product:{product_id}":
        return 'Не збігається джерельний ключ позиції'
    if products is None:
        products = {p['product_id']: p for p in payload.get('categories', [])}
    product = products.get(product_id)
    if not product or product.get('kind') not in ('part', 'review'):
        return 'Джерельна деталь відсутня або не підтверджена в каталозі'
    binding = active_binding(vehicle, row.id) or (recovered or {}).get(row.id)
    if not binding:
        return 'Відсутня активна прив’язка позиції до каталогу'
    if (
        binding.get('source_modification_id'),
        binding.get('product_id'),
        binding.get('snapshot_sha'),
        binding.get('manufacturer_id'),
    ) != (
        payload.get('car_id'), product_id, source_sha,
        payload.get('manufacturer_id'),
    ):
        return 'Прив’язка позиції не відповідає актуальній версії каталогу'
    return None


def source_receipt_eligible(vehicle, row, products=None, recovered=None):
    """Source association is not physical confirmation or verified fitment."""
    return source_receipt_block_reason(vehicle, row, products, recovered) is None


def eligibility(row,archived=False,source_receipt=False,contract_receipt=False):
    blocked={a:None for a in ACTIONS}
    common='Архівовано' if archived else 'Уже оприбутковано; використайте складські операції' if plan.protected(row) else NOT_IN_PLAN if not row.plan_v3.get('placement_id') and not source_receipt and not contract_receipt else None
    if common:return {a:common for a in ACTIONS}
    if not row.included:
        for a in ACTIONS:
            if a!='restore':blocked[a]='Виключено з плану; спочатку поверніть'
        return blocked
    blocked['restore']='Уже включено до плану'
    if source_receipt and not row.plan_v3.get('placement_id'):
        for action in ACTIONS:
            if action != 'receipt':
                blocked[action] = 'Це джерельна позиція: для інших дій потрібне зіставлення плану'
    present=plan.inspection(row)=='present'
    if present:blocked['present']='Наявність уже підтверджено'
    if not present:
        blocked['dismantled']='Спочатку підтвердіть наявність на автомобілі'
        blocked['receipt']='Позначено відсутньою на автомобілі' if plan.inspection(row)=='absent' else 'Наявність на автомобілі не підтверджена'
    # Receipt explicitly confirms both physical dismantling and stock intake.
    # In one transaction, execute() records dismantling before the existing receipt ledger.
    if row.status=='dismantled':blocked['dismantled']='Уже демонтовано'
    return blocked


def preview(db,v,ids,action,confirm_physical=False):
    from app.services.catalogue_contract import pinned_for
    rows=plan.rows_for(db,v);by_id={r.id:r for r in rows}
    recovered=recoverable_bindings(v,rows) if action=='receipt' else {}
    payload=(catalogue.saved_state(v) or {}).get('payload') or {}
    products={p['product_id']:p for p in payload.get('categories',[])}
    if not set(ids)<=by_id.keys():raise HTTPException(404,'Позицію власного плану не знайдено')
    from app.models import Part
    from sqlalchemy import select
    archived=set(db.scalars(select(Part.id).where(Part.account_id==v.account_id,Part.vehicle_id==v.id,Part.archived.is_(True))))
    eligible=[];blocked=[];items=[]
    for id in ids:
        r=by_id[id]
        source_receipt=source_receipt_eligible(v,r,products,recovered)
        contract_receipt=pinned_for(v,r)
        reason=eligibility(r,v.archived or r.part_id in archived,source_receipt,contract_receipt)[action]
        if reason == NOT_IN_PLAN and r.source == 'carpot.catalogue.contract.v1':
            reason = 'Марку або модель автомобіля змінено після створення плану. Поверніть їх у картці автомобіля'
        needs_confirmation=plan.inspection(r)=='unchecked'
        if (action=='receipt' and confirm_physical and needs_confirmation
                and not plan.protected(r) and r.included and not v.archived
                and r.status != 'absent'
                and (r.plan_v3.get('placement_id') or source_receipt or contract_receipt)):
            reason=None
        (blocked if reason else eligible).append(dict(id=id,name=r.name,reason=reason) if reason else id)
        items.append(dict(id=id,name=r.name,position=r.position,included=r.included,inspection=plan.inspection(r),dismantled=r.status=='dismantled',received=bool(r.received_at),reason=reason,requires_confirmation=needs_confirmation,quantity=r.quantity,contract_quantity=contract_receipt,condition=r.condition or ('damaged' if r.status=='damaged' else None)))
    result=dict(action=action,selected=len(ids),eligible_ids=eligible,eligible=len(eligible),blocked=blocked,items=items,
        confirmed=sum(plan.inspection(by_id[id])=='present' for id in ids),dismantled=sum(by_id[id].status=='dismantled' for id in ids),received=sum(bool(by_id[id].received_at) for id in ids),etag=plan.state(db,v,rows))
    if confirm_physical:result['confirm_physical']=True
    result['preview_token']=digest(result)
    return result


def select_ids(db,v,*,q='',category='',subcategory='',status='all',offset=0,limit=1000):
    listing=plan.listing(db,v)
    def matches(i):
        return (not category or i['category']==category) and (not subcategory or i['subcategory']==subcategory) and (not q or q.casefold() in (i['name']+' '+i['position']).casefold()) and (status=='all' or status=='excluded' and not i['included'] or status in (i['inspection'],i['operational_state']) or status=='app:'+i['applicability'])
    matched=[i for i in listing['items'] if matches(i)];available=[i['id'] for i in matched if i['selectable']]
    return dict(ids=available[offset:offset+limit],total=len(matched),available=len(available),offset=offset,limit=limit,etag=listing['etag'])


def execute(db,v,who,data):
    cached,sha=plan.replay(db,v,who,data,'bulk')
    if cached is not None:return cached
    report=preview(db,v,data.ids,data.action,data.confirm_physical)
    if data.etag!=report['etag']:raise HTTPException(409,'План або склад змінився. Оновіть придатність перед наступною дією')
    if data.action=='receipt' and data.preview_token!=report['preview_token']:raise HTTPException(409,'Перевірка надходження застаріла; перегляньте підсумок')
    targets={r.id:r for r in plan.rows_for(db,v)};eligible=report['eligible_ids'];part_ids=[]
    if data.action=='receipt':
        lines={r.id:r for r in data.lines}
        if not set(eligible)<=lines.keys():raise HTTPException(409,'Для нових придатних позицій не підтверджено кількість. Перевірте підсумок знову')
        from app.services.dismantling import receipt
        from app.services.inventory import snapshot,record
        recovered=recoverable_bindings(v,targets.values())
        repair={row_id:[recovered[row_id]] for row_id in eligible if row_id in recovered}
        if repair:
            before=snapshot(v)
            v.dismantling_v3={**v.dismantling_v3, KEY:{**v.dismantling_v3.get(KEY,{}),**repair}}
            record(db,v.account_id,v,'catalogue_item_binding_repair',
                   'Відновлено точні зв’язки PRD зі збереженим знімком',before)
        updated=0
        for id in eligible:
            line=lines[id];r=targets[id]
            if plan.inspection(r)=='unchecked':
                if not data.confirm_physical or not line.confirm_physical:
                    raise HTTPException(409,'Підтвердьте фактичну наявність і демонтаж кожної нової деталі')
                before=snapshot(r)
                r.plan_v3={**r.plan_v3,'inspection':'present','inspection_source':'receipt_confirmation'}
                record(db,v.account_id,r,'dismantling_v3_decision',
                       'Фактичну наявність підтверджено під час надходження',before)
                # Source-bound rows preserve their original source identity.
                # This records inspection evidence, NOT a fake v3 placement.
            if r.status=='damaged' and r.condition is None:r.condition='damaged'
            # A receipt is an explicit user confirmation of actual dismantling.
            # Keep the same audit trail and transaction as the stock receipt.
            # Any failure rolls both changes back; no VIN-based auto-confirmation.
            if r.status!='dismantled':
                before=snapshot(r)
                r.status='dismantled'
                record(db,v.account_id,r,'dismantling_v3_decision','Фізичний демонтаж підтверджено разом із надходженням',before)
            updated+=int(receipt(db,r,SimpleNamespace(quantity=line.quantity,condition=line.condition,location=line.location,selling_price=line.selling_price),v.account_id))
            part_ids.append(r.part_id)
    else:
        updated=plan.apply_decisions(db,v,[targets[id] for id in eligible],SimpleNamespace(action=data.action,reason=data.reason))
    result=dict(updated=updated,selected=len(data.ids),eligible=len(eligible),skipped=len(report['blocked']),blocked=report['blocked'],part_ids=part_ids,atomic=True,etag=plan.state(db,v))
    return plan.finish(db,v,who,data,sha,result)
