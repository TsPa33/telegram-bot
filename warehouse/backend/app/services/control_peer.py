"""Bounded signed request shared by the CRM and the Warehouse staff endpoint."""
import base64
import hashlib
import hmac
import json
import time
from uuid import UUID, uuid4

PATH = "/internal/control/warehouse-operations"
READ_ACTIONS = frozenset({
    "vehicles.list", "parts.list", "account.read", "team.list", "history.list",
    "vehicles.preview", "parts.preview", "vin.read", "catalogue.read",
    "intake.identity", "intake.call", "vehicles.coverage", "vehicles.change-preview",
    "vinbase.list", "vinbase.read",
})
# Reads that belong to adding or changing a vehicle: only for staff who may add vehicles.
INTAKE_READS = frozenset({"intake.identity", "intake.call", "vehicles.change-preview"})
VEHICLE_CHANGES = frozenset({"vehicles.modification", "vehicles.catalogue-refresh"})
ROLES = {
    "Owner": None,
    "Administrator": None,
    "Manager": READ_ACTIONS | {
        "vehicles.create", "vehicles.update", "vehicles.archive", "vehicles.remove",
        "parts.create", "parts.update", "parts.price", "parts.quantity",
        "parts.archive", "account.update", *VEHICLE_CHANGES,
    },
    "Support": READ_ACTIONS - {"history.list"},
}


def permitted(role, action):
    if action.startswith("vinbase."):
        return role == "Owner" and action in {"vinbase.list", "vinbase.read", "vinbase.import", "vinbase.decode", "vinbase.reprocess", "vinbase.release", "vinbase.retry", "vinbase.configure", "vinbase.access"}
    allowed = ROLES.get(role, ())
    if action in INTAKE_READS:
        return allowed is None or "vehicles.create" in allowed
    if action == "catalogue.read":
        return role in {"Owner", "Administrator"}
    if action == "vehicles.purge":
        return role == "Owner"
    return allowed is None or action in allowed


def json_bytes(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


def seal(key, payload):
    if len(key.encode()) < 32:
        raise ValueError("Dedicated service key required")
    data = base64.urlsafe_b64encode(json_bytes(payload)).decode()
    signature = hmac.digest(key.encode(), data.encode(), "sha256").hex()
    return data + "." + signature


def unseal(key, token):
    if len(token) > 4096:
        raise ValueError("Invalid proof")
    data, signature = token.split(".")
    expected = hmac.digest(key.encode(), data.encode(), "sha256").hex()
    if len(key.encode()) < 32 or not hmac.compare_digest(expected, signature):
        raise ValueError("Invalid proof")
    return json.loads(base64.b64decode(data, altchars=b"-_", validate=True))


def sign_request(key, body):
    stamp = int(time.time())
    return seal(key, {
        "iss": "control-center", "aud": "warehouse", "environment": "staging",
        "method": "POST", "path": PATH, "iat": stamp, "exp": stamp + 45,
        "nonce": str(uuid4()), "body_sha256": hashlib.sha256(body).hexdigest(),
    })


def verify_request(key, proof, body):
    try:
        value = unseal(key, proof)
        stamp = int(time.time())
        if (
            value["iss"] != "control-center" or value["aud"] != "warehouse"
            or value["environment"] != "staging" or value["method"] != "POST"
            or value["path"] != PATH or not value["iat"] <= stamp < value["exp"]
            or value["exp"] - value["iat"] != 45
            or str(UUID(value["nonce"])) != value["nonce"]
            or value["body_sha256"] != hashlib.sha256(body).hexdigest()
        ):
            raise ValueError("Invalid service proof")
        return value["nonce"], value["exp"]
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError) as exc:
        raise ValueError("Invalid service proof") from exc
