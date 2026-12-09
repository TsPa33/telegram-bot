"""Staging staff gateway. The signed command is never a customer session."""
from dataclasses import dataclass
from datetime import datetime, timezone
import os
import time
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api import routes, team as team_api
from app.config import is_staging, vehicle_delete_enabled
from app.db import engine
from app.models import Account, Order, Part, Vehicle, now
from app.models.control_operations import nonce, receipt, test_vehicle, test_workspace
from app.schemas import PartInput, PriceInput, StockInput, VehicleInput
from app.services import control_peer as peer
from app.services import entitlements, pricing, team, vehicle_delete, vehicle_removal
from app.services.inventory import owned, snapshot

router = APIRouter()


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Command(Input):
    workspace_id: UUID | None
    actor_id: UUID
    role: str
    request_id: UUID
    action: str = Field(max_length=40)
    args: dict = Field(default_factory=dict)
    reason: str | None = Field(default=None, min_length=3, max_length=300)


class Page(Input):
    q: str = Field(default="", max_length=120)
    offset: int = Field(default=0, ge=0, le=100000)
    limit: int = Field(default=30, ge=1, le=50)
    archived: bool = False
    vehicle_id: UUID | None = None


class Change(Input):
    id: UUID
    version: str = Field(pattern="^[a-f0-9]{64}$")
    values: dict


class Preview(Input):
    ids: list[UUID] = Field(min_length=1, max_length=30)
    operation: str


class Confirm(Preview):
    preview_id: str = Field(max_length=4096)
    confirm: bool


class Profile(Input):
    name: str = Field(min_length=1, max_length=120)
    version: str = Field(pattern="^[a-f0-9]{64}$")


class WorkspaceAccess(Input):
    version: str = Field(pattern="^[a-f0-9]{64}$")
    is_active: bool


class Access(Input):
    id: UUID
    version: str = Field(pattern="^[a-f0-9]{64}$")
    is_active: bool
    role: str = Field(pattern="^(ADMIN|MANAGER)$")


class IntakeCall(Input):
    method: str = Field(pattern="^(GET|POST)$")
    path: str = Field(min_length=1, max_length=200, pattern=r"^/vehicles(/[A-Za-z0-9_-]+)*$")
    query: str = Field(default="", max_length=2000)
    headers: dict[str, str] = Field(default_factory=dict, max_length=3)


class Coverage(Input):
    ids: list[UUID] = Field(default_factory=list, max_length=200)


class VehicleChange(Input):
    id: UUID
    kind: str = Field(pattern="^(modification|refresh)$")
    modification: dict | None = None
    expected: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


def change_choice(change):
    from app.api.dismantling_v3 import ContractModification

    if (change.kind == "modification") != (change.modification is not None):
        raise HTTPException(422, "Оберіть нову модифікацію")
    return ContractModification.model_validate(change.modification) if change.modification is not None else None


@dataclass(frozen=True)
class StaffScope:
    workspace_account_id: str
    staff_id: str
    permissions: frozenset

    @property
    def actor_id(self):
        # Existing foreign keys require a local account reference. Operation metadata
        # and the independent receipt identify the platform staff member.
        return self.workspace_account_id

    @property
    def session(self):
        # Reused intake code binds its plan token to the caller's session. Staff have no
        # customer session, so bind to the staff member; this never matches a stored hash.
        return SimpleNamespace(token_hash="control-staff:" + self.staff_id)


# Only capabilities required by the reused intake functions. This is not an owner identity.
INTAKE_PERMISSIONS = frozenset({"vehicles.view", "vehicles.create", "vehicles.edit", "catalog.view", "dismantling.manage"})


def version(row):
    if isinstance(row, Account):
        return peer.digest([row.id, row.name, row.role, row.is_active, row.permissions])
    return peer.digest(snapshot(row))


def subset(row, fields):
    return {key: row[key] for key in fields if key in row}


VEHICLE_FIELDS = ("id", "manufacturer", "model", "year", "vin", "donor_id", "number", "generation",
                  "engine", "status", "archived", "registered_parts", "stock_positions", "version")
PART_FIELDS = ("id", "name", "vehicle_id", "oem_number", "article_number", "condition", "selling_price",
               "currency", "quantity", "reserved_quantity", "available_quantity", "archived", "version")


def items(db, workspace, action, values):
    p = Page.model_validate(values)
    model = Vehicle if action == "vehicles.list" else Part
    filters = []
    if p.vehicle_id:
        if model is not Part:
            raise HTTPException(422, "Фільтр доступний лише для складу")
        vehicle_id = str(p.vehicle_id)
        owned(db, Vehicle, vehicle_id, workspace)
        filters.append(Part.vehicle_id == vehicle_id)
    page = routes.listing(
        db, model, workspace, q=p.q, offset=p.offset, limit=p.limit,
        archived=p.archived, filters=filters, currency_aware=True,
    )
    fields = VEHICLE_FIELDS if model is Vehicle else PART_FIELDS
    stored = {
        item.id: item for item in db.scalars(select(model).where(
            model.account_id == workspace, model.id.in_([row["id"] for row in page["items"]])
        ))
    }
    page["items"] = [row for row in page["items"] if row["id"] in stored]
    for row in page["items"]:
        row["version"] = version(stored[row["id"]])
    page["items"] = [subset(row, fields) for row in page["items"]]
    page["next_offset"] = p.offset + p.limit if p.offset + p.limit < page["total"] else None
    return page


def marked(db, table, workspace, vehicle=None):
    stmt = select(table.c.workspace_id).where(table.c.workspace_id == workspace)
    if vehicle is not None:
        stmt = stmt.where(table.c.vehicle_id == vehicle)
    return db.scalar(stmt) is not None


def effects(db, workspace, action, data, *, lock=False):
    if len(set(data.ids)) != len(data.ids):
        raise HTTPException(422, "Виберіть унікальні записи")
    kind, operation = action.split(".")[0], data.operation
    allowed = {"vehicles": {"archive", "remove", "purge"}, "parts": {"archive"}}
    if operation not in allowed[kind]:
        raise HTTPException(422, "Операція недоступна")
    if operation == "purge" and not vehicle_delete_enabled():
        raise HTTPException(404, "Очищення доступне лише у staging")
    output = []
    for item in sorted(map(str, data.ids)):
        if kind == "vehicles":
            row = owned(db, Vehicle, item, workspace, lock=lock)
            record = vehicle_removal.preview(db, row)
            if operation == "purge" and (
                not marked(db, test_workspace, workspace) or not marked(db, test_vehicle, workspace, item)
            ):
                raise HTTPException(403, "Потрібні підтверджені маркери тестового акаунта й автомобіля")
            if operation == "purge":
                if record["parts"] > 100:
                    raise HTTPException(409, "Забагато пов’язаних деталей для інтерактивного очищення")
                part_rows = db.scalars(select(Part).where(
                    Part.account_id == workspace, Part.vehicle_id == item
                ).order_by(Part.id).limit(101))
                record["test_parts"] = [
                    {"id": part.id, "name": part.name, "quantity": part.quantity, "version": version(part)}
                    for part in part_rows
                ]
            output.append({"id": item, "label": f"{row.manufacturer} {row.model} · №{row.number}",
                           "vin": row.vin, "version": version(row), **record})
        else:
            row = owned(db, Part, item, workspace, lock=lock)
            output.append({"id": item, "label": row.name, "version": version(row),
                           "quantity": row.quantity, "reserved_quantity": row.reserved_quantity})
    return output


def protected_action(db, owner, command, key, background):
    action, workspace = command.action, owner.id
    preview = action.endswith(".preview")
    data = (Preview if preview else Confirm).model_validate(command.args)
    expected_action = action.split(".")[0] + "." + data.operation
    if not peer.permitted(command.role, expected_action) or (not preview and action != expected_action):
        raise HTTPException(403, "Недостатньо прав для цієї дії")
    effect = effects(db, workspace, action, data, lock=not preview)
    binding = [workspace, str(command.actor_id), expected_action, peer.digest(effect)]
    if preview:
        return {"workspace_name": owner.name, "items": effect, "operation": data.operation,
                "preview_id": peer.seal(key, {"binding": binding, "expires": int(time.time()) + 300})}
    try:
        confirmed = peer.unseal(key, data.preview_id)
        valid = data.confirm and confirmed["expires"] >= time.time() and confirmed["binding"] == binding
    except (ValueError, TypeError, KeyError, UnicodeError):
        valid = False
    if not valid:
        raise HTTPException(409, "Наслідки змінилися. Перегляньте їх ще раз")
    for item in effect:
        if action == "vehicles.remove":
            vehicle_removal.remove(db, item["id"], workspace, reason=command.reason)
        elif action == "vehicles.purge":
            vehicle_delete.purge(db, item["id"], workspace, workspace, schedule_cleanup=background.add_task)
            db.execute(delete(test_vehicle).where(test_vehicle.c.workspace_id == workspace, test_vehicle.c.vehicle_id == item["id"]))
        else:
            model = Vehicle if action == "vehicles.archive" else Part
            routes.archive_row(db, owned(db, model, item["id"], workspace, lock=True), workspace, True, command.reason)
    return {"items": effect, "operation": data.operation}


def validate_version(row, supplied):
    if version(row) != supplied:
        raise HTTPException(409, "Дані змінилися. Оновіть картку перед збереженням")


def catalogue_status(db):
    from app.models.catalogue import CatalogueJob, CatalogueOffer, CataloguePrice, CatalogueSource

    priced = select(CataloguePrice.offer_id).where(
        (CataloguePrice.price_usd.is_not(None)) | (CataloguePrice.price_uah.is_not(None))
    ).distinct().subquery()
    jobs = db.execute(select(
        CatalogueJob.filename, CatalogueJob.status, CatalogueJob.created_at, CatalogueJob.applied_at
    ).order_by(CatalogueJob.created_at.desc()).limit(20))
    return {
        "offers": db.scalar(select(func.count()).select_from(CatalogueOffer)),
        "priced": db.scalar(select(func.count()).select_from(priced)),
        "with_oem": db.scalar(select(func.count()).select_from(CatalogueOffer).where(
            func.length(func.trim(CatalogueOffer.properties["oem"].as_string())) > 0
        )),
        "last_import": db.scalar(select(func.max(CatalogueJob.applied_at)).where(CatalogueJob.status == "applied")),
        "sources": db.scalar(select(func.count()).select_from(CatalogueSource)),
        "jobs": [dict(row._mapping) for row in jobs],
    }


def vin_status(db, workspace):
    from app.models import PlanPartsResponse
    from app.services.plan_parts_vin import allowance, spent

    limit, since, _ = allowance(db, workspace)
    used = spent(db, workspace, since)
    recent = db.execute(select(PlanPartsResponse.created_at, PlanPartsResponse.status).where(
        PlanPartsResponse.account_id == workspace, PlanPartsResponse.resource == "vin",
    ).order_by(PlanPartsResponse.created_at.desc()).limit(15))
    return {"limit": limit, "used": used, "remaining": max(0, limit - used),
            "cache_hits": None, "recent": [dict(row._mapping) for row in recent]}


ORDINARY_WRITES = {
    "vehicles.create": ("POST", "/api/v1/vehicles"),
    "vehicles.update": ("PUT", "/api/v1/vehicles/{id}"),
    "parts.create": ("POST", "/api/v1/parts"),
    "parts.update": ("PUT", "/api/v1/parts/{id}"),
    "parts.price": ("PATCH", "/api/v1/parts/{id}/price"),
    "parts.quantity": ("POST", "/api/v1/parts/{id}/operations"),
}


def execute(db, owner, command, key, background):
    action, args, workspace = command.action, command.args, owner.id
    scope = StaffScope(workspace, str(command.actor_id), INTAKE_PERMISSIONS)
    if action in ORDINARY_WRITES:
        method, path = ORDINARY_WRITES[action]
        entitlements.policy(db, scope, method, path, {}, {})
        if not entitlements.enforced(db, workspace):
            from app.services.billing import require_active

            require_active(db, workspace)
    if action in {"vehicles.list", "parts.list"}:
        return items(db, workspace, action, args)
    if action in {"vehicles.preview", "parts.preview", "vehicles.remove", "vehicles.archive", "vehicles.purge", "parts.archive"}:
        return protected_action(db, owner, command, key, background)
    if action == "billing.apply":
        from app.services.global_billing import apply, enabled

        if not enabled() or not marked(db, test_workspace, workspace):
            raise HTTPException(403, "Потрібен підтверджений тестовий акаунт з підключеним Billing")
        result = apply(db, args.get("proof"), expected_workspace=workspace)
        if result["version"] != args.get("version"):
            raise HTTPException(409, "Версія тарифу змінилася")
        return {"version": result["version"],
                "access": entitlements.state(db, workspace), "usage": entitlements.usage(db, workspace)}
    if action == "vin.read":
        return vin_status(db, workspace)
    if action == "intake.identity":
        from app.services import crm_intake

        return {**crm_intake.identity(db, scope), "workspace_name": owner.name,
                "access": entitlements.state(db, workspace), "usage": entitlements.usage(db, workspace)}
    if action == "intake.call":
        from app.services import crm_intake

        data = IntakeCall.model_validate(args)
        return crm_intake.call(db, scope, data.method, data.path, data.query, data.headers)
    if action == "vehicles.coverage":
        from app.services import crm_intake

        return crm_intake.coverage(db, workspace, Coverage.model_validate(args).ids)
    if action == "vehicles.change-preview":
        from app.services import crm_intake

        change = VehicleChange.model_validate(args)
        return crm_intake.preview(db, scope, str(change.id), change_choice(change))
    if action in {"vehicles.modification", "vehicles.catalogue-refresh"}:
        from app.services import crm_intake

        change = VehicleChange.model_validate(args)
        if (action == "vehicles.modification") != (change.kind == "modification") or not change.expected:
            raise HTTPException(422, "Перегляньте зміни перед застосуванням")
        return crm_intake.apply(db, scope, str(change.id), change.expected, change_choice(change))
    if action == "account.read":
        totals = db.execute(select(
            func.count(Part.id), func.coalesce(func.sum(Part.quantity), 0),
            func.coalesce(func.sum(Part.reserved_quantity), 0),
        ).where(Part.account_id == workspace)).one()
        open_orders = db.scalar(select(func.count(Order.id)).where(
            Order.account_id == workspace, Order.sold_at.is_(None), Order.status.in_(["new", "reserved", "shipped"])
        ))
        return {"name": owner.name, "active": owner.is_active, "version": version(owner),
                "test": marked(db, test_workspace, workspace), "parts": totals[0], "stock": totals[1],
                "reserved": totals[2], "open_orders": open_orders,
                "access": entitlements.state(db, workspace), "usage": entitlements.usage(db, workspace)}
    if action == "account.update":
        edit = Profile.model_validate(args)
        validate_version(owner, edit.version)
        before = owner.name
        owner.name = edit.name
        return {"before": {"name": before}, "after": {"name": owner.name}}
    if action == "account.access":
        edit = WorkspaceAccess.model_validate(args)
        validate_version(owner, edit.version)
        before = owner.is_active
        owner.is_active = edit.is_active
        if not owner.is_active:
            team.revoke_sessions(db, owner.id)
        return {"before": {"active": before}, "after": {"active": owner.is_active}}
    if action == "team.list":
        rows = db.scalars(select(Account).where(Account.workspace_account_id == workspace)
                          .order_by(Account.created_at, Account.id).limit(100))
        return {"items": [{"id": row.id, "name": row.name, "role": row.role, "active": row.is_active,
                           "last_login_at": row.last_login_at, "version": version(row)} for row in rows]}
    if action == "team.update":
        edit = Access.model_validate(args)
        row = team.visible(db, scope, str(edit.id), lock=True, platform_staff=True)
        validate_version(row, edit.version)
        update = team_api.UpdateEmployee(name=row.name, role=edit.role, permissions=row.permissions, is_active=edit.is_active)
        old = {"role": row.role, "active": row.is_active}
        result = team_api.update_employee(str(edit.id), update, db, scope, platform_staff=True)
        return {"id": row.id, "before": old, "after": {"role": result["role"], "active": result["is_active"]}}
    if action == "history.list":
        rows = db.execute(select(
            receipt.c.request_id, receipt.c.actor_id, receipt.c.action, receipt.c.reason, receipt.c.created_at
        ).where(receipt.c.workspace_id == workspace).order_by(receipt.c.created_at.desc(), receipt.c.request_id).limit(100))
        return {"items": [dict(row._mapping) for row in rows]}
    if action == "vehicles.create":
        data = VehicleInput.model_validate({**args, "intake_request_key": str(command.request_id)})
        result = routes.vehicle_create(data, db, scope, background)
        if marked(db, test_workspace, workspace):
            db.execute(insert(test_vehicle).values(workspace_id=workspace, vehicle_id=result["id"])
                       .on_conflict_do_nothing())
        return subset(result, VEHICLE_FIELDS)
    if action == "parts.create":
        data = PartInput.model_validate({**args, "currency": args.get("currency", "USD")})
        return subset(routes.part_create(data, db, scope), PART_FIELDS)
    if action in {"vehicles.update", "parts.update", "parts.price", "parts.quantity"}:
        edit = Change.model_validate(args)
        model = Vehicle if action == "vehicles.update" else Part
        row = owned(db, model, str(edit.id), workspace, lock=True, active=True)
        validate_version(row, edit.version)
        before = subset(snapshot(row), VEHICLE_FIELDS if model is Vehicle else PART_FIELDS)
        if model is Vehicle:
            changes = subset(edit.values, {"manufacturer", "model", "year", "generation", "engine", "vin", "donor_id", "status"})
            data = VehicleInput.model_validate({"manufacturer": row.manufacturer, "model": row.model, **changes})
            after = routes.vehicle_update(row.id, data, db, scope)
        elif action == "parts.update":
            editable = {"name", "oem_number", "article_number", "condition"}
            values = subset(snapshot(row), PartInput.model_fields)
            data = PartInput.model_validate({**values, **subset(edit.values, editable)})
            after = routes.part_update(row.id, data, db, scope)
        elif action == "parts.price":
            data = PriceInput.model_validate({"currency": row.currency, **edit.values})
            pricing.set_price(db, row, data.selling_price, data.currency, workspace)
            after = snapshot(row)
        else:
            data = StockInput.model_validate({"type": "correction", "quantity": edit.values.get("quantity"),
                                              "reason": command.reason})
            from app.services.inventory import stock
            stock(db, row, data, workspace)
            after = {**snapshot(row), "available_quantity": row.available_quantity}
        return {"id": row.id, "before": before, "after": subset(after, VEHICLE_FIELDS if model is Vehicle else PART_FIELDS)}
    raise HTTPException(404, "Операція недоступна")


def dispatch(raw, proof, key, background):
    try:
        request_id, expires = peer.verify_request(key, proof, raw)
    except ValueError:
        raise HTTPException(401, "Недійсний службовий запит") from None
    try:
        command = Command.model_validate_json(raw)
        if len(raw) > 65536 and command.action != "vinbase.import":
            raise HTTPException(413, "Завеликий запит")
        if not peer.permitted(command.role, command.action):
            raise HTTPException(403, "Недостатньо прав для цієї дії")
        mutating = command.action not in peer.READ_ACTIONS
        if mutating and not command.reason:
            raise HTTPException(422, "Вкажіть причину зміни")
        workspace = str(command.workspace_id)
        actor = str(command.actor_id)
        operation_id = str(command.request_id)
        fingerprint_args = ({"version": command.args.get("version")} if command.action == "billing.apply" else command.args)
        fingerprint = peer.digest({"action": command.action, "args": fingerprint_args, "reason": command.reason})
        with engine().begin() as connection, Session(
            bind=connection, join_transaction_mode="rollback_only", expire_on_commit=False,
        ) as db:
            db.execute(text("SET LOCAL lock_timeout = '3s'"))
            remembered = db.execute(insert(nonce).values(
                id=request_id, expires_at=datetime.fromtimestamp(expires, timezone.utc)
            ).on_conflict_do_nothing().returning(nonce.c.id)).scalar_one_or_none()
            if not remembered:
                raise HTTPException(409, "Запит уже використано")
            db.execute(delete(nonce).where(nonce.c.expires_at < now()))
            if command.action.startswith("vinbase."):
                from app.services.vin_management import operation
                result = jsonable_encoder(operation(db, command))
                db.flush()
                return result
            if command.action == "catalogue.read" and command.workspace_id is None:
                return jsonable_encoder(catalogue_status(db))
            if command.workspace_id is None or command.action == "catalogue.read":
                raise HTTPException(404, "Недійсний контекст операції")
            query = select(Account).where(Account.id == workspace, Account.workspace_account_id.is_(None), Account.role == "DIRECTOR")
            owner = db.scalar(query.with_for_update() if mutating else query)
            if not owner:
                raise HTTPException(404, "Клієнта не знайдено")
            if mutating:
                old = db.execute(select(receipt).where(receipt.c.workspace_id == workspace,
                                                         receipt.c.request_id == operation_id)).mappings().one_or_none()
                if old:
                    if old["actor_id"] != actor or old["fingerprint"] != fingerprint:
                        raise HTTPException(409, "Ключ уже використано для іншої зміни")
                    return old["response"]
                db.info["control_staff_id"] = actor
            data = jsonable_encoder(execute(db, owner, command, key, background))
            if mutating:
                response = {"operation_id": operation_id, "result": "success", "data": data}
                db.execute(receipt.insert().values(
                    workspace_id=workspace, request_id=operation_id, actor_id=actor, action=command.action,
                    fingerprint=fingerprint, reason=command.reason, response=response,
                ))
            else:
                response = data
            db.flush()
        return response
    except ValidationError:
        raise HTTPException(422, "Перевірте заповнені поля") from None


@router.post(peer.PATH, include_in_schema=False)
async def operations(request: Request, background: BackgroundTasks):
    key = os.getenv("WAREHOUSE_CONTROL_OPERATIONS_KEY", "")
    if not is_staging() or os.getenv("RAILWAY_ENVIRONMENT_NAME", "warehouse-staging") != "warehouse-staging" or len(key) < 32:
        raise HTTPException(404)
    directory_key = os.getenv("WAREHOUSE_CONTROL_DIRECTORY_KEY")
    if key == directory_key:
        raise HTTPException(503, "Потрібен окремий службовий ключ")
    proof = request.headers.get("X-Control-Proof", "")
    if not proof or len(proof) > 4096:
        raise HTTPException(401, "Недійсний службовий запит")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1_048_576:
            raise HTTPException(413)
        body.extend(chunk)
    return await run_in_threadpool(dispatch, bytes(body), proof, key, background)
