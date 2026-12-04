"""Billing owns grants and prices; CRM confirms success against Warehouse's projection."""
from hashlib import sha256
import json
import os
from urllib.parse import urlsplit

from fastapi import HTTPException
import httpx
from sqlalchemy import select

from app.services.control_peer import json_bytes
from .config import environment
from .models import SourceLink
from .warehouse_peer import call as warehouse_call


def available():
    return environment() in {"staging", "local"} and os.getenv("CONTROL_CENTER_BILLING_ADMIN_ENABLED") == "true"


def process(company, staff, data, db):
    if not available() or staff.role not in {"Owner", "Administrator"}:
        raise HTTPException(403, "Недостатньо прав для зміни тарифу")
    link = db.scalar(select(SourceLink).where(
        SourceLink.company_id == company.id, SourceLink.system == "billing",
        SourceLink.status == "verified", SourceLink.environment == "sandbox",
    ))
    if not link:
        raise HTTPException(409, "Зв’язок клієнта з Billing потребує перевірки")
    url = os.getenv("CONTROL_CENTER_BILLING_URL", "")
    key = os.getenv("CONTROL_CENTER_BILLING_KEY", "")
    domain = urlsplit(url)
    if (domain.scheme != "https" or not domain.hostname or domain.username or domain.password
            or domain.path or domain.query or domain.fragment or len(key.encode()) < 32):
        raise HTTPException(503, "Службове підключення Billing недоступне")
    if not link.source_id or not link.source_id.replace("-", "").isalnum() or len(link.source_id) > 80:
        raise HTTPException(409, "Зв’язок клієнта з Billing потребує перевірки")
    from bot.billing.transport import Transport

    path = "/v1/staff/warehouse/" + link.source_id + "/administration"
    payload = json_bytes(data.model_dump(mode="json"))
    proof = Transport(key.encode(), "control-center", "billing-api", "billing.staff.administration",
                      environment="sandbox").sign({
        "method": "POST", "path": path, "body_sha256": sha256(payload).hexdigest(),
        "binding_id": link.source_id, "workspace_id": company.workspace_id,
        "actor_id": staff.id, "role": staff.role,
    })
    try:
        with httpx.Client(timeout=httpx.Timeout(18, connect=3), follow_redirects=False) as http:
            with http.stream("POST", url + path, content=payload, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + proof,
            }) as response:
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 1_000_000:
                        raise ValueError("Response is too large")
                value = json.loads(raw)
                if response.status_code != 200:
                    detail = value.get("detail")
                    if response.status_code in {403, 404, 409, 422} and isinstance(detail, str):
                        raise HTTPException(response.status_code, detail)
                    raise ValueError("Invalid Billing response")
    except (httpx.HTTPError, ValueError, AttributeError):
        raise HTTPException(503, "Billing не підтвердив результат. Повторіть цей самий запит.") from None
    if data.phase != "execute":
        return value
    from .api import WarehouseOperation

    if value.get("result") != "committed" or not value.get("proof") or type(value.get("version")) is not int:
        raise HTTPException(503, "Billing не підтвердив призначення")
    warehouse_link = db.scalar(select(SourceLink).where(
        SourceLink.company_id == company.id, SourceLink.system == "warehouse",
        SourceLink.status == "verified", SourceLink.environment == company.environment,
        SourceLink.source_id == company.workspace_id,
    ))
    if not warehouse_link:
        raise HTTPException(409, "Зв’язок клієнта з Warehouse потребує перевірки")
    try:
        result = warehouse_call(company.workspace_id, staff, "billing.apply", WarehouseOperation(
            request_id=data.request_id,
            args={"proof": value["proof"], "version": value["version"]},
            reason=data.reason,
        ))
    except HTTPException as exc:
        raise HTTPException(503, "Billing зафіксував зміну. Повторіть цей самий запит, щоб підтвердити квоти у Warehouse.") from exc
    return result
