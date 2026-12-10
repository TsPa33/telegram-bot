"""Client of the private VIN Intelligence API (Debian): NHTSA local + ASTRA + rules run
there; Oracle resolution and business logic stay in the Warehouse (ADR variant C).

Authenticated with a bearer token over TLS / a private network; bounded timeout; an
outage is "unavailable", never "no data". The API is free (CarPot's own service).
"""
import time

import httpx

from app.services.vin_intelligence import evidence as ev
from app.services.vin_intelligence.providers.base import (OK, PATTERN, RULES, TECHNICAL, UNAVAILABLE,
                                                            ProviderInfo, ProviderResult)

INFO = ProviderInfo(name="remote", version="vin-intelligence-api/1", kind="remote_service",
                    capabilities=(PATTERN, RULES, TECHNICAL), license="CarPot service over public/open data",
                    retention_allowed=True, cost_per_request=0.0)


class RemoteDecoder:
    info = INFO

    def __init__(self, base_url, token, timeout=3.5, transport=None, proxy=None):
        if not base_url.startswith("https://") and "://127.0.0.1" not in base_url and "://localhost" not in base_url \
                and ".ts.net" not in base_url and "://100." not in base_url:
            raise ValueError("VIN Intelligence API must be reached over TLS or a private network")
        self.base_url, self.token, self.timeout, self.transport = base_url.rstrip("/"), token, timeout, transport
        # Optional private HTTP proxy into the tailnet, e.g. the existing Railway relay
        # http://carpot-aleto-tailnet-proxy.railway.internal:1056 (same pattern as Aleto/Oracle).
        self.proxy = proxy

    def lookup(self, vin):
        started = time.perf_counter()
        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport, follow_redirects=False,
                              **({"proxy": self.proxy} if self.proxy else {})) as client:
                response = client.post(self.base_url + "/v1/decode", json={"vin": vin["vin"]},
                                       headers={"Authorization": "Bearer " + self.token})
            if response.status_code != 200:
                raise RuntimeError(f"status {response.status_code}")
            body = response.json()
            observations = [ev.Observation(**o) for o in body.get("observations", [])]
            status = body.get("status", OK)
            return ProviderResult(INFO.name, status, observations, configurations=body.get("configurations", []),
                                  detail={"providers": body.get("providers", {}), "versions": body.get("versions", {})},
                                  elapsed_ms=(time.perf_counter() - started) * 1000)
        except Exception as error:
            return ProviderResult(INFO.name, UNAVAILABLE, error=type(error).__name__,
                                  elapsed_ms=(time.perf_counter() - started) * 1000)
