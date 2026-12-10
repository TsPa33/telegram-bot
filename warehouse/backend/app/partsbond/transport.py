"""Documented PartsBond methods only. No retry: an unanswered paid request stays uncertain until a person decides."""
import hashlib
import json
import os
import re

import httpx

from app.partsbond import PartsBondError

BASE = "https://api.partsbond.com"
MAX_BYTES = 24 * 1024 * 1024
# name -> path, required, optional, credits of one answered request by the provider's console (None = not published)
METHODS = {
    "vin": ("/api/cars/vin", ("vin",), ("brandCode", "market"), 80),
    "group": ("/api/cars/group", ("mcid", "brandCode", "vin"), (), 1),
    "structure": ("/api/cars/structure", ("brandCode", "mcid", "num", "vin"),
                  ("level", "p_name", "subgroup", "object_id", "full_condition_path"), 1),
    "part": ("/api/cars/part", ("brandCode", "mcid", "num", "mid", "subgroup", "vin"), ("filter",), 1),
    "oem_search": ("/api/engine/parts/search", ("pid",), (), None),
    "oem_info": ("/api/parts/baseinfo", ("pid", "brandCode"), (), None),
    "oem_replace": ("/api/parts/replace", ("pid", "brandCode"), (), None),
    "oem_vehicles": ("/api/parts/generacars", ("part",), ("page",), None),
}
CODES = {0: "за цим запитом немає даних", 4: "некоректний VIN", 5: "сервіс зайнятий", 400: "недостатньо кредитів",
         401: "доступ відхилено", 999: "некоректні параметри", 4001: "марку не визначено", 4003: "VIN відповідає кільком авто",
         4005: "VIN відповідає кільком моделям", 5005: "потрібен повний номер", 5006: "для моделі немає даних"}
STOP = {400, 401}  # the rest of a batch would fail the same way
SECRET = re.compile(r"((?:open_id|token|secret_key|secret)=)[^&\s\"']+", re.I)


class Refused(PartsBondError):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code

    @property
    def stops_batch(self):
        return self.code in STOP or self.code is None


def redact(text, *secrets):
    text = SECRET.sub(r"\1[REDACTED]", str(text))
    for value in secrets:
        if value:
            text = text.replace(value, "[REDACTED]")
    return text


def credentials(env=os.environ):
    """(open_id, request token). The token is md5(open_id + secret key); a ready token is never hashed again."""
    open_id = env.get("PARTSBOND_OPEN_ID", "").strip()
    token, secret = env.get("PARTSBOND_API_TOKEN", "").strip(), env.get("PARTSBOND_SECRET_KEY", "").strip()
    if not open_id or bool(token) == bool(secret):
        raise PartsBondError("Потрібні PARTSBOND_OPEN_ID і рівно одне з PARTSBOND_API_TOKEN або PARTSBOND_SECRET_KEY")
    if token and not re.fullmatch(r"[0-9a-fA-F]{32}", token):
        raise PartsBondError("PARTSBOND_API_TOKEN має бути готовим токеном із 32 символів")
    return open_id, token or hashlib.md5((open_id + secret).encode()).hexdigest()


def request_params(method, params):
    """Validated business parameters. Opaque ids go through unchanged."""
    if method not in METHODS:
        raise PartsBondError("Невідомий метод PartsBond")
    _, required, optional, _ = METHODS[method]
    unknown = set(params) - set(required) - set(optional)
    missing = [k for k in required if params.get(k) in (None, "")]
    if unknown or missing:
        raise PartsBondError(f"Параметри методу {method}: зайві {sorted(unknown)}, відсутні {missing}")
    return {k: str(v) for k, v in sorted(params.items()) if v not in (None, "")}


def validate(raw):
    """The HTTP status says nothing about the result: only JSON code 1 with data is a success."""
    try:
        body = json.loads(raw)
    except ValueError:
        raise Refused(None, "Відповідь PartsBond не є JSON") from None
    code = body.get("code") if isinstance(body, dict) else None
    if isinstance(code, str) and code.isdigit():
        code = int(code)
    if type(code) is not int:
        raise Refused(None, "Невідомий формат відповіді PartsBond")
    if code != 1:
        raise Refused(code, f"PartsBond: {CODES.get(code, 'невідомий код ' + str(code))}")
    if not isinstance(body.get("data"), (dict, list)) or not body["data"]:
        raise Refused(0, "PartsBond повернув успішний код без даних")
    return body


def _paid_guard():
    """Central default-deny (issue #634): no new paid PartsBond request without explicit owner approval."""
    from app.services.vin_intelligence.paid_guard import PaidProviderBlocked, require_allowed
    try:
        require_allowed("partsbond", url=BASE)
    except PaidProviderBlocked:
        raise PartsBondError("Нові платні запити PartsBond заборонено політикою CarPot") from None


class Client:
    """One request, one answer. Off unless PARTSBOND_LIVE=true, so a web process can never spend credits by accident."""

    def __init__(self, env=os.environ, transport=None):
        if env.get("PARTSBOND_LIVE", "").lower() != "true":
            raise PartsBondError("Звернення до PartsBond вимкнені (PARTSBOND_LIVE)")
        _paid_guard()
        self.open_id, self.token = credentials(env)
        self.http = httpx.Client(base_url=BASE, transport=transport, timeout=httpx.Timeout(60, connect=10), follow_redirects=False,
                                 headers={"Accept": "application/json"})
        # httpx logs full request URLs at INFO and these carry the token.
        import logging
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)

    def get(self, method, params):
        _paid_guard()                                   # checked again for every request: env may change
        query = {**request_params(method, params), "open_id": self.open_id, "token": self.token}
        try:
            with self.http.stream("GET", METHODS[method][0], params=query) as response:
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_BYTES:
                        raise PartsBondError("Відповідь PartsBond завелика")
        except httpx.HTTPError as error:
            raise PartsBondError("PartsBond не відповів: " + redact(type(error).__name__, self.token, self.open_id)) from None
        if response.status_code in (301, 302, 303, 307, 308):
            raise PartsBondError("PartsBond відповів переадресацією")
        return bytes(raw)
