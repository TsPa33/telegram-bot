"""Private, read-only price coverage of the owner's actual active stock."""
import os
from collections import Counter
from fastapi import HTTPException
from sqlalchemy import select, text
from app.models import Part, Vehicle, Category, now
from app.services.price_guidance import guidance, oem

def permitted(owner):
    # Fail closed when several platform directors exist. Never infer an owner
    # from a company role, email, or a client-controlled field.
    ids = {v.strip() for v in os.getenv('WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS','').split(',') if v.strip()}
    explicit = os.getenv('WAREHOUSE_PRICE_AUDIT_OWNER_ID','').strip()
    return bool(owner and owner.id in ids and owner.id == (explicit or (next(iter(ids)) if len(ids)==1 else '')))

def require_private(owner):
    if not permitted(owner):
        raise HTTPException(404, 'Запис не знайдено')

def donors(db, owner):
    return [dict(id=v.id, number=v.number, manufacturer=v.manufacturer, model=v.model, year=v.year)
            for v in db.scalars(select(Vehicle).where(Vehicle.account_id==owner.id,
                Vehicle.archived.is_(False)).order_by(Vehicle.number.desc()).limit(1000))]

def run(db, owner, vehicle_id):
    from app.services.inventory import owned
    require_private(owner)
    vehicle = owned(db, Vehicle, vehicle_id, owner.id)
    db.execute(text("SET LOCAL statement_timeout='12000ms'"))
    parts = list(db.scalars(select(Part).where(Part.account_id==owner.id,
        Part.vehicle_id==vehicle.id, Part.archived.is_(False),
        Part.assortment_enabled.is_(True), Part.quantity>0).order_by(Part.id).limit(1001)))
    if len(parts)>1000:
        raise HTTPException(422, 'Аудит одного авто підтримує до 1000 активних складських позицій')
    categories = dict(db.execute(select(Category.id, Category.name).where(Category.account_id==owner.id)).all())
    stamp = now()
    market = {}
    for start in range(0,len(parts),100):
        market.update(guidance(db,parts[start:start+100],owner.id,now=stamp))
    levels=Counter()
    reasons=Counter()
    result=[]
    for part in parts:
        row=market[part.id]
        level=row['level']
        levels[level]+=1
        why=list(row.get('reasons',{}))
        if level=='D' and not why: why=['no_accepted_offer']
        if level in ('C','D'):
            reasons.update(set(why))
        cat=categories.get(part.category_id,'')
        sub=categories.get(part.subcategory_id,'')
        result.append(dict(id=part.id,name=part.name,oem=part.oem_number,
            article=part.article_number,condition=part.condition,
            category=cat,subcategory=sub,
            category_unresolved=not cat or not sub or 'потребує уточнення' in (cat+' '+sub).casefold(),
            own_price=part.selling_price is not None,level=level,
            offer_count=row.get('offer_count',0),example_count=row.get('example_count',0),
            reasons=why,truncated=bool(row.get('truncated')),
            cohorts=[dict(currency=c['currency'],level=c['level'],match=c['match'],
                offer_count=c['offer_count'],median=c.get('median')) for c in row.get('cohorts',[])],
            examples=[dict(currency=e['currency'],amount=e['amount'],oem=e.get('oem'),
                differences=e.get('differences',[])) for e in row.get('examples',[])]))
    total=len(parts)
    exact=levels['A']+levels['B']
    covered=exact+levels['C']
    pct=lambda n: round(100*n/total,2) if total else None
    return dict(vehicle_id=vehicle.id,number=vehicle.number,scope='active_stock_positions',
        generated_at=stamp.isoformat(),total=total,with_oem=sum(bool(oem(p.oem_number)) for p in parts),
        with_article=sum(bool((p.article_number or '').strip()) for p in parts),
        with_own_price=sum(r['own_price'] for r in result),
        category_unresolved=sum(r['category_unresolved'] for r in result),
        levels={k:levels[k] for k in ('A','B','C','D')},exact=exact,covered=covered,
        exact_percent=pct(exact),coverage_percent=pct(covered),
        recommended_percent=pct(levels['A']),truncated=any(r['truncated'] for r in result),
        reasons=dict(reasons),items=result,
        policy=next(iter(market.values()),{}).get('policy'))
