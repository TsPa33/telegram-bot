"""«Взнати ціни» for one stock part: used market and new original, in one call. Selling prices are never changed."""
from fastapi import APIRouter
from pydantic import Field

from app.api.routes import DB, Auth
from app.api.secure_route import SecureRoute
from app.permissions import require_permission
from app.schemas import Input
from app.services import price_lookup

router = APIRouter(route_class=SecureRoute, prefix="/api/v1", tags=["Price lookup"])


class LookupInput(Input):
    refresh: bool = Field(default=False, description="ask for a new search although a current answer exists")


@router.post("/parts/{id}/price-lookup")
def ask(id: str, data: LookupInput, db: DB, who: Auth):
    """Starts what is missing and answers at once with what is known. Poll GET while ``refresh_after`` is set."""
    require_permission(who, "inventory.view", "catalog.view")
    result = price_lookup.lookup(db, who, id, refresh=data.refresh)
    db.commit()
    return result


@router.get("/parts/{id}/price-lookup")
def read(id: str, db: DB, who: Auth):
    require_permission(who, "inventory.view", "catalog.view")
    result = price_lookup.lookup(db, who, id, start=False)
    db.commit()
    return result
