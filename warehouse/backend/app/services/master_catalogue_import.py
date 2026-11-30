"""Staging-only, additive canonical type import. No inventory or publication."""
from app.services.master_catalogue_bridge import crosswalk, digest, norm, warehouse_record

def build_import(master, warehouse, approvals):
    master=list(master); warehouse=list(warehouse)
    by_id={r['id']:r for r in master}
    existing={r['id']:r for r in warehouse}
    mapping={r['master_id']:r for r in crosswalk(master,warehouse)}
    if set(approvals)-set(by_id):
        raise ValueError('approval refers to missing Master type')
    result=[]; targets=set(); names=set()
    for mid,decision in sorted(approvals.items()):
        m=by_id[mid]; x=mapping[mid]
        action=decision['action']
        evidence=decision.get('evidence','').strip()
        if len(evidence)<5: raise ValueError('approval evidence required')
        if action=='reuse':
            target=decision['warehouse_id']
            if target not in x['warehouse_candidates'] or target not in existing:
                raise ValueError('reuse requires a matching Warehouse candidate')
            row=existing[target]
        elif action=='create':
            labels=[decision[k].strip() for k in ('category','subcategory','name')]
            if any(not s or len(s)>200 or any(ord(c)<32 or c in 'ыэёъЫЭЁЪ' for c in s) for s in labels):
                raise ValueError('invalid Ukrainian taxonomy labels')
            if norm(labels[2])!=norm(m['name']):
                raise ValueError('creation cannot rename the source function')
            row=warehouse_record(*labels);target=row['id']
            if target in existing:
                if target not in x['warehouse_candidates'] or existing[target]!=row:
                    raise ValueError('existing identity conflict')
                action='reuse'; row=existing[target]
            elif x['status']!='unmatched_name_review':
                raise ValueError('existing name must be reconciled first')
        else: raise ValueError('unsupported decision')
        name_key=norm(row['name'])
        if name_key in names: raise ValueError('duplicate approved function name')
        names.add(name_key)
        if target in targets: raise ValueError('multiple Master types target one Warehouse type')
        targets.add(target)
        result.append({'master_id':mid,'master_code':m['code'],'action':action,
                       'warehouse_id':target,'record':row,'evidence':evidence})
    return {'schema':'carpot.master.import.v1','rows':result,'deferred':len(master)-len(result),
            'token':digest([sorted(master,key=lambda r:r['id']),sorted(warehouse,key=lambda r:r['id']),result]),
            'published':False,'stock_changed':False}

def apply_import(db,master,approvals,token,actor_id):
    from app.config import is_staging
    from app.models.canonical import CanonicalType
    from app.services.canonical_rules import TYPES,type_record
    from app.services.catalogue_import import LOCK
    from sqlalchemy import select,text
    from sqlalchemy.dialects.postgresql import insert
    if not is_staging(): raise ValueError('staging only')
    db.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':LOCK})
    keys=('id','category','subcategory','name')
    registry={r['id']:{k:r[k] for k in keys} for r in TYPES.values()}
    for row in db.scalars(select(CanonicalType)):
        record={k:getattr(row,k) for k in keys}
        if record['id'] in registry and registry[record['id']]!=record:
            raise ValueError('registry identity conflict')
        registry[record['id']]=record
    plan=build_import(master,registry.values(),approvals)
    if token!=plan['token']: raise ValueError('stale import preview')
    for row in plan['rows']:
        r=row['record']
        record=type_record(r['name'],r['category'],r['subcategory'],
                           {'source':'master_catalogue_review_046','master_id':row['master_id'],
                            'actor_id':actor_id,'evidence':row['evidence']})
        if record['id']!=row['warehouse_id']: raise ValueError('identity mismatch')
        db.execute(insert(CanonicalType).values(**record).on_conflict_do_nothing(index_elements=['id']))
    # Caller owns transaction; no commit, no active snapshot changes.
    return plan
