"""READ ONLY audit of the control vehicle (VOLVO XC60, donor 49). No writes; no personal data (no VIN, customers, contacts)."""
import base64, gzip, json, hashlib
from collections import Counter
from sqlalchemy import select, text, func
from sqlalchemy.orm import Session
from app.db import engine
from app.models import Vehicle, Part, DismantlingItem, Category
from app.models.aleto import AletoModel, AletoOffer, AletoApplication
from app.models.catalogue_contract import CatalogueContractSnapshot, CatalogueContractHead

out = {}
with Session(engine()) as db:
    db.execute(text("SET TRANSACTION READ ONLY"))
    cands = db.scalars(select(Vehicle).where(Vehicle.number == 49, func.lower(Vehicle.manufacturer) == "volvo")).all()
    out["candidates"] = [dict(id=v.id, model=v.model, year=v.year, archived=v.archived) for v in cands]
    v = next(v for v in cands if "xc60" in v.model.lower() and not v.archived)
    acc = v.account_id
    out["account"] = hashlib.sha256(acc.encode()).hexdigest()[:12]
    out["vehicle"] = dict(id=v.id, manufacturer=v.manufacturer, model=v.model, generation=v.generation, year=v.year, ktype=v.ktype,
                          engine=v.engine, engine_code=v.engine_code, fuel=v.fuel_type, drive=v.drive_type, transmission=v.transmission,
                          status=v.status, dismantling_v3_keys=sorted((v.dismantling_v3 or {}).keys()))
    cats = {c.id: c.name for c in db.scalars(select(Category).where(Category.account_id == acc))}
    parts = db.scalars(select(Part).where(Part.account_id == acc, Part.vehicle_id == v.id, Part.archived.is_(False))).all()
    out["parts"] = [dict(name=p.name, oem=p.oem_number or "", price=str(p.selling_price) if p.selling_price is not None else None, currency=p.currency,
                         category=cats.get(p.category_id, ""), subcategory=cats.get(p.subcategory_id, ""), condition=p.condition,
                         quantity=p.quantity, availability=p.availability, origin=(p.catalogue_origin or {}).get("source") if isinstance(p.catalogue_origin, dict) else None,
                         placement=bool(p.canonical_placement_id), oem_provenance=bool(p.oem_provenance)) for p in parts]
    items = db.scalars(select(DismantlingItem).where(DismantlingItem.account_id == acc, DismantlingItem.vehicle_id == v.id)).all()
    out["plan_items"] = dict(total=len(items), by_status=Counter(i.status for i in items), by_source=Counter(i.source for i in items),
                             included=sum(1 for i in items if i.included), with_part=sum(1 for i in items if i.part_id))
    pin = (v.dismantling_v3 or {}).get("catalogue_contract") or {}
    out["pin"] = {k: pin.get(k) for k in ("scope", "content_sha", "generator", "source_sha") if k in pin}
    heads = db.scalars(select(CatalogueContractHead).where(CatalogueContractHead.account_id == acc)).all()
    out["heads_in_account"] = len(heads)
    snap = None
    if pin.get("scope") and pin.get("content_sha"):
        snap = db.scalar(select(CatalogueContractSnapshot).where(CatalogueContractSnapshot.account_id == acc,
                         CatalogueContractSnapshot.scope == pin["scope"], CatalogueContractSnapshot.content_sha == pin["content_sha"]))
    if snap:
        p = snap.payload
        out["contract"] = dict(created_at=str(snap.created_at), source_sha=snap.source_sha, keys=sorted(p.keys()), extensions=p.get("extensions"),
                               types=[dict(id=t.get("canonical_type_id"), name=t.get("name_uk"), category=t.get("category"), subcategory=t.get("subcategory"),
                                           sources=t.get("sources"), oem=[dict(code=o.get("code"), source=o.get("source")) for o in t.get("oem", [])],
                                           unverified=t.get("unverified"), state=(t.get("constructive") or {}).get("state"),
                                           positions=len(t.get("positions") or []), market=t.get("market_offers")) for t in p.get("types", [])],
                               excluded=len(p.get("excluded") or []), unresolved=len(p.get("unresolved") or []))
    models = db.scalars(select(AletoModel).where(AletoModel.account_id == acc)).all()
    out["aleto_models"] = [dict(manufacturer=m.manufacturer, model=m.model) for m in models]
    out["aleto_offers"] = db.scalar(select(func.count()).select_from(AletoOffer).where(AletoOffer.account_id == acc))
    out["aleto_xc60_links"] = db.scalar(select(func.count()).select_from(AletoApplication).join(AletoModel,
        (AletoModel.id == AletoApplication.model_id) & (AletoModel.account_id == acc)).where(AletoApplication.account_id == acc, func.lower(AletoModel.model) == "xc60"))
    out["saved_aleto_match_exact"] = v.model.lower() == "xc60"
    out["accounts_with_aleto"] = db.scalar(select(func.count(func.distinct(AletoOffer.account_id))))
    db.rollback()
print("AUDIT64:" + base64.b64encode(gzip.compress(json.dumps(out, ensure_ascii=False, default=str).encode())).decode())
