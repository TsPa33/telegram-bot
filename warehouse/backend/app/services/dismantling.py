"""Local donor workflow. Only an explicit receipt calls the existing stock ledger."""
import json
from pathlib import Path
from fastapi import HTTPException
from sqlalchemy import select, func, or_, and_

from app.models import Account, Category, DismantlingItem, Operation, Part, Vehicle, now
from app.schemas import StockInput
from app.services.inventory import owned, record, snapshot, stock
from app.services.unified_catalogue import has_plan_state

CATALOG = json.loads((Path(__file__).resolve().parents[1] / "data/dismantling_catalog.json").read_text())


def start(db, vehicle_id, account_id):
    vehicle = owned(db, Vehicle, vehicle_id, account_id, lock=True, active=True)
    if has_plan_state(vehicle):
        return {'created':0,'existing':db.scalar(select(func.count()).select_from(DismantlingItem).where(DismantlingItem.vehicle_id==vehicle_id,DismantlingItem.account_id==account_id)),'status':vehicle.status}
    existing = set(db.execute(select(DismantlingItem.source,DismantlingItem.catalog_key).where(
        DismantlingItem.vehicle_id == vehicle_id,DismantlingItem.account_id == account_id)).all())
    before = snapshot(vehicle)
    created = 0
    from app.services.dismantling_catalog import imported_types
    types=[]
    for category in CATALOG['categories']:
        for sub in category['subcategories']:
            for key,name,position in sub['parts']:
                types.append(dict(source=CATALOG['version'],catalog_key=key,category_key=category['key'],
                    category_name=category['name'],subcategory_key=sub['key'],subcategory_name=sub['name'],name=name,position=position))
    types.extend(imported_types(db,account_id,vehicle))
    from app.services.aleto_catalog import potential_types
    types.extend(potential_types(db, vehicle, account_id))
    for item in types:
        if (item['source'],item['catalog_key']) not in existing:
            db.add(DismantlingItem(account_id=account_id,vehicle_id=vehicle_id,**item))
            created+=1
    if vehicle.status == 'planned':
        vehicle.status = 'dismantling'
    if created or before['status'] != vehicle.status:
        record(db, account_id, vehicle, 'dismantling_start',
               f'Локальний базовий список: додано {created}; комплектацію не підтверджено', before)
    return {'created': created, 'existing': len(existing), 'status': vehicle.status}


def listing(db, vehicle_id, account_id):
    vehicle = owned(db, Vehicle, vehicle_id, account_id)
    rows = list(db.scalars(select(DismantlingItem).where(DismantlingItem.account_id == account_id,
        DismantlingItem.vehicle_id == vehicle_id).order_by(DismantlingItem.category_name,
        DismantlingItem.subcategory_name, DismantlingItem.name, DismantlingItem.position)))
    parts = {p.id:p for p in db.scalars(select(Part).where(Part.account_id == account_id, Part.vehicle_id == vehicle_id))}
    items = []
    for row in rows:
        part = parts.get(row.part_id)
        items.append({**snapshot(row), 'stock': ({**snapshot(part), 'available_quantity': part.available_quantity} if part else None)})
    sold = db.scalar(select(func.coalesce(func.sum(
        Operation.before['quantity'].as_integer() - Operation.after['quantity'].as_integer()), 0)).where(
        Operation.account_id == account_id, Operation.vehicle_id == vehicle_id, Operation.type == 'sale'))
    return {'items': items, 'status': vehicle.status, 'archived': vehicle.archived,
            'potential_positions': len(rows),
            'dismantled_positions': sum(r.status == 'dismantled' or r.received_at is not None for r in rows),
            'received_positions': sum(r.received_at is not None for r in rows),
            'stock_positions': sum(not p.archived and p.quantity > 0 for p in parts.values()),
            'stock_units': sum(p.quantity for p in parts.values() if not p.archived),
            'sold_units': sold}


CATEGORY_CHANGED = 'Категорію змінено або архівовано. Перевірте каталог перед оприбуткуванням.'


def category_node(db, account_id, source, key, name, kind, parent_id=None, *, reason="Категорія локального розбору при явному оприбуткуванні", reuse_name=False):
    if source == 'aleto.v1' and kind in ('category', 'subcategory'):
        # Reuse the merged reference dictionary, preserving existing category IDs.
        node_id = key.split(':')[-1]
        node = owned(db, Category, node_id, account_id, active=True)
        if node.kind != kind or node.parent_id != parent_id:
            raise HTTPException(409, 'Ієрархію довідника Aleto змінено')
        return node
    if len(key)>200:
        from hashlib import sha256
        key='key-sha256:'+sha256(key.encode()).hexdigest()
    node = db.scalar(select(Category).where(Category.account_id == account_id,
        Category.source == source, Category.external_key == key))
    if node:
        if node.archived or node.kind != kind or node.parent_id != parent_id:
            raise HTTPException(409, CATEGORY_CHANGED)
        return node
    if reuse_name and name:
        # Deterministic: the oldest active sibling with the same name. A result that
        # depends on how many equal names exist at this moment made a category tree
        # that was valid for one receipt conflict with the next one.
        match = db.scalar(select(Category).where(Category.account_id==account_id,
            Category.kind==kind,Category.parent_id==parent_id,Category.archived.is_(False),
            func.lower(Category.name)==name.lower()).order_by(Category.created_at,Category.id).limit(1))
        if match is not None:
            return match
    node = Category(account_id=account_id, source=source, external_key=key, name=name,
                    kind=kind, parent_id=parent_id)
    db.add(node)
    record(db, account_id, node, 'category_import', reason, {})
    return node


def _stored_key(key):
    if len(key) > 200:
        from hashlib import sha256
        return 'key-sha256:' + sha256(key.encode()).hexdigest()
    return key


def _keyed_node(db, account_id, source, key):
    return db.scalar(select(Category).where(Category.account_id == account_id,
        Category.source == source, Category.external_key == _stored_key(key)))


def _parent_node(db, account_id, node, kind):
    parent = db.get(Category, node.parent_id) if node.parent_id else None
    if parent is None or parent.account_id != account_id or parent.archived or parent.kind != kind:
        raise HTTPException(409, CATEGORY_CHANGED)
    return parent


def category_chain(db, account_id, source, category_key, category, subcategory_key, subcategory,
                   leaf_key, leaf_name, *, reuse_root=False, reuse_sub=False):
    """Resolve category -> subcategory -> part node once, for one receipt.

    A node that is already stored under its key keeps its stored ancestors. The
    path is therefore never recomputed from names, so the same base key cannot
    conflict with itself after another equally named category appears. Archived or
    retyped nodes still stop the receipt: the user's catalogue decisions are kept.
    """
    leaf = _keyed_node(db, account_id, source, leaf_key)
    if leaf is not None:
        if leaf.archived or leaf.kind != 'part':
            raise HTTPException(409, CATEGORY_CHANGED)
        # Older imports filed many part nodes directly under one shared category,
        # without a subcategory. That stored placement is a valid catalogue state:
        # keep it instead of demanding the path the current catalogue would build.
        parent = db.get(Category, leaf.parent_id) if leaf.parent_id else None
        if parent is None or parent.account_id != account_id or parent.archived:
            raise HTTPException(409, CATEGORY_CHANGED)
        if parent.kind == 'category':
            return parent, None, leaf
        if parent.kind != 'subcategory':
            raise HTTPException(409, CATEGORY_CHANGED)
        return _parent_node(db, account_id, parent, 'category'), parent, leaf
    sub_key = 'subcategory:' + category_key + ':' + subcategory_key
    if source == 'aleto.v1':
        sub = owned(db, Category, sub_key.split(':')[-1], account_id, active=True)
        if sub.kind != 'subcategory':
            raise HTTPException(409, 'Ієрархію довідника Aleto змінено')
        root = _parent_node(db, account_id, sub, 'category')
    else:
        sub = _keyed_node(db, account_id, source, sub_key)
        if sub is not None:
            if sub.archived or sub.kind != 'subcategory':
                raise HTTPException(409, CATEGORY_CHANGED)
            root = _parent_node(db, account_id, sub, 'category')
        else:
            root = category_node(db, account_id, source, 'category:' + category_key, category,
                                 'category', reuse_name=reuse_root)
            sub = category_node(db, account_id, source, sub_key, subcategory, 'subcategory',
                                root.id, reuse_name=reuse_sub)
    leaf = category_node(db, account_id, source, leaf_key, leaf_name, 'part', sub.id)
    return root, sub, leaf


def receipt(db, row, data, account_id, *, confirmed=False):
    from app.services.catalogue_contract import KEY as CONTRACT_KEY, pinned_for, receive_origin
    origin = (row.plan_v3 or {}).get(CONTRACT_KEY)
    if origin and not pinned_for(owned(db, Vehicle, row.vehicle_id, account_id), row):
        raise HTTPException(409, 'Марку або модель автомобіля змінено після створення плану. Поверніть їх у картці автомобіля')
    if row.part_id:
        linked = owned(db, Part, row.part_id, account_id)
        if linked.inventory_origin == 'virtual_donor':
            raise HTTPException(409, 'Віртуальна позиція вже врахована; змініть місце зберігання без повторного надходження')
    # Durable workflow marker, independent of current stock, sale, archive or reload.
    if row.received_at is not None:
        return False
    from app.services.master_parts_managed import master_ref, receipt_allowed
    if master_ref(row) and not receipt_allowed(db.get(Vehicle,row.vehicle_id),row,data.quantity):
        raise HTTPException(409,'Позиція Master потребує актуальної модифікації та однієї фізичної одиниці')
    from app.services.assemblies import assert_uncontained_item
    assert_uncontained_item(db,row,account_id)
    if row.plan_v3 and (row.plan_v3.get('inspection')!='present' or row.status!='dismantled'):
        raise HTTPException(409,'План v3: потрібні окремі підтвердження наявності та демонтажу')
    if not row.included or (not confirmed and row.status != 'dismantled'):
        raise HTTPException(409, 'Оприбутковувати можна лише включені та підтверджені демонтовані деталі.')
    # Same account lock as existing category import: no duplicated category tree.
    db.scalar(select(Account).where(Account.id == account_id).with_for_update())
    category, subcategory = row.category_name, row.subcategory_name
    category_key, subcategory_key, leaf_key = row.category_key, row.subcategory_key, 'part:'+row.catalog_key
    reuse_root = reuse_sub = False
    if origin:
        from app.services.catalogue_format import digest

        category, subcategory = origin['category'], origin['subcategory']
        category_key, subcategory_key = digest(category), digest(subcategory)
        reuse_root = reuse_sub = True
    elif row.source == 'carpot.catalogue.v1':
        from hashlib import sha256
        from app.services.catalogue_format import digest
        from app.services.dismantling_source_navigation import receipt_path
        vehicle = owned(db,Vehicle,row.vehicle_id,account_id)
        legacy_key = leaf_key if len(leaf_key)<=200 else 'key-sha256:'+sha256(leaf_key.encode()).hexdigest()
        legacy_part = db.scalar(select(Part.id).join(Category,Category.id==Part.checklist_category_id)
                                .where(Part.account_id==account_id,Part.vehicle_id==row.vehicle_id,
                                       Category.account_id==account_id,Category.source==row.source,
                                       Category.external_key==legacy_key).limit(1))
        if legacy_part is None:
            category, subcategory = receipt_path(db, vehicle, row)
        if category != row.category_name:
            category_key = 'oracle:'+digest(category.casefold())
        if (category,subcategory) != (row.category_name,row.subcategory_name):
            subcategory_key = 'oracle:'+digest((subcategory or '').casefold())
            leaf_key = 'oracle-receipt:'+digest([row.catalog_key,category_key,subcategory_key])
        reuse_root = category_key != row.category_key
        reuse_sub = subcategory_key != row.subcategory_key
    name = (row.name + (' · '+row.position if row.position else ''))[:200]
    root, sub, leaf = category_chain(db, account_id, row.source, category_key, category,
                                     subcategory_key, subcategory, leaf_key, name,
                                     reuse_root=reuse_root, reuse_sub=reuse_sub)
    part = db.scalar(select(Part).where(Part.account_id == account_id, Part.vehicle_id == row.vehicle_id,
                                      Part.checklist_category_id == leaf.id).with_for_update())
    before = snapshot(row)
    if part:
        if part.archived:
            raise HTTPException(409, 'Пов’язану складську позицію архівовано. Відновіть її у складі.')
        # Re-link a pre-existing receipt (e.g. workflow state restored separately).
        previous = db.scalar(select(Operation).where(Operation.account_id == account_id,
            Operation.part_id == part.id, Operation.type == 'receipt').order_by(Operation.created_at).limit(1))
        if previous:
            row.part_id, row.received_at, row.status = part.id, previous.created_at, 'dismantled'
            row.quantity = previous.after['quantity'] - previous.before['quantity']
            row.condition = part.condition
            record(db, account_id, row, 'dismantling_receipt', 'Знайдено вже виконане надходження; без зміни залишку', before)
            return False
        if part.quantity:
            raise HTTPException(409, 'Позиція вже має залишок. Перевірте складські операції.')
    else:
        part = Part(account_id=account_id, vehicle_id=row.vehicle_id, name=name,
                    category_id=root.id, subcategory_id=sub.id if sub is not None else None,
                    checklist_category_id=leaf.id)
        db.add(part)
        record(db, account_id, part, 'part_create', 'Позиція розбору перед явним надходженням', {})
    if origin:
        receive_origin(part, origin, db.get(Vehicle, row.vehicle_id))
    else:
        from app.services.auto_oem import receipt_oem
        receipt_oem(db,row,part)
    from app.services.plan_item_binding import active_binding
    vehicle = db.get(Vehicle, row.vehicle_id)
    binding = active_binding(vehicle, row.id) if vehicle else None
    source_at_receipt = {key: binding[key] for key in (
        'source_modification_id', 'product_id', 'snapshot_sha', 'manufacturer_id'
    )} if binding else None
    part_before = snapshot(part)
    if data.condition is not None:
        part.condition = data.condition
    elif row.condition is not None:
        part.condition = row.condition
    elif row.status == 'damaged':
        part.condition = 'damaged'
    if data.location:
        part.location = data.location
    if data.selling_price is not None:
        if part.currency != 'UAH':
            raise HTTPException(409,'Оновлюйте ціну цієї позиції разом із валютою у складі')
        part.selling_price = data.selling_price
    if snapshot(part) != part_before:
        record(db, account_id, part, 'part_update', 'Параметри підтвердженого надходження з розбору', part_before)
    stock(db, part, StockInput(type='receipt', quantity=data.quantity,
                              reason=f'Розбір: {row.source}/{row.catalog_key}'), account_id)
    row.part_id, row.received_at = part.id, now()
    row.status, row.quantity, row.condition = 'dismantled', data.quantity, part.condition
    record(db, account_id, row, 'dismantling_receipt', 'Явно оприбутковано через складське надходження', before,
           after_extra={'catalogue_binding_at_receipt': source_at_receipt} if source_at_receipt else None)
    return True


def actions(db, vehicle_id, account_id, data):
    owned(db, Vehicle, vehicle_id, account_id, lock=True, active=True)
    rows = list(db.scalars(select(DismantlingItem).where(DismantlingItem.account_id == account_id,
        DismantlingItem.vehicle_id == vehicle_id, DismantlingItem.id.in_(data.ids))
        .order_by(DismantlingItem.id).with_for_update()))
    if len(rows) != len(data.ids):
        raise HTTPException(404, 'Пункт розбору не знайдено')
    if data.action!='receipt' and any(row.plan_v3 for row in rows):raise HTTPException(409,'Для рішень плану v3 використайте керований workflow')
    # Validate the entire batch before changing anything; transaction covers all rows.
    if data.action == 'dismantled' and any(not row.included for row in rows):
        raise HTTPException(409,'Спочатку поверніть деталь до плану розбору')
    if data.action != 'receipt' and any(row.received_at is not None for row in rows):
        raise HTTPException(409, 'Уже оприбутковані деталі змінюйте через складські операції.')
    if data.action == 'receipt' and any((not row.included or row.status != 'dismantled') and row.received_at is None for row in rows):
        raise HTTPException(409, 'Вибрані деталі мають бути включені та підтверджені демонтованими.')
    if (data.action == 'receipt' and any('catalogue_contract' in (row.plan_v3 or {}) for row in rows)
            and 'quantity' not in data.model_fields_set):
        raise HTTPException(422, 'Укажіть фактичну кількість перед оприбуткуванням')
    updated = 0
    for row in rows:
        if data.action == 'receipt':
            updated += int(receipt(db, row, data, account_id))
        elif row.status != data.action:
            before = snapshot(row)
            row.status = data.action
            if data.action == 'damaged':
                row.condition = 'damaged'
            record(db, account_id, row, 'dismantling_status', 'Зміна перевірки; складський залишок не змінено', before)
            updated += 1
    return {'updated': updated, 'skipped': len(rows) - updated, 'total': len(rows)}


def scope_query(vehicle_id,account_id,*,source=None,category_key=None,subcategory_key=None,q=''):
    stmt=select(DismantlingItem).where(DismantlingItem.vehicle_id==vehicle_id,DismantlingItem.account_id==account_id)
    for name,value in [('source',source),('category_key',category_key),('subcategory_key',subcategory_key)]:
        if value is not None:stmt=stmt.where(getattr(DismantlingItem,name)==value)
    if q.strip():
        stmt=stmt.where(or_(*[func.lower(getattr(DismantlingItem,k)).contains(q.strip().lower(),autoescape=True)
                             for k in ['name','position','category_name','subcategory_name']]))
    return stmt


def selection_digest(action,ids):
    from hashlib import sha256
    return sha256((action+'|'+','.join(sorted(ids))).encode()).hexdigest()


def workspace(db,vehicle_id,account_id,*,offset=0,limit=100,visibility='all',**scope):
    vehicle=owned(db,Vehicle,vehicle_id,account_id)
    base=scope_query(vehicle_id,account_id)
    rows=base.subquery()
    totals=db.execute(select(func.count(),func.count().filter(rows.c.included),
        func.count().filter(~rows.c.included),func.count().filter(or_(rows.c.status=='dismantled',rows.c.received_at.is_not(None))),
        func.count().filter(rows.c.received_at.is_not(None))).select_from(rows)).one()
    group_cols=['source','category_key','category_name','subcategory_key','subcategory_name']
    hierarchy=[dict(zip(group_cols+['total','included'],row)) for row in db.execute(select(
        *[getattr(rows.c,k) for k in group_cols],func.count(),func.count().filter(rows.c.included))
        .select_from(rows).group_by(*[getattr(rows.c,k) for k in group_cols]).order_by(rows.c.category_name,rows.c.subcategory_name))]
    selected=scope_query(vehicle_id,account_id,**scope)
    if visibility!='all':selected=selected.where(DismantlingItem.included.is_(visibility=='included'))
    filtered=selected.subquery()
    total=db.scalar(select(func.count()).select_from(filtered))
    eligible=scope_query(vehicle_id,account_id,**scope).where(DismantlingItem.included.is_(True),DismantlingItem.received_at.is_(None)).subquery()
    mark_count,receipt_count=db.execute(select(func.count().filter(eligible.c.status!='dismantled'),
        func.count().filter(eligible.c.status=='dismantled')).select_from(eligible)).one()
    tokens={}
    for action,condition in [('receipt',eligible.c.status=='dismantled'),('dismantled',eligible.c.status!='dismantled')]:
        candidate_ids=list(db.scalars(select(eligible.c.id).where(condition).order_by(eligible.c.id).limit(1001)))
        tokens['receipt' if action=='receipt' else 'mark']=selection_digest(action,candidate_ids)
    page=list(db.scalars(selected.order_by(DismantlingItem.category_name,DismantlingItem.subcategory_name,
        DismantlingItem.name,DismantlingItem.position,DismantlingItem.id).offset(offset).limit(limit)))
    ids=[row.part_id for row in page if row.part_id]
    parts={p.id:p for p in db.scalars(select(Part).where(Part.account_id==account_id,Part.id.in_(ids)))} if ids else {}
    add_ids=list(db.scalars(scope_query(vehicle_id,account_id).with_only_columns(DismantlingItem.id).where(DismantlingItem.included.is_(True),DismantlingItem.received_at.is_(None)).order_by(DismantlingItem.id).limit(10001)))
    stock_positions=db.scalar(select(func.count(Part.id)).where(Part.account_id==account_id,Part.vehicle_id==vehicle_id,Part.archived.is_(False),Part.quantity>0))
    return {'stock_positions':stock_positions,'add_count':len(add_ids),'add_token':selection_digest('add',add_ids),'contract_version':2,'items':[{**snapshot(row),'stock':snapshot(parts[row.part_id]) if row.part_id in parts else None} for row in page],
        'total':total,'offset':offset,'limit':limit,'hierarchy':hierarchy,'status':vehicle.status,'archived':vehicle.archived,
        'counts':dict(zip(['total','included','excluded','dismantled','received'],totals)),
        'scope_counts':{'mark':mark_count,'receipt':receipt_count},'scope_tokens':tokens}


def change_plan(db,vehicle_id,account_id,data):
    owned(db,Vehicle,vehicle_id,account_id,lock=True,active=True)
    stmt=scope_query(vehicle_id,account_id,source=data.source,category_key=data.category_key,subcategory_key=data.subcategory_key)
    if data.ids is not None:stmt=stmt.where(DismantlingItem.id.in_(data.ids))
    rows=list(db.scalars(stmt.order_by(DismantlingItem.id).with_for_update()))
    if data.ids is not None and len(rows)!=len(data.ids):raise HTTPException(404,'Пункт плану не знайдено')
    if any(row.plan_v3 for row in rows):raise HTTPException(409,'Виключення v3 потребує окремої причини та перевірки історії')
    updated=0
    for row in rows:
        if row.included!=data.included:
            before=snapshot(row);row.included=data.included
            record(db,account_id,row,'dismantling_plan','Змінено лише план; статус і склад не змінено',before)
            updated+=1
    return {'updated':updated,'total':len(rows)}


def batch(db,vehicle_id,account_id,data):
    owned(db,Vehicle,vehicle_id,account_id,lock=True,active=True)
    stmt=scope_query(vehicle_id,account_id,source=data.source,category_key=data.category_key,subcategory_key=data.subcategory_key,q=data.q)
    stmt=stmt.where(DismantlingItem.included.is_(True),DismantlingItem.received_at.is_(None))
    stmt=stmt.where(DismantlingItem.status=='dismantled' if data.action=='receipt' else DismantlingItem.status!='dismantled')
    rows=list(db.scalars(stmt.order_by(DismantlingItem.id).limit(1001).with_for_update()))
    if len(rows)>1000:raise HTTPException(422,'Звузьте категорію або пошук: не більше 1000 деталей за одну операцію')
    if not rows:return {'updated':0,'skipped':data.expected_count,'total':0}
    if len(rows)!=data.expected_count or selection_digest(data.action,[row.id for row in rows])!=data.selection_token:raise HTTPException(409,'Вибір змінився. Оновіть список і підтвердьте кількість знову.')
    # The same transaction and row locks as v1. No hidden chunking/partial receipts.
    from types import SimpleNamespace
    action=SimpleNamespace(**{**data.model_dump(),'ids':[r.id for r in rows],'model_fields_set':data.model_fields_set})
    return actions(db,vehicle_id,account_id,action)


def add_stock(db, vehicle_id, account_id, data):
    """One explicit user confirmation is the receipt authority, never a GET/checkbox.

    Lock ordering and durable received_at marker match the legacy workflow.
    An exact selection digest rejects stale or partly changed confirmations.
    """
    owned(db, Vehicle, vehicle_id, account_id, lock=True, active=True)
    stmt=scope_query(vehicle_id, account_id).where(
        DismantlingItem.included.is_(True), DismantlingItem.received_at.is_(None))
    rows=list(db.scalars(stmt.order_by(DismantlingItem.id).limit(10001).with_for_update()))
    if len(rows)>10000:
        raise HTTPException(422, 'Не більше 10 000 нових позицій за одне підтвердження')
    if not rows:
        return {'updated':0,'skipped':data.expected_count,'total':0}
    if len(rows)!=data.expected_count or selection_digest('add',[r.id for r in rows])!=data.selection_token:
        raise HTTPException(409,'Вибір змінився. Оновіть список і підтвердьте кількість знову.')
    if any('catalogue_contract' in (row.plan_v3 or {}) for row in rows):  # one fixed quantity for all is not a stated one
        raise HTTPException(422, 'Укажіть фактичну кількість перед оприбуткуванням')
    updated=sum(int(receipt(db,row,data,account_id,confirmed=True)) for row in rows)
    return {'updated':updated,'skipped':len(rows)-updated,'total':len(rows)}
