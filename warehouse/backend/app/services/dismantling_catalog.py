"""Explicit account-local import. No suppliers, compatibility inference or deletion."""
from fastapi import HTTPException
from sqlalchemy import select
from app.models import Account, DismantlingCatalogSource as Source, DismantlingCatalogType as Type
from app.services.inventory import record, snapshot

FIELDS=('catalog_key','category_key','category_name','subcategory_key','subcategory_name','name','position','applicability')


def import_catalog(db, account_id, data, dry_run=False):
    # Serialize account imports and existing category imports; no vehicle locks.
    if not dry_run:db.scalar(select(Account).where(Account.id==account_id).with_for_update())
    source=db.scalar(select(Source).where(Source.account_id==account_id,Source.source==data.source))
    existing={r.catalog_key:r for r in db.scalars(select(Type).where(Type.account_id==account_id,Type.source_id==source.id))} if source else {}
    # Existing keys not in the upload remain. Conflicting hierarchy names require
    # a complete consistent rename, not two names for one key within a source.
    combined={key:{k:getattr(row,k) for k in FIELDS} for key,row in existing.items()}
    combined.update({row.catalog_key:row.model_dump() for row in data.types})
    names={}
    for row in combined.values():
        for key,name in [(('cat',row['category_key']),row['category_name']),
                         (('sub',row['category_key'],row['subcategory_key']),row['subcategory_name'])]:
            if key in names and names[key]!=name:raise HTTPException(422,'Суперечливі назви ієрархії для однакового ключа')
            names[key]=name
    created=sum(row.catalog_key not in existing for row in data.types)
    updated=sum(row.catalog_key in existing and any(
        getattr(existing[row.catalog_key],key)!=value
        for key,value in row.model_dump().items()) for row in data.types)
    unchanged=len(data.types)-created-updated
    source_changed=source is not None and (
        source.provenance!=data.provenance or source.license_reference!=data.license_reference)
    result={'created':created,'updated':updated,'unchanged':unchanged,
            'total':len(combined),'dry_run':dry_run}
    if dry_run or (not created and not updated and not source_changed):return result
    before=snapshot(source) if source else {}
    if source is None:
        source=Source(account_id=account_id,source=data.source,provenance=data.provenance,license_reference=data.license_reference)
        db.add(source);db.flush()
    source.provenance,source.license_reference=data.provenance,data.license_reference
    for item in data.types:
        row=existing.get(item.catalog_key)
        if row is None:
            row=Type(account_id=account_id,source_id=source.id,**item.model_dump());db.add(row)
        elif any(getattr(row,key)!=value for key,value in item.model_dump().items()):
            for key,value in item.model_dump().items():setattr(row,key,value)
    record(db,account_id,source,'dismantling_catalog_import',f'Права підтверджено користувачем; нових {created}, оновлено {result["updated"]}; без зміни донорів/складу',before)
    return result


def _scope_identity(vehicle):
    from app.services.vin_resolution_policy import model_parts, normalized
    brand = normalized('manufacturer', vehicle.manufacturer)
    model, generations, _ = model_parts(vehicle.model)
    explicit = normalized('generation', vehicle.generation)
    if explicit and generations and explicit not in generations:
        return brand, model, set()
    if explicit:
        return brand, model, generations | {explicit}
    if generations:
        return brand, model, generations

    from app.services.master_parts_managed import enabled
    if enabled():
        from app.services.master_parts_reconciliation import REFERENCE_PROFILES, pinned_identity
        import json
        state = vehicle.dismantling_v3 or {}
        envelope = state.get('unified_catalogue') or {}
        saved = envelope.get('vehicle_basis') or {}
        saved_model, saved_generations, _ = model_parts(saved.get('model'))
        # A checksum-validated, reviewed source model ID proves the family;
        # a reference profile's model year is not a generation boundary.
        # This inference is for model-scoped catalogue additions only, never
        # exact OEM fitment or stock receipt authorization.
        if (saved.get('year') == vehicle.year
                and normalized('manufacturer', saved.get('manufacturer')) == brand
                and saved_model == model):
            try:
                source = pinned_identity(envelope)
            except (KeyError, TypeError, ValueError):
                return brand, model, set()
            families = []
            for reference in json.loads(REFERENCE_PROFILES.read_text(encoding='utf-8')):
                family = reference.get('family') or {}
                if (source['kind'] != reference.get('profile', {}).get('kind')
                        or source['model_id'] != family.get('oracle_model_id')
                        or brand != normalized('manufacturer', family.get('manufacturer'))
                        or model not in {model_parts(name)[0] for name in family.get('models', [])}
                        or not reference.get('sources')):
                    continue
                values = {normalized('generation', value) for value in family.get('generations', [])}
                values.discard(None)
                if values and (not saved_generations or saved_generations & values):
                    families.append(values)
            if families and all(values == families[0] for values in families):
                return brand, model, families[0]
    return brand, model, set()


def _matches_scope(applicability, vehicle, *, identity=None):
    if applicability is None:
        # Legacy imports remain account-wide in the existing legacy workflow.
        return True
    from app.services.vin_resolution_policy import model_parts, normalized
    brand, model, generations = identity if identity is not None else _scope_identity(vehicle)
    for entry in applicability:
        target_model, target_generations, _ = model_parts(entry['model'])
        if brand != normalized('manufacturer', entry['manufacturer']) or model != target_model:
            continue
        explicit = normalized('generation', entry.get('generation'))
        if explicit and target_generations and explicit not in target_generations:
            continue
        if explicit:
            target_generations = {explicit}
        if not target_generations or not generations.isdisjoint(target_generations):
            return True
    return False

def scoped_types(db,account_id,vehicle):
    """Explicit model associations only; never infer generation or confirmed fitment."""
    rows=db.execute(select(Type,Source).join(Source,Type.source_id==Source.id).where(
        Type.account_id==account_id,Source.account_id==account_id,
        ).order_by(Source.id,Type.catalog_key))
    identity = _scope_identity(vehicle)
    for row,source in rows:
        # SQLAlchemy JSON can store JSON null rather than SQL NULL; both mean legacy-wide.
        if row.applicability is not None and _matches_scope(row.applicability,vehicle,identity=identity):
            yield row,source



def import_summary(db, account_id):
    """Counts for the active warehouse only."""
    counts = {}
    rows = db.execute(select(Source.source, Type.applicability).join(
        Type, Type.source_id == Source.id).where(
        Source.account_id == account_id, Type.account_id == account_id))
    for source, applicability in rows:
        entry = counts.setdefault(source, dict(source_name=source, types=0, bindings=0))
        entry['types'] += 1
        entry['bindings'] += len(applicability or ())
    return dict(total=sum(entry['types'] for entry in counts.values()),
                bindings=sum(entry['bindings'] for entry in counts.values()),
                imports=[counts[key] for key in sorted(counts)])

def scoped_catalogue_digest(db,account_id,vehicle):
    from app.services.catalogue_format import digest
    rows=[[source.id,row.catalog_key,row.category_key,row.category_name,
           row.subcategory_key,row.subcategory_name,row.name,row.position,row.applicability]
          for row,source in scoped_types(db,account_id,vehicle)]
    return digest(rows) if rows else None


def imported_types(db,account_id,vehicle=None):
    identity = _scope_identity(vehicle) if vehicle is not None else None
    for row,source in db.execute(select(Type,Source).join(Source,Type.source_id==Source.id).where(
        Type.account_id==account_id,Source.account_id==account_id)):
        if vehicle is not None and not _matches_scope(row.applicability,vehicle,identity=identity):
            continue
        yield {'source':'local.'+source.id,**{key:getattr(row,key) for key in FIELDS if key!='applicability'}}
