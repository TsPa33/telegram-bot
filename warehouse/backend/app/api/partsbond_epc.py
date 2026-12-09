"""PartsBond in the ordinary «Додати автомобіль» form.

Reading what is saved is open to every account that may add vehicles: the factory data of a VIN are shared, the vehicles made
from them are not. Buying is limited to the accounts in ``WAREHOUSE_VIN_PARTSBOND_ACCOUNTS`` and to the CRM budget.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import Identity, identity
from app.api.secure_route import SecureRoute
from app.db import get_db
from app.schemas import VinResolutionInput
from app.partsbond.transport import CODES
from app.services import partsbond_epc as epc

router = APIRouter(prefix="/api/v1/vehicles/vin/partsbond", route_class=SecureRoute, tags=["PartsBond factory catalogue"])
DB = Annotated[Session, Depends(get_db)]
Auth = Annotated[Identity, Depends(identity)]


class PaidDecode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vin: str = Field(min_length=17, max_length=17)
    request_key: str = Field(min_length=16, max_length=80, pattern=r"^[A-Za-z0-9-]+$")
    confirmed: bool = Field(strict=True)


class StartCatalogue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vin: str = Field(min_length=17, max_length=17)
    vin_resolution: VinResolutionInput
    max_credits: int = Field(default=0, ge=0, le=5000, strict=True)
    allow_partial: bool = False


def require_create(who):
    from app.permissions import require_permission

    require_permission(who, "vehicles.create")


@router.get("/epc")
def catalogue_state(db: DB, who: Auth, response: Response, vin: str = Query(min_length=17, max_length=17)):
    require_create(who)
    response.headers["Cache-Control"] = "no-store"
    return epc.view(db, who, vin)


@router.post("/decode")
def paid_decode(body: PaidDecode, db: DB, who: Auth, response: Response):
    """The VIN answer of PartsBond for a VIN the shared catalogue does not know yet (80 credits by tariff)."""
    from app.services import vin_management as vm
    from app.services.vin_resolution import issue_context

    require_create(who)
    if not epc.paid_allowed(who):
        raise HTTPException(403, "Платний запит PartsBond недоступний для цього акаунта")
    if not body.confirmed:
        raise HTTPException(422, "Підтвердьте вартість запиту")
    vin = epc.vin_value(body.vin)
    latest = vm.latest_attempt(db, vin)
    if latest is not None and vm.successful_raw(latest) and latest.status in ("uncertain", "response_received"):
        vm.reprocess(db, vin, str(who.actor_id))         # the answer was received and paid: processed again without a request
        db.commit()
    else:
        try:
            # One click = at most one paid request. A previous refusal stays reserved in the budget; no automatic repeats.
            vm.paid(vin, str(who.actor_id), body.request_key, repeat=True)
        except HTTPException as error:
            db.expire_all()
            attempt = vm.latest_attempt(db, vin)
            if attempt is None or attempt.vehicle.get("request_id") != body.request_key:
                raise                                     # nothing was sent: budget, limit, a request already running
            code = attempt.vehicle.get("provider_code")
            if attempt.status == "refused" and code == 5:
                raise HTTPException(409, "Сервіс тимчасово недоступний") from None
            if attempt.status == "refused":
                raise HTTPException(409, "PartsBond: " + CODES.get(code, f"код {code}")) from None
            if attempt.status == "uncertain":
                raise HTTPException(409, "Відповідь PartsBond не отримано. Можна повторити запит") from None
            raise HTTPException(409, error.detail) from None
    from app.services import vehicle_images
    vehicle_images.capture_later(vin)               # the picture named in the answer just saved; no further paid request
    decoded = vm.local_decode(db, who, vin)
    response.headers["Cache-Control"] = "no-store"
    return {**decoded, "resolution_context": issue_context(decoded, who), "partsbond": epc.view(db, who, vin)}


@router.post("/epc")
def start_catalogue(body: StartCatalogue, db: DB, who: Auth, response: Response):
    """Load the missing part of the factory catalogue (paid accounts) and form the package of the chosen modification."""
    from app.permissions import require_permission
    from app.services import vin_resolution
    from app.services.unified_catalogue import CatalogueAdapter

    require_permission(who, "vehicles.create", "catalog.view")
    vin = epc.vin_value(body.vin)
    resolution = body.vin_resolution
    if not resolution.choice:
        raise HTTPException(422, "Оберіть модифікацію автомобіля")
    context = vin_resolution.trusted_context(resolution.context, who, vin)
    candidate, _ = vin_resolution.selected_candidate(CatalogueAdapter(), context, resolution.clarifications, resolution.choice, who)
    response.headers["Cache-Control"] = "no-store"
    return epc.start(db, who, vin, candidate, max_credits=body.max_credits, allow_partial=body.allow_partial)

