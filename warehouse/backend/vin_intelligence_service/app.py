"""Private VIN Intelligence API (Debian). Decoding only: NHTSA vPIC local, ASTRA, rules.

    VIN_INTELLIGENCE_VPIC_DSN=postgresql://vin_ro@127.0.0.1:5433/vpic
    VIN_INTELLIGENCE_ASTRA_DSN=postgresql://vin_ro@127.0.0.1:5433/vin_intelligence
    VIN_INTELLIGENCE_TOKENS=<token1>,<token2>        # rotation: several accepted
    uvicorn vin_intelligence_service.app:app --host 127.0.0.1 --port 8640

Bind to localhost/Tailscale only; TLS terminates at the private reverse proxy.
No paid provider, no Oracle, no Warehouse database, no client data stored.
"""
import hmac
import os
import threading
import time
from collections import deque

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from app.services.vin_intelligence import CONTRACT_VERSION, paid_guard
from app.services.vin_intelligence.engine import Engine
from app.services.vin_intelligence.providers.astra import Astra
from app.services.vin_intelligence.providers.nhtsa_local import NhtsaLocal
from app.services.vin_intelligence.providers.rules import Rules, vpic_wmi_lookup

app = FastAPI(title="CarPot VIN Intelligence API", version=CONTRACT_VERSION, docs_url=None, redoc_url=None)
_engine = None
_lock = threading.Lock()
_inflight = threading.BoundedSemaphore(int(os.getenv("VIN_INTELLIGENCE_MAX_CONCURRENCY", "16")))
_latency = deque(maxlen=2000)


def engine():
    global _engine
    with _lock:
        if _engine is None:
            vpic, astra_dsn = os.environ["VIN_INTELLIGENCE_VPIC_DSN"], os.environ["VIN_INTELLIGENCE_ASTRA_DSN"]
            _engine = Engine([NhtsaLocal(vpic), Astra(astra_dsn), Rules(wmi_lookup=vpic_wmi_lookup(vpic))],
                             catalogue=None, timeout=float(os.getenv("VIN_INTELLIGENCE_TIMEOUT", "3")))
        return _engine


def authorize(header):
    tokens = [t.strip() for t in os.getenv("VIN_INTELLIGENCE_TOKENS", "").split(",") if len(t.strip()) >= 32]
    supplied = (header or "").removeprefix("Bearer ").strip()
    if not tokens or not any(hmac.compare_digest(supplied, t) for t in tokens):
        raise HTTPException(401, "unauthorized")


class DecodeRequest(BaseModel):
    vin: str = Field(min_length=1, max_length=40)


@app.get("/health")
def health():
    return {"status": "ok", "contract": CONTRACT_VERSION}


@app.get("/ready")
def ready():
    e = engine()
    checks = {}
    for provider in e.providers:
        t = time.perf_counter()
        from app.services.vin_intelligence.vin import validate
        r = provider.lookup(validate("YV4A22PK2G1092943"))
        checks[provider.info.name] = {"status": r.status, "ms": round((time.perf_counter() - t) * 1000, 1),
                                      "version": provider.info.version}
    ok = all(c["status"] != "unavailable" for c in checks.values())
    if not ok:
        raise HTTPException(503, {"providers": checks})
    return {"status": "ready", "providers": checks, "paid_providers": paid_guard.status()}


@app.post("/v1/decode")
def decode(body: DecodeRequest, authorization: str = Header(default="")):
    authorize(authorization)
    if not _inflight.acquire(timeout=2):
        raise HTTPException(429, "busy")
    t = time.perf_counter()
    try:
        result = engine().decode(body.vin)
    finally:
        _inflight.release()
        _latency.append((time.perf_counter() - t) * 1000)
    if result.get("status") == "invalid_vin":
        raise HTTPException(422, "invalid VIN")
    return {
        "contract": CONTRACT_VERSION, "vin": result["vin"],
        "status": "ok" if result["observations"] else "no_data",
        "observations": [o.to_dict() for o in result["observations"]],
        "configurations": result["configurations"],
        "providers": result["providers"],
        "versions": {p.info.name: p.info.version for p in engine().providers},
        "elapsed_ms": result["elapsed_ms"],
    }


@app.get("/metrics")
def metrics(authorization: str = Header(default="")):
    authorize(authorization)
    values = sorted(_latency)
    pick = lambda q: round(values[min(len(values) - 1, int(q * len(values)))], 1) if values else None
    return {"requests": len(values), "p50_ms": pick(0.5), "p95_ms": pick(0.95), "p99_ms": pick(0.99),
            "max_ms": round(values[-1], 1) if values else None}
