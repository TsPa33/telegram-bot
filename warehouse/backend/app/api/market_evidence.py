"""Shared market evidence: the platform view and the explicit catalogue refresh of one vehicle (Data Studio Stage 2)."""
from fastapi import APIRouter, HTTPException

from app.api.catalogue import DB, Auth
from app.api.secure_route import SecureRoute
from app.models import Vehicle
from app.permissions import require_permission
from app.services import market_evidence as evidence
from app.services.inventory import owned

router = APIRouter(route_class=SecureRoute, tags=["Market evidence"])


def platform(who):
    from app.services.catalogue_import import platform_admin

    if not platform_admin(who.user):
        raise HTTPException(403, "Ринкові докази доступні адміністрації платформи")


@router.get("/api/v1/platform/market-evidence")
def overview(db: DB, who: Auth):
    platform(who)
    return evidence.overview(db)


@router.post("/api/v1/platform/market-evidence/sync")
def sync(db: DB, who: Auth):
    platform(who)
    if evidence.settings()[0] is None:
        raise HTTPException(503, "Data Studio ще не підключено")
    return evidence.sync(db)


@router.get("/api/v1/vehicles/{id}/market-comparison")
def comparison(id: str, db: DB, who: Auth):
    """Aleto vs CarPot for one vehicle. Reads only; OEM from offers stays unconfirmed for the modification."""
    require_permission(who, "vehicles.view", "catalog.view")
    vehicle = owned(db, Vehicle, id, who.workspace_account_id)
    payload = evidence.pinned_payload(db, vehicle)
    return evidence.compare(db, vehicle, payload, (payload or {}).get("vehicle_profile"))


@router.post("/api/v1/vehicles/{id}/market-catalogue-refresh")
def refresh(id: str, db: DB, who: Auth):
    """Rebuild the pinned catalogue with the current source plan and market evidence.

    The same path as a refinement: rows a person touched stay as they are, untouched rows follow the new version, new
    positions are added to the dismantling plan (not to stock), nothing is deleted, the previous version stays pinned
    in history. A second call without new evidence changes nothing.
    """
    from app.services import constructive_catalogue as constructive, vin_resolution
    from app.services.catalogue_contract import KEY
    from app.services.unified_catalogue import CatalogueAdapter

    require_permission(who, "vehicles.view", "vehicles.edit", "dismantling.manage", "catalog.view")
    vehicle = owned(db, Vehicle, id, who.workspace_account_id, active=True)
    state = vehicle.dismantling_v3 or {}
    pin, identity = state.get(KEY), state.get("oracle_vehicle_identity")
    if not pin or pin.get("generator") != constructive.NAME:
        raise HTTPException(409, "Каталог цього авто створено попередньою версією; оновлення недоступне")
    if not identity:
        raise HTTPException(409, "Оберіть модифікацію автомобіля перед оновленням каталогу")
    _, envelope = vin_resolution.graph_preview(CatalogueAdapter(), identity)   # source request before any lock
    if not envelope:
        raise HTTPException(503, "Джерельний каталог недоступний. Збережений план не змінено")
    vehicle = constructive.lock(db, who, id)
    db.refresh(vehicle)
    result = constructive.refine(db, who, vehicle, {}, pin["content_sha"], envelope=envelope)
    db.commit()
    return dict(result, market_offers=len(evidence.offers_for(db, vehicle)))
