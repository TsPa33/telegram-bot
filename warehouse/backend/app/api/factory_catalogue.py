"""Factory catalogue of one vehicle: a read-only pilot over saved vehicle data. Off unless the workspace is in the pilot list."""
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response

from app.api.catalogue import DB, Auth
from app.api.secure_route import SecureRoute
from app.models import Vehicle
from app.partsbond import media, service
from app.services.catalogue_import import platform_admin
from app.services.inventory import owned

router = APIRouter(route_class=SecureRoute, prefix="/api/v1/vehicles/{id}/factory-catalogue", tags=["Factory catalogue"])
NONE = "Для цього автомобіля немає заводського каталогу"


def opened(db, who, id):
    vehicle = owned(db, Vehicle, id, who.workspace_account_id)
    root = service.folder(who.workspace_account_id)
    return vehicle, root, service.load(root, vehicle.vin) if root else None


def required(db, who, id):
    vehicle, root, data = opened(db, who, id)
    if data is None:
        raise HTTPException(404, NONE)
    return vehicle, root, data


@router.get("")
def overview(id: str, db: DB, who: Auth):
    vehicle, _, data = opened(db, who, id)
    if data is None:
        return dict(available=False)
    return service.summary(data, vehicle, can_edit="vehicles.edit" in who.permissions, admin=platform_admin(who.user))


@router.get("/nodes/{node_id}")
def node(id: str, node_id: str, db: DB, who: Auth):
    _, root, data = required(db, who, id)
    found = service.node_view(data, node_id, root, platform_admin(who.user))
    if found is None:
        raise HTTPException(404, "Вузол каталогу не знайдено")
    return found


@router.get("/search")
def search(id: str, db: DB, who: Auth, q: Annotated[str, Query(min_length=3, max_length=80)]):
    return service.search(required(db, who, id)[2], q, admin=platform_admin(who.user))


@router.get("/plan")
def plan(id: str, db: DB, who: Auth, q: Annotated[str, Query(max_length=80)] = "", category: Annotated[str, Query(max_length=120)] = "",
         status: Annotated[str, Query(max_length=30)] = "", priced: bool = False, offset: Annotated[int, Query(ge=0, le=20000)] = 0, limit: Annotated[int, Query(ge=1, le=200)] = 100):
    return service.plan_view(required(db, who, id)[2], q=q, category=category, status=status, priced=priced, offset=offset, limit=limit)


@router.get("/image")
def image(id: str, db: DB, who: Auth):
    _, root, data = required(db, who, id)
    raw = service.image_bytes(root, data)
    if raw is None:
        raise HTTPException(404, "Зображення недоступне")
    return Response(raw, media_type="image/webp", headers={"Cache-Control": "private, no-store"})


@router.get("/nodes/{node_id}/diagram")
def diagram(id: str, node_id: str, db: DB, who: Auth):
    _, root, data = required(db, who, id)
    path = service.diagram_file(root, data["diagrams"].get(data["node_keys"].get(node_id)))
    if path is None:
        raise HTTPException(404, "Схему не збережено")
    return FileResponse(path, media_type=media.inspect(path.read_bytes())["media_type"], headers={"Cache-Control": "private, no-store"})
