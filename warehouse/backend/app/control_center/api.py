"""Platform staff BFF. All company reads enforce scope before serialization."""

import base64
import json
import os
import secrets
from argon2.exceptions import VerificationError, InvalidHashError
from cryptography.fernet import InvalidToken
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from uuid import UUID, uuid4
from urllib.parse import urlsplit
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, cast, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError
from . import security as sec
from .config import (
    cipher,
    enabled,
    environment,
    get_db,
    origin,
    auth_mode,
    password_only,
)
from .models import (
    Audit,
    Company,
    Grant,
    Note,
    SourceLink,
    SourceState,
    Staff,
    Task,
    now,
)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Input):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=128)
    code: str | None = Field(default=None, min_length=6, max_length=6)


class Rotate(Input):
    current_password: str = Field(min_length=1, max_length=128)
    current_code: str = Field(pattern=r"^[0-9]{6}$")
    new_password: str = Field(min_length=12, max_length=128)
    new_code: str = Field(pattern=r"^[0-9]{6}$")
    enrollment: str = Field(min_length=1, max_length=2048)


class PasswordChange(Input):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)
    mfa_code: str | None = Field(default=None, pattern=r"^[0-9]{6}$")


class NoteInput(Input):
    text: str = Field(min_length=1, max_length=4000)


class Assign(Input):
    staff_id: str = Field(min_length=1, max_length=36)


class WarehouseOperation(Input):
    request_id: UUID
    args: dict = Field(default_factory=dict)
    reason: str | None = Field(default=None, min_length=3, max_length=300)


class BillingOperation(Input):
    phase: str = Field(pattern="^(view|preview|execute)$")
    operation: str | None = Field(default=None, max_length=20)
    sku: str | None = Field(default=None, max_length=80)
    request_id: UUID
    reason: str | None = Field(default=None, min_length=3, max_length=300)
    preview_id: str | None = Field(default=None, max_length=4096)
    confirm: bool = False


class StaffUpdate(Input):
    current_password: str | None = Field(default=None, max_length=128)
    mfa_code: str | None = Field(default=None, pattern=r"^[0-9]{6}$")
    role: str = Field(pattern="^(Owner|Administrator|Manager|Support)$")
    active: bool
    finance: bool = False
    reason: str = Field(min_length=3, max_length=300)


class TaskInput(Input):
    next_action: str = Field(min_length=1, max_length=500)
    due_at: datetime | None = None
    status: str = Field(default="open", pattern="^(open|in_progress|done)$")


def staff_view(staff):
    return dict(
        id=staff.id,
        username=staff.username,
        role=staff.role,
        active=staff.active,
        can_finance=sec.finance_access(staff),
        can_assign=sec.global_access(staff),
        finance_enabled=staff.finance,
    )


def warehouse_url():
    value = os.getenv("CONTROL_CENTER_WAREHOUSE_WEB_ORIGIN", "")
    parsed = urlsplit(value)
    if parsed.scheme == "https" and parsed.hostname and not (
        parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
    ):
        return value + "/"
    return None


def freshness(row):
    if not row:
        return dict(
            state="unavailable", reason="source_not_synchronized", coverage="incomplete"
        )
    return dict(
        state="stale"
        if row.last_error
        or not row.last_success
        or row.last_success < now() - timedelta(minutes=15)
        else "fresh",
        environment=row.environment,
        schema_version=row.schema_version,
        watermark=row.watermark,
        fetched_at=row.fetched_at,
        last_success=row.last_success,
        last_error=row.last_error,
        coverage=row.coverage,
    )


def mask_email(value):
    name, _, domain = value.partition("@")
    return (name[:1] + "***@" + domain) if domain else "***"


def company_view(row, staff, detail=False):
    snapshot = row.snapshot
    allowed = {
        "mode",
        "status",
        "plan",
        "period_start",
        "period_end",
        "cutoff",
        "vehicle_capacity",
        "employee_seats",
        "paid",
        "trial_used",
        "continuous_paid_until",
    }
    access = {k: v for k, v in snapshot.get("access", {}).items() if k in allowed}
    value = dict(
        id=row.id,
        display_name=row.display_name,
        environment=row.environment,
        workspace_id=row.workspace_id,
        registered_at=row.registered_at,
        manager_id=row.manager_id,
        fetched_at=row.fetched_at,
        labels=row.labels,
        state="stale" if row.fetched_at < now() - timedelta(minutes=15) else "fresh",
        access=access,
        access_incomplete=snapshot.get("access_incomplete", True),
        usage=snapshot.get("usage"),
        account_kind=account_kind(row),
        business_activity_at=snapshot.get("business_activity_at"),
        business_activity_coverage=snapshot.get("business_activity_coverage"),
    )
    # Binding ownership references are not financial amounts, still hidden from Support.
    if staff.role != "Support":
        value["binding"] = snapshot.get("binding")
    full_contacts = (
        staff.role == "Owner"
        and row.environment == "staging"
        and snapshot.get("source_environment") == "staging"
        and "Демонстрація" not in row.labels
    )
    people = snapshot.get("people", [])
    owner = next((p for p in people if p.get("role") == "DIRECTOR"), None)
    if owner:
        value["owner_email"] = (
            owner.get("email", "")
            if full_contacts
            else mask_email(owner.get("email", ""))
        )
        value["owner_name"] = owner.get("name")
        value["owner_active"] = owner.get("active")
        if full_contacts and owner.get("phone"):
            value["owner_phone"] = owner["phone"]
        value["last_login_at"] = owner.get("last_login_at")
    if detail:
        value["people"] = [
            {
                **{k: p.get(k) for k in ("id", "name", "role", "active", "last_login_at")},
                "email": p.get("email", "")
                if full_contacts
                else mask_email(p.get("email", "")),
            }
            for p in people
        ]
    return value


def account_kind(company):
    if "Демонстрація" in company.labels:
        return "demo"
    return "test" if company.snapshot.get("account_kind") == "test" else "client"


def kind_query():
    # Match the explicit CRM demo label and the authoritative source marker.
    return (
        func.coalesce(Company.snapshot["account_kind"].as_string() == "test", False),
        Company.labels.cast(JSONB).contains(["Демонстрація"]),
    )


def directory_signals(at):
    access = Company.snapshot["access"]
    end = cast(access["continuous_paid_until"].as_string(), DateTime(timezone=True))
    expiring = (end >= at) & (end <= at + timedelta(days=14))
    conflict = Company.id.in_(
        select(SourceLink.company_id).where(SourceLink.status == "conflict")
    )
    attention = or_(
        func.coalesce(Company.snapshot["access_incomplete"].as_boolean(), True),
        access["status"].as_string().in_(["EXPIRED", "UNKNOWN"]),
        conflict,
    )
    return expiring, attention


def create_app():
    app = FastAPI(
        title="CarPot Control Center", docs_url=None, redoc_url=None, openapi_url=None
    )

    @app.middleware("http")
    async def guard(request, call_next):
        if not enabled():
            return JSONResponse({"detail": "Not found"}, status_code=404)
        try:
            expected_origin = origin()
        except (ValueError, RuntimeError, KeyError):
            return JSONResponse(
                {"detail": "Control Center потребує налаштування"}, status_code=503
            )
        if (
            request.method not in {"GET", "HEAD", "OPTIONS"}
            and request.headers.get("origin") != expected_origin
        ):
            return JSONResponse({"detail": "Недійсне джерело запиту"}, status_code=403)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            raw = bytearray()
            path = request.url.path
            cap = 1_048_576 if path in {"/vin-management/import", "/api/control/vin-management/import"} else 16000
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw) > cap:
                    return JSONResponse({"detail": "Запит завеликий"}, status_code=413)
            request._body = bytes(raw)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "Перевірте формат полів"}, status_code=422)

    @app.exception_handler(RuntimeError)
    @app.exception_handler(KeyError)
    @app.exception_handler(SQLAlchemyError)
    async def db_error(request, exc):
        return JSONResponse(
            {"detail": "Control Center тимчасово недоступний"}, status_code=503
        )

    @app.get("/status")
    def status():
        return dict(enabled=True, environment=environment(), auth_mode=auth_mode(), warehouse_url=warehouse_url())

    @app.post("/auth/login")
    def login(data: Login, request: Request, response: Response, db=Depends(get_db)):
        staff, token, csrf = sec.login(
            db,
            data.username,
            data.password,
            data.code or "",
            request.client.host if request.client else "unknown",
        )
        response.set_cookie(
            sec.COOKIE,
            token,
            max_age=14400,
            path=sec.COOKIE_PATH,
            secure=environment() != "local",
            httponly=True,
            samesite="strict",
        )
        return dict(staff=staff_view(staff), csrf=csrf)

    @app.get("/auth/me")
    def me(staff=Depends(sec.identity)):
        return staff_view(staff)

    @app.get("/auth/csrf")
    def csrf(request: Request, staff=Depends(sec.identity)):
        # No session mutation, no CORS, no cache. Reject cross-origin requests
        # even if a browser supplies an authenticated cookie.
        supplied = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        if (supplied and supplied != origin()) or site in {"cross-site", "same-site"}:
            raise HTTPException(403, "Недійсне джерело запиту")
        return {
            "csrf": sec.session_csrf(request.cookies[sec.COOKIE]),
            "staff_id": staff.id,
        }

    @app.post("/auth/logout", status_code=204)
    def logout(
        request: Request,
        response: Response,
        staff=Depends(sec.identity),
        db=Depends(get_db),
    ):
        db.delete(request.state.control_session)
        sec.audit(db, staff.id, "auth.logout", "staff", "session")
        db.commit()
        response.delete_cookie(
            sec.COOKIE,
            path=sec.COOKIE_PATH,
            secure=environment() != "local",
            httponly=True,
            samesite="strict",
        )

    @app.post("/auth/password", status_code=204)
    def change_password(
        data: PasswordChange,
        request: Request,
        response: Response,
        staff=Depends(sec.identity),
        db=Depends(get_db),
    ):
        sec.throttle(
            db,
            staff.username,
            request.client.host if request.client else "unknown",
            operation="password-change",
            commit=False,
        )
        try:
            sec.hasher.verify(staff.password_hash, data.current_password)
            if data.new_password == data.current_password:
                raise ValueError()
        except (VerificationError, InvalidHashError, ValueError):
            sec.audit(db, staff.id, "auth.password", "staff", staff.id, result="denied")
            db.commit()
            raise HTTPException(422, "Перевірте поточний і новий пароль") from None
        if not password_only():
            sec.require_step_up(
                db,
                staff,
                data.mfa_code,
                ip=request.client.host if request.client else "unknown",
            )
        staff.password_hash = sec.hasher.hash(data.new_password)
        sec.revoke(db, staff.id)
        sec.audit(db, staff.id, "auth.password", "staff", staff.id)
        db.commit()
        response.delete_cookie(
            sec.COOKIE,
            path=sec.COOKIE_PATH,
            secure=environment() != "local",
            httponly=True,
            samesite="strict",
        )

    @app.post("/auth/enrollment")
    def enrollment(request: Request, staff=Depends(sec.identity)):
        if staff.role != "Owner":
            raise HTTPException(403, "Лише власник")
        if password_only():
            raise HTTPException(409, "MFA-налаштування вимкнено політикою staging")
        seed = base64.b32encode(secrets.token_bytes(20)).decode()
        payload = json.dumps(
            {
                "staff": staff.id,
                "session": request.state.control_session.token_hash,
                "seed": seed,
            }
        )
        return {"seed": seed, "enrollment": cipher().encrypt(payload.encode()).decode()}

    @app.post("/auth/rotate", status_code=204)
    def rotate(
        data: Rotate,
        request: Request,
        response: Response,
        staff=Depends(sec.identity),
        db=Depends(get_db),
    ):
        if staff.role != "Owner":
            raise HTTPException(403, "Лише власник")
        if password_only():
            raise HTTPException(409, "Скористайтеся звичайною зміною пароля")
        sec.throttle(
            db,
            staff.username,
            request.client.host if request.client else "unknown",
            operation="credential-rotation",
            commit=False,
        )
        try:
            payload = json.loads(cipher().decrypt(data.enrollment.encode(), ttl=600))
            if (
                payload["staff"] != staff.id
                or payload["session"] != request.state.control_session.token_hash
            ):
                raise ValueError()
            sec.hasher.verify(staff.password_hash, data.current_password)
            if data.new_password == data.current_password:
                raise ValueError()
            old_seed = cipher().decrypt(staff.mfa_ciphertext.encode()).decode()
            if sec.mfa_step(old_seed, data.current_code, staff.last_totp_step) is None:
                raise ValueError()
            if payload["seed"] == old_seed:
                raise ValueError()
            step = sec.mfa_step(payload["seed"], data.new_code)
            if step is None:
                raise ValueError()
        except (
            ValueError,
            TypeError,
            KeyError,
            InvalidToken,
            VerificationError,
            InvalidHashError,
        ):
            sec.audit(
                db, staff.id, "auth.rotate_denied", "staff", staff.id, result="denied"
            )
            db.commit()
            raise HTTPException(
                422,
                "Перевірте пароль і обидва коди. Старий код має бути новішим за код входу.",
            ) from None
        staff.password_hash = sec.hasher.hash(data.new_password)
        staff.mfa_ciphertext = cipher().encrypt(payload["seed"].encode()).decode()
        staff.last_totp_step = step
        sec.revoke(db, staff.id)
        sec.audit(db, staff.id, "auth.rotate", "staff", staff.id)
        db.commit()
        response.delete_cookie(
            sec.COOKIE,
            path=sec.COOKIE_PATH,
            secure=environment() != "local",
            httponly=True,
            samesite="strict",
        )

    @app.get("/readiness")
    def readiness(staff=Depends(sec.identity), db=Depends(get_db)):
        cipher()  # detect missing/invalid key without disclosing it
        db.scalar(select(Staff.id).limit(1))
        return dict(
            staff_schema="001",
            source=freshness(db.get(SourceState, "warehouse:" + environment())),
            environment=environment(),
        )

    @app.get("/staff")
    def staff_list(staff=Depends(sec.identity), db=Depends(get_db)):
        if not sec.global_access(staff):
            raise HTTPException(403, "Немає дозволу")
        return [
            staff_view(s)
            for s in db.scalars(select(Staff).order_by(Staff.username).limit(100))
        ]

    @app.patch("/staff/{staff_id}")
    def update_staff(
        staff_id: str,
        data: StaffUpdate,
        request: Request,
        staff=Depends(sec.identity),
        db=Depends(get_db),
    ):
        if staff.role != "Owner":
            raise HTTPException(403, "Лише Owner")
        if staff_id == staff.id:
            raise HTTPException(
                409, "Власний привілейований доступ змінює інший Owner або оператор"
            )
        sec.require_step_up(
            db,
            staff,
            data.mfa_code,
            password=data.current_password,
            ip=request.client.host if request.client else "unknown",
        )
        target = db.get(Staff, staff_id, with_for_update=True)
        if not target:
            raise HTTPException(404)
        before = dict(role=target.role, active=target.active, finance=target.finance)
        target.role, target.active, target.finance = (
            data.role,
            data.active,
            data.finance if data.role != "Support" else False,
        )
        # A different role must not inherit company grants from the old role.
        if before["role"] != target.role:
            db.execute(
                update(Company)
                .where(Company.manager_id == target.id)
                .values(manager_id=None)
            )
            db.execute(delete(Grant).where(Grant.staff_id == target.id))
        sec.revoke(db, target.id)
        sec.audit(
            db,
            staff.id,
            "staff.update",
            "staff",
            target.id,
            reason=data.reason,
            diff=dict(
                before=before,
                after=dict(
                    role=target.role, active=target.active, finance=target.finance
                ),
            ),
        )
        db.commit()
        return staff_view(target)

    @app.get("/companies")
    def listing(
        q: str = Query("", max_length=120),
        cursor: str | None = Query(None, max_length=1000),
        limit: int = Query(30, ge=1, le=100),
        plan: str = Query("", max_length=30),
        status: str = Query("", max_length=30),
        linking: str = Query("", pattern="^(|linked|unlinked|conflict)$"),
        manager: str = Query("", max_length=36),
        since: datetime | None = None,
        registered_from: date | None = None,
        sort: str = Query("name", pattern="^(name|registered)$"),
        kind: str = Query("", pattern="^(|client|test|demo)$"),
        focus: str = Query("", pattern="^(|expiring|attention)$"),
        staff=Depends(sec.identity),
        db=Depends(get_db),
    ):
        query = select(Company).where(
            Company.environment == environment(), sec.scope_query(staff)
        )
        if kind:
            is_test, is_demo = kind_query()
            kind_filter = {
                "client": ~is_test & ~is_demo,
                "test": is_test & ~is_demo,
                "demo": is_demo,
            }
            query = query.where(kind_filter[kind])
        if focus:
            expiring, attention = directory_signals(now())
            query = query.where(expiring if focus == "expiring" else attention)
        if q.strip():
            # Escape wildcard metacharacters; searchable only within staff scope.
            clean = (
                q.strip()
                .lower()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            query = query.where(
                Company.search_text.like("%" + clean + "%", escape="\\")
            )
        if plan:
            query = query.where(Company.snapshot["access"]["plan"].as_string() == plan)
        if status:
            query = query.where(
                Company.snapshot["access"]["status"].as_string() == status
            )
        if manager:
            query = query.where(Company.manager_id == manager)
        if registered_from:
            query = query.where(
                Company.registered_at
                >= datetime.combine(registered_from, time.min, ZoneInfo("Europe/Kyiv"))
            )
        if since:
            if since.tzinfo is None:
                raise HTTPException(422, "Дата має містити timezone")
            query = query.where(Company.registered_at >= since)
        linked = select(SourceLink.company_id).where(
            SourceLink.system == "billing", SourceLink.status == "verified"
        )
        if linking == "linked":
            query = query.where(Company.id.in_(linked))
        elif linking == "unlinked":
            query = query.where(
                ~Company.id.in_(
                    select(SourceLink.company_id).where(
                        SourceLink.system == "billing",
                        SourceLink.status.in_(["verified", "conflict"]),
                    )
                )
            )
        elif linking == "conflict":
            query = query.where(
                Company.id.in_(
                    select(SourceLink.company_id).where(SourceLink.status == "conflict")
                )
            )
        order = Company.display_name if sort == "name" else Company.registered_at
        # Cursor includes all filters to prevent accidental mixing of views.
        filters = [
            q,
            plan,
            status,
            linking,
            manager,
            since.isoformat() if since else None,
            registered_from.isoformat() if registered_from else None,
            sort,
        ]
        if kind or focus:
            filters.extend([kind, focus])
        if cursor:
            try:
                data = json.loads(base64.urlsafe_b64decode(cursor))
                if data["filters"] != filters:
                    raise ValueError()
                value = (
                    data["value"]
                    if sort == "name"
                    else datetime.fromisoformat(data["value"])
                )
                query = query.where(
                    tuple_(order, Company.id) > tuple_(value, data["id"])
                )
            except (ValueError, TypeError, KeyError):
                raise HTTPException(422, "Недійсний cursor") from None
        rows = list(db.scalars(query.order_by(order, Company.id).limit(limit + 1)))
        more, rows = len(rows) > limit, rows[:limit]
        next_cursor = None
        if more:
            last = rows[-1]
            next_cursor = base64.urlsafe_b64encode(
                json.dumps(
                    dict(
                        filters=filters,
                        value=last.display_name
                        if sort == "name"
                        else last.registered_at.isoformat(),
                        id=last.id,
                    )
                ).encode()
            ).decode()
        links = list(
            db.scalars(
                select(SourceLink).where(
                    SourceLink.company_id.in_([r.id for r in rows]),
                    SourceLink.system == "billing",
                )
            )
        )
        link_status = {link.company_id: link.status for link in links}
        items = [
            dict(
                **company_view(row, staff), linking=link_status.get(row.id, "unlinked")
            )
            for row in rows
        ]
        return dict(
            items=items,
            next_cursor=next_cursor,
            source=freshness(db.get(SourceState, "warehouse:" + environment())),
        )

    @app.get("/overview")
    def overview(staff=Depends(sec.identity), db=Depends(get_db)):
        is_test, is_demo = kind_query()
        base = (
            Company.environment == environment(),
            sec.scope_query(staff),
            ~is_test,
            ~is_demo,
        )
        total = db.scalar(select(func.count()).select_from(Company).where(*base))
        linked_ids = select(SourceLink.company_id).where(
            SourceLink.system == "billing", SourceLink.status == "verified"
        )
        linked_count = db.scalar(
            select(func.count())
            .select_from(Company)
            .where(*base, Company.id.in_(linked_ids))
        )
        access_status = Company.snapshot["access"]["status"].as_string()
        rows = db.execute(
            select(access_status, func.count()).where(*base).group_by(access_status)
        ).all()
        expiring_filter, attention_filter = directory_signals(now())
        # The directory source identifies the owner explicitly. Existing records
        # with a missing people array do not count as active.
        owner_active = Company.snapshot.cast(JSONB).contains(
            {"people": [{"role": "DIRECTOR", "active": True}]}
        )
        active, expiring, attention = db.execute(
            select(
                func.count().filter(owner_active),
                func.count().filter(expiring_filter),
                func.count().filter(attention_filter),
            )
            .select_from(Company)
            .where(*base)
        ).one()
        conflicts = db.scalar(
            select(func.count())
            .select_from(Company)
            .where(
                *base,
                Company.id.in_(
                    select(SourceLink.company_id).where(SourceLink.status == "conflict")
                ),
            )
        )
        source_row = db.get(SourceState, "warehouse:" + environment())
        source = freshness(source_row)
        demo = (
            environment() == "staging"
            and os.getenv("CONTROL_CENTER_PREVIEW", "false") == "true"
            and (not source_row or source_row.schema_version == "001")
        )
        rotated = (
            bool(
                db.scalar(
                    select(Audit.id)
                    .where(
                        Audit.permission == "auth.rotate",
                        Audit.result == "success",
                        Audit.actor == staff.id,
                    )
                    .limit(1)
                )
            )
            if staff.role == "Owner"
            else False
        )
        new_count = db.scalar(
            select(func.count())
            .select_from(Company)
            .where(*base, Company.registered_at >= now() - timedelta(days=30))
        )
        return dict(
            new_30d=new_count if source["state"] != "unavailable" else None,
            credentials_rotated=rotated,
            auth_mode=auth_mode(),
            sync_requires_rotation=False,
            source_configured=bool(os.getenv("CONTROL_CENTER_WAREHOUSE_SOURCE_URL")),
            expiring_14d=expiring if source["state"] != "unavailable" else None,
            active_clients=active if source["state"] != "unavailable" else None,
            attention=attention if source["state"] != "unavailable" else None,
            conflicts=conflicts if source["state"] != "unavailable" else None,
            workspaces=total if source["state"] != "unavailable" else None,
            linked=linked_count if source["state"] != "unavailable" else None,
            states=dict(rows),
            source=source,
            environment=environment(),
            preview=demo,
            metrics=dict(
                mrr={"state": "unavailable", "reason": "metric_policy_not_approved"},
                cash_collected={
                    "state": "unavailable",
                    "reason": "no_complete_financial_projection",
                },
                churn={"state": "unavailable", "reason": "metric_policy_not_approved"},
            ),
        )

    @app.get("/companies/{company_id}")
    def detail(company_id: str, staff=Depends(sec.identity), db=Depends(get_db)):
        row = sec.company(db, staff, company_id)
        value = company_view(row, staff, True)
        from .warehouse_peer import configured
        from .billing_admin import available as billing_admin_available
        value["billing_admin"] = billing_admin_available() and staff.role in {"Owner", "Administrator"}
        try:
            configured()
            value["warehouse_admin"] = True
        except HTTPException:
            value["warehouse_admin"] = False
        links = list(
            db.scalars(select(SourceLink).where(SourceLink.company_id == row.id))
        )
        value["links"] = [
            dict(
                system=l.system,
                environment=l.environment,
                status=l.status,
                evidence=l.evidence,
                verified_by=l.verified_by,
                verified_at=l.verified_at,
                entity_type=l.entity_type,
                source_id=l.source_id if staff.role != "Support" else None,
            )
            for l in links
        ]
        return value

    @app.get("/warehouse/catalogue")
    def warehouse_catalogue(staff=Depends(sec.identity)):
        from .warehouse_peer import call

        if not sec.global_access(staff):
            raise HTTPException(403, "Каталог доступний адміністрації платформи")
        return call(None, staff, "catalogue.read", WarehouseOperation(request_id=uuid4()))

    @app.post("/vin-management/{action}")
    def vin_management(action: str, data: WarehouseOperation, staff=Depends(sec.identity)):
        from .warehouse_peer import call
        if staff.role != "Owner":
            raise HTTPException(403, "Доступ лише власнику платформи")
        if action not in {"list", "read", "import", "decode", "reprocess", "release", "retry", "configure", "access"}:
            raise HTTPException(404)
        return call(None, staff, "vinbase." + action, data)

    @app.post("/companies/{company_id}/warehouse/{action}")
    def warehouse_operation(
        company_id: str, action: str, data: WarehouseOperation,
        staff=Depends(sec.identity), db=Depends(get_db),
    ):
        from .warehouse_peer import call
        from app.services.control_peer import READ_ACTIONS

        if len(action) > 40 or action.startswith("vinbase."):
            raise HTTPException(404)
        company = sec.company(db, staff, company_id, write=action not in READ_ACTIONS)
        warehouse_link = db.scalar(select(SourceLink).where(
            SourceLink.company_id == company.id, SourceLink.system == "warehouse",
            SourceLink.status == "verified", SourceLink.environment == company.environment,
            SourceLink.source_id == company.workspace_id,
        ))
        if not warehouse_link:
            raise HTTPException(409, "Зв’язок клієнта з Warehouse потребує перевірки")
        result = call(company.workspace_id, staff, action, data)
        if action == "history.list":
            for event in result.get("items", []):
                actor = db.get(Staff, event["actor_id"])
                event["actor_name"] = actor.username if actor else None
        return result

    @app.post("/companies/{company_id}/billing/administration")
    def billing_administration(
        company_id: str, data: BillingOperation, staff=Depends(sec.identity), db=Depends(get_db),
    ):
        from .billing_admin import process

        company = sec.company(db, staff, company_id, write=data.phase == "execute")
        return process(company, staff, data, db)

    @app.get("/companies/{company_id}/finance")
    def finance(company_id: str, staff=Depends(sec.identity), db=Depends(get_db)):
        row = sec.company(db, staff, company_id)
        if not sec.finance_access(staff):
            raise HTTPException(403, "Фінансові суми недоступні")
        from .finance import read_finance

        return read_finance(db, row)

    @app.get("/companies/{company_id}/notes")
    def notes(company_id: str, staff=Depends(sec.identity), db=Depends(get_db)):
        sec.company(db, staff, company_id)
        return [
            dict(id=n.id, text=n.text, staff_id=n.staff_id, created_at=n.created_at)
            for n in db.scalars(
                select(Note)
                .where(Note.company_id == company_id)
                .order_by(Note.created_at.desc(), Note.id)
                .limit(50)
            )
        ]

    @app.post("/companies/{company_id}/notes", status_code=201)
    def note(
        company_id: str,
        data: NoteInput,
        staff=Depends(sec.identity),
        db=Depends(get_db),
    ):
        sec.company(db, staff, company_id)
        if not data.text.strip():
            raise HTTPException(422)
        row = Note(company_id=company_id, staff_id=staff.id, text=data.text.strip())
        db.add(row)
        db.flush()
        # Body deliberately absent from audit; mutation and metadata audit atomic.
        sec.audit(
            db, staff.id, "notes.write", company_id, row.id, diff={"created": True}
        )
        db.commit()
        return dict(id=row.id)

    @app.post("/companies/{company_id}/assign")
    def assign(
        company_id: str, data: Assign, staff=Depends(sec.identity), db=Depends(get_db)
    ):
        if not sec.global_access(staff):
            raise HTTPException(403)
        # Lock the target before the company, consistent with staff role updates.
        # This prevents a concurrent role change from leaving a stale grant.
        target = db.scalar(
            select(Staff)
            .where(Staff.id == data.staff_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        if not target or not target.active or target.role not in {"Manager", "Support"}:
            raise HTTPException(
                422, "Оберіть активного менеджера або працівника підтримки"
            )
        row = sec.company(db, staff, company_id, write=True)
        # Assignment grants company context; replacing a manager revokes old scope.
        old_manager = row.manager_id
        if target.role != "Support":
            if old_manager:
                db.execute(
                    delete(Grant).where(
                        Grant.company_id == row.id, Grant.staff_id == old_manager
                    )
                )
            row.manager_id = target.id
        if not db.get(Grant, (row.id, target.id)):
            db.add(Grant(company_id=row.id, staff_id=target.id))
        sec.audit(
            db,
            staff.id,
            "assignments.write",
            row.id,
            row.id,
            diff=dict(
                staff_id=target.id,
                before={"manager_id": old_manager},
                after={"manager_id": row.manager_id, "granted_staff_id": target.id},
            ),
        )
        db.commit()
        return {"assigned": True}

    @app.get("/tasks")
    def tasks(
        company_id: str | None = Query(None, max_length=36),
        staff=Depends(sec.identity),
        db=Depends(get_db),
    ):
        if company_id is not None:
            sec.company(db, staff, company_id)
        allowed = select(Company.id).where(
            Company.environment == environment(), sec.scope_query(staff)
        )
        query = (
            select(Task, Company.display_name, Staff.username)
            .join(Company, Company.id == Task.company_id)
            .join(Staff, Staff.id == Task.assignee_id)
            .where(Task.company_id.in_(allowed))
        )
        if company_id is not None:
            query = query.where(Task.company_id == company_id)
        if not sec.global_access(staff):
            query = query.where(Task.assignee_id == staff.id)
        return [
            dict(
                id=t.id,
                company_id=t.company_id,
                assignee_id=t.assignee_id,
                next_action=t.next_action,
                status=t.status,
                due_at=t.due_at,
                company_name=company_name,
                assignee_name=assignee_name,
            )
            for t, company_name, assignee_name in db.execute(
                query.order_by(Task.created_at.desc(), Task.id).limit(100)
            )
        ]

    @app.post("/companies/{company_id}/tasks", status_code=201)
    def task(
        company_id: str,
        data: TaskInput,
        staff=Depends(sec.identity),
        db=Depends(get_db),
    ):
        sec.company(db, staff, company_id)
        if data.due_at and data.due_at.tzinfo is None:
            raise HTTPException(422, "Дата має містити timezone")
        row = Task(
            company_id=company_id,
            assignee_id=staff.id,
            next_action=data.next_action.strip(),
            status=data.status,
            due_at=data.due_at,
        )
        if not row.next_action:
            raise HTTPException(422)
        db.add(row)
        db.flush()
        sec.audit(
            db, staff.id, "tasks.write", company_id, row.id, diff={"created": True}
        )
        db.commit()
        return {"id": row.id}

    @app.patch("/tasks/{task_id}")
    def update_task(
        task_id: str, data: TaskInput, staff=Depends(sec.identity), db=Depends(get_db)
    ):
        row = db.get(Task, task_id, with_for_update=True)
        if not row:
            raise HTTPException(404)
        sec.company(db, staff, row.company_id)
        if not sec.global_access(staff) and row.assignee_id != staff.id:
            raise HTTPException(404)
        if not data.next_action.strip() or data.due_at and data.due_at.tzinfo is None:
            raise HTTPException(422)
        before = dict(
            status=row.status, due_at=row.due_at.isoformat() if row.due_at else None
        )
        row.next_action, row.status, row.due_at = (
            data.next_action.strip(),
            data.status,
            data.due_at,
        )
        sec.audit(
            db,
            staff.id,
            "tasks.write",
            row.company_id,
            row.id,
            diff=dict(
                status=row.status,
                before=before,
                after=dict(
                    status=row.status,
                    due_at=row.due_at.isoformat() if row.due_at else None,
                ),
            ),
        )
        db.commit()
        return {"updated": True}

    @app.get("/companies/{company_id}/history")
    def company_history(company_id: str, staff=Depends(sec.identity), db=Depends(get_db)):
        sec.company(db, staff, company_id)
        return [
            dict(
                id=event.id,
                actor_name=actor_name,
                permission=event.permission,
                result=event.result,
                occurred_at=event.occurred_at,
            )
            for event, actor_name in db.execute(
                select(Audit, Staff.username)
                .outerjoin(Staff, Staff.id == Audit.actor)
                .where(Audit.scope == company_id)
                .order_by(Audit.occurred_at.desc(), Audit.id)
                .limit(100)
            )
        ]

    @app.get("/audit")
    def audit_list(staff=Depends(sec.identity), db=Depends(get_db)):
        if staff.role != "Owner":
            raise HTTPException(403)
        return [
            dict(
                id=a.id,
                actor=a.actor,
                actor_name=actor_name,
                company_name=company_name,
                reason=a.reason,
                permission=a.permission,
                scope=a.scope,
                target=a.target,
                request_id=a.request_id,
                safe_diff=a.safe_diff,
                result=a.result,
                occurred_at=a.occurred_at,
            )
            for a, actor_name, company_name in db.execute(
                select(Audit, Staff.username, Company.display_name)
                .outerjoin(Staff, Staff.id == Audit.actor)
                .outerjoin(Company, Company.id == Audit.scope)
                .order_by(Audit.occurred_at.desc(), Audit.id)
                .limit(100)
            )
        ]

    from .data_studio import add as add_data_studio

    add_data_studio(app)
    return app
