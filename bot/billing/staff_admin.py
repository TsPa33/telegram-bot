"""Scoped sandbox administrative grants. These publish rights without invoices or settlements."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from uuid import UUID

from fastapi import HTTPException, Request
from psycopg2.extras import Json
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .catalogue import CATALOGUE, monthly_end
from .global_core import utcnow
from .models import BillingError, Conflict, Forbidden
from .service import fingerprint, uid
from .transport import Transport

ADMIN_SCOPE = "billing.staff.administration"
ADMIN_ROLES = {"Owner", "Administrator"}


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phase: str = Field(pattern="^(view|preview|execute)$")
    operation: str | None = Field(default=None, pattern="^(assign|change|extend|slots|trial|grace)$")
    sku: str | None = Field(default=None, max_length=80)
    request_id: UUID
    reason: str | None = Field(default=None, min_length=3, max_length=300)
    preview_id: str | None = Field(default=None, max_length=4096)
    confirm: bool = False


def key_for(peer_keys):
    dedicated = os.getenv("BILLING_STAFF_READ_KEY", "").encode()
    candidate = dedicated or peer_keys.get("control-center", b"")
    if len(candidate) < 32 or any(candidate == key for name, key in peer_keys.items() if name != "control-center"):
        return None
    return candidate


def selected(c, workspace, binding, *, lock):
    c.execute(
        "SELECT b.*,l.peer FROM billing.bindings b JOIN billing.product_links l ON l.binding_id=b.id "
        "WHERE b.id=%s AND b.workspace_id=%s AND b.product='warehouse' AND l.environment='sandbox'",
        (binding, workspace),
    )
    linked = c.fetchone()
    if not linked:
        raise Forbidden("Зв’язок клієнта з Billing не підтверджено")
    if lock:
        c.execute("SELECT id FROM billing.accounts WHERE id=%s FOR UPDATE", (linked["account_id"],))
        c.fetchone()
    c.execute(
        "SELECT id,projection_version FROM billing.subscriptions WHERE binding_id=%s" + (" FOR UPDATE" if lock else ""),
        (binding,),
    )
    subscription = c.fetchone()
    payload = {}
    if subscription:
        c.execute("SELECT payload FROM billing.outbox WHERE aggregate_id=%s AND topic='billing.entitlement.snapshot.v2' ORDER BY version DESC LIMIT 1",
                  (subscription["id"],))
        event = c.fetchone()
        payload = event["payload"] if event else {}
    return linked, subscription, payload


def ensure_eligible(c, link, subscription):
    if not subscription:
        return
    c.execute(
        "SELECT 1 FROM billing.invoices i JOIN billing.periods p ON i.period_id=p.id "
        "WHERE p.subscription_id=%s AND (i.status='paid' OR i.status='open') LIMIT 1",
        (subscription["id"],),
    )
    if c.fetchone():
        raise Conflict("Рахунки або платіжний період потребують штатного сценарію Billing")
    c.execute("SELECT 1 FROM billing.warehouse_trials WHERE account_id=%s", (link["account_id"],))
    return bool(c.fetchone())


def interval(product, start, end, kind, plan=None):
    return {
        "kind": kind, "plan": plan or product.sku.split(".")[-1], "sku": product.sku,
        "plan_version": product.version, "effective_from": start.isoformat(), "effective_until": end.isoformat(),
        "vehicle_capacity": product.vehicle_capacity, "employee_seats": product.employees,
    }


def interval_dates(row):
    return datetime.fromisoformat(row["effective_from"]), datetime.fromisoformat(row["effective_until"])


def propose(data, intervals, trial_used, at):
    current = next((row for row in intervals if row["kind"] != "addon"
                    and interval_dates(row)[0] <= at < interval_dates(row)[1]), None)
    sku = CATALOGUE.get(data.sku or "")
    operation = data.operation
    future = [row for row in intervals if row["kind"] != "addon" and interval_dates(row)[0] > at]
    if operation == "slots":
        if not current or not sku or sku.kind != "addon":
            raise Conflict("Для додаткових слотів потрібен чинний тариф і пакет")
        return [*intervals, interval(sku, at, interval_dates(current)[1], "addon", current["plan"])]
    if operation in {"assign", "change", "trial"} and (not sku or sku.kind != "base"):
        raise Conflict("Виберіть Standard або Premium")
    if operation == "trial":
        if current or future or trial_used or intervals:
            raise Conflict("Пробний період надається один раз до першого тарифу")
        return [interval(sku, at, at + timedelta(days=10), "trial")]
    if operation == "assign":
        if current or future:
            raise Conflict("Поточний тариф уже призначено")
        return [*intervals, interval(sku, at, monthly_end(at), "administrative")]
    if operation == "change":
        if not current or future or current["kind"] != "administrative":
            raise Conflict("Зміна доступна для поточного адміністративного тарифу без наступного періоду")
        start, end = interval_dates(current)
        shortened = {**current, "effective_until": at.isoformat()}
        earlier = [row for row in intervals if row is not current]
        return [*earlier, *([shortened] if at > start else []), interval(sku, at, end, "administrative")]
    if operation == "extend":
        if not current or current["kind"] != "administrative":
            raise Conflict("Потрібен чинний адміністративний тариф")
        last = max((row for row in intervals if row["kind"] != "addon"), key=lambda row: interval_dates(row)[1])
        end = interval_dates(last)[1]
        return [*intervals, interval(CATALOGUE[last["sku"]], end, monthly_end(end), "administrative")]
    if operation == "grace":
        finished = [row for row in intervals if row["kind"] == "administrative" and interval_dates(row)[1] <= at]
        if current or future or not finished:
            raise Conflict("Потрібен завершений адміністративний тариф")
        last = max(finished, key=lambda row: interval_dates(row)[1])
        end = interval_dates(last)[1] + timedelta(hours=72)
        if at >= end:
            raise Conflict("Пільговий період уже завершено")
        return [*intervals, interval(CATALOGUE[last["sku"]], at, end, "administrative")]
    raise Conflict("Оберіть дію з тарифом")


def remember(c, proof):
    c.execute("INSERT INTO billing.api_receipts VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING nonce",
              ("control-center", proof["jti"], datetime.fromtimestamp(proof["exp"], timezone.utc)))
    if not c.fetchone():
        raise Conflict("Службовий запит уже використано")


def register(app, db, peer_keys, limiter, delivery):
    @app.post("/v1/staff/warehouse/{binding}/administration")
    async def administration(binding: str, request: Request):
        key = key_for(peer_keys)
        if db.environment != "sandbox" or not key or os.getenv("BILLING_STAFF_ADMIN_ENABLED") != "true":
            raise HTTPException(404, "Адміністративні тарифи недоступні")
        limiter.acquire()
        raw = await request.body()
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or len(raw) > 16384 or len(binding) > 80:
            raise HTTPException(401)
        transport = Transport(key, "control-center", "billing-api", ADMIN_SCOPE, environment="sandbox")
        preview_transport = Transport(key, "billing-api", "billing-api", ADMIN_SCOPE + ".preview", environment="sandbox")
        try:
            proof = transport.verify(auth[7:])
            payload = proof["payload"]
            data = Command.model_validate_json(raw)
            if not isinstance(payload, dict) or (
                payload.get("method") != "POST" or payload.get("path") != request.url.path
                or payload.get("body_sha256") != sha256(raw).hexdigest()
                or payload.get("binding_id") != binding or payload.get("role") not in ADMIN_ROLES
            ):
                raise Forbidden("Недійсний службовий запит")
            actor = str(UUID(payload["actor_id"]))
            workspace = str(UUID(payload["workspace_id"]))
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPException(401, "Недійсний службовий запит") from None

        def run():
            with db.transaction() as c:
                remember(c, proof)
                link, subscription, before = selected(c, workspace, binding, lock=data.phase == "execute")
                intervals = before.get("intervals", [])
                version = subscription["projection_version"] if subscription else 0
                allowed = workspace in {value.strip() for value in os.getenv("BILLING_CONTROL_TEST_WORKSPACES", "").split(",")}
                if data.phase == "view":
                    return {"products": [vars(product) for product in CATALOGUE.values()],
                            "intervals": intervals, "version": version, "can_manage": allowed}
                if not allowed:
                    raise Forbidden("Потрібен підтверджений тестовий акаунт Billing")
                identity = [workspace, binding, actor, data.operation, data.sku]
                command_hash = fingerprint([identity, data.reason, data.preview_id])
                if data.phase == "execute":
                    if not data.confirm or not (data.reason or "").strip():
                        raise Conflict("Підтвердьте зміни й укажіть причину")
                    c.execute("SELECT actor_id,fingerprint,event_id FROM billing.staff_grants WHERE binding_id=%s AND request_id=%s",
                              (binding, str(data.request_id)))
                    prior = c.fetchone()
                    if prior:
                        if prior["actor_id"] != actor or prior["fingerprint"] != command_hash:
                            raise Conflict("Ключ уже використано для іншої зміни")
                        c.execute("SELECT * FROM billing.outbox WHERE id=%s", (prior["event_id"],))
                        old = c.fetchone()
                        return {"result": "committed", "version": old["version"], "proof": delivery._proof(old, link["peer"])}
                trial_used = ensure_eligible(c, link, subscription) or bool(before.get("trial_used"))
                if data.operation == "grace":
                    c.execute("SELECT 1 FROM billing.staff_grants WHERE binding_id=%s AND changes->>'operation'='grace' LIMIT 1", (binding,))
                    if c.fetchone():
                        raise Conflict("Пільговий період уже надано")
                at = utcnow()
                if data.phase == "preview":
                    changed = propose(data, intervals, trial_used, at)
                    return {"before": intervals, "after": changed,
                            "preview_id": preview_transport.sign({"identity": identity, "version": version, "at": at.isoformat(), "hash": fingerprint(changed)})}
                try:
                    checked = preview_transport.verify(data.preview_id)["payload"]
                    at = datetime.fromisoformat(checked["at"])
                    changed = propose(data, intervals, trial_used, at)
                    if checked["identity"] != identity or checked["version"] != version or checked["hash"] != fingerprint(changed):
                        raise BillingError("Preview changed")
                except (ValueError, KeyError, TypeError):
                    raise Conflict("Тариф змінився або час підтвердження минув. Оновіть перегляд.") from None
                if len(changed) > 1000:
                    raise Conflict("Досягнуто межі історії тарифу")
                if data.operation == "trial":
                    c.execute("INSERT INTO billing.warehouse_trials VALUES (%s,%s,%s,%s)",
                              (link["account_id"], changed[-1]["plan"], at, at + timedelta(days=10)))
                    trial_used = True
                if not subscription:
                    c.execute("INSERT INTO billing.subscriptions(id,account_id,binding_id,sku,plan_version) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                              (uid(), link["account_id"], binding, changed[-1]["sku"], changed[-1]["plan_version"]))
                    subscription = c.fetchone()
                c.execute("UPDATE billing.subscriptions SET projection_version=projection_version+1 WHERE id=%s RETURNING projection_version",
                          (subscription["id"],))
                version = c.fetchone()["projection_version"]
                event = uid()
                snapshot = dict(schema_version=2,event_id=event,environment="sandbox",activates_real_services=False,
                                billing_account_id=link["account_id"],workspace_id=workspace,product="warehouse",
                                subscription_id=subscription["id"],version=version,trial_used=trial_used,intervals=changed)
                c.execute("INSERT INTO billing.outbox(id,account_id,aggregate_id,version,topic,payload) VALUES (%s,%s,%s,%s,'billing.entitlement.snapshot.v2',%s)",
                          (event, link["account_id"], subscription["id"], version, Json(snapshot)))
                c.execute("INSERT INTO billing.staff_grants(binding_id,request_id,actor_id,fingerprint,reason,event_id,changes) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                          (binding, str(data.request_id), actor, command_hash, data.reason.strip(), event, Json({"operation": data.operation, "before": intervals, "after": changed})))
                return {"result": "committed", "version": version, "proof": delivery._proof({"payload": snapshot}, link["peer"])}

        try:
            return await run_in_threadpool(run)
        except Forbidden as exc:
            raise HTTPException(403, str(exc)) from None
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from None
        except (BillingError, ValidationError):
            raise HTTPException(422, "Не вдалося перевірити тарифну дію") from None
