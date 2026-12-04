from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from app.api.catalogue import DB, Auth
from app.api.secure_route import SecureRoute
from app.models import Vehicle
from app.services import vehicle_removal as service
from app.services.entitlements import owner
from app.services.inventory import owned

router = APIRouter(route_class=SecureRoute, tags=["Vehicles"])


class RemovalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: Literal[True]


@router.get("/api/v1/vehicles/{id}/removal")
def removal_preview(id: str, db: DB, who: Auth):
    owner(who)
    return {**service.preview(db, owned(db, Vehicle, id, who.workspace_account_id)),
            "test_purge_available": "vehicles.delete" in who.permissions}


@router.post("/api/v1/vehicles/{id}/removal")
def removal(id: str, data: RemovalInput, db: DB, who: Auth):
    owner(who)
    result = service.remove(db, id, who.workspace_account_id)
    db.commit()
    return result
