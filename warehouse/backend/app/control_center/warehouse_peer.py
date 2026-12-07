"""CRM tenant authorization stays in the control API. This module transports only scoped operations."""
import json
import os
from urllib.parse import urlsplit

from fastapi import HTTPException
import httpx

from app.services import control_peer
from .config import environment


def configured():
    url = os.getenv("CONTROL_CENTER_WAREHOUSE_OPERATIONS_URL", "")
    key = os.getenv("CONTROL_CENTER_WAREHOUSE_OPERATIONS_KEY", "")
    origin = urlsplit(url)
    if (
        environment() not in {"staging", "local"} or origin.scheme != "https"
        or not origin.hostname or origin.username or origin.password or origin.path
        or origin.query or origin.fragment or len(key.encode()) < 32
    ):
        raise HTTPException(503, "Службове підключення до Warehouse недоступне")
    return url, key


def call(workspace, staff, action, command):
    if not control_peer.permitted(staff.role, action):
        raise HTTPException(403, "Недостатньо прав для цієї дії")
    url, key = configured()
    payload = control_peer.json_bytes({
        "workspace_id": workspace, "actor_id": staff.id, "role": staff.role,
        "request_id": str(command.request_id), "action": action,
        "args": command.args, "reason": command.reason,
    })
    if len(payload) > (1_048_576 if action == "vinbase.import" else 65536):
        raise HTTPException(422, "Завеликий запит")
    try:
        with httpx.Client(timeout=httpx.Timeout(20, connect=3), follow_redirects=False) as http:
            with http.stream("POST", url + control_peer.PATH, content=payload, headers={
                "Content-Type": "application/json",
                "X-Control-Proof": control_peer.sign_request(key, payload),
            }) as response:
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 1_000_000:
                        raise ValueError("Response is too large")
                value = json.loads(raw)
                if response.status_code != 200:
                    detail = value.get("detail")
                    if response.status_code in {402, 403, 404, 409, 413, 422}:
                        raise HTTPException(
                            response.status_code, detail if isinstance(detail, str) else "Warehouse відхилив запит"
                        )
                    raise ValueError("Invalid service response")
                return value
    except (httpx.HTTPError, ValueError, AttributeError):
        if action in {"vinbase.decode", "vinbase.retry"}:
            raise HTTPException(503, "Результат не підтверджено. Не повторюйте платний запит; перевірте VIN та журнал.") from None
        raise HTTPException(503, "Не вдалося підтвердити результат у Warehouse. Повторіть цей самий запит.") from None
