"""Central default-deny policy for outbound requests to paid providers.

Owner decision (issue #634, P0): no new paid VIN/EPC/parts/image requests. Every
transport that can spend money or credits must call :func:`require_allowed`
immediately before it opens a connection. Provider feature flags are *not*
enough: a request is allowed only when the provider is listed in
``CARPOT_PAID_PROVIDERS_ALLOWED`` **and** the owner's explicit acknowledgement
``CARPOT_PAID_PROVIDERS_OWNER_APPROVED=true`` is set. Both are absent by default,
so retries, background jobs, previews, direct endpoints and fallbacks are all
denied. Reading previously stored data never goes through this guard.
"""
import logging
import os
import threading
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

# provider -> (human label, hosts of its paid API). Hosts make a mis-wired call
# detectable even when a caller passes the wrong provider name.
PAID_PROVIDERS = {
    "partsbond": ("PartsBond (VIN, EPC, parts, images)", ("api.partsbond.com", "partsbond.com")),
    "plan_parts": ("Plan.Parts", ("plan.parts", "api.plan.parts")),
    "vincario": ("Vincario", ("api.vincario.com", "vincario.com")),
    "carapi": ("CarAPI", ("carapi.app", "carapi.dev")),
    "vinstate": ("VINState", ("vinstate.com", "api.vinstate.com")),
    "tecalliance": ("TecAlliance", ("tecalliance.net", "tecalliance.services")),
}


class PaidProviderBlocked(RuntimeError):
    """Raised instead of a paid request. Callers treat it as "provider unavailable"."""

    def __init__(self, provider, reason):
        super().__init__(f"Paid provider '{provider}' is blocked: {reason}")
        self.provider = provider
        self.reason = reason


_lock = threading.Lock()
_blocked_attempts = {}


def blocked_attempts():
    """Per-provider count of denied attempts in this process (tests, diagnostics)."""
    with _lock:
        return dict(_blocked_attempts)


def reset_counters():
    with _lock:
        _blocked_attempts.clear()


def _allowed_set(env):
    raw = env.get("CARPOT_PAID_PROVIDERS_ALLOWED", "")
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def is_allowed(provider, env=None):
    env = os.environ if env is None else env
    provider = (provider or "").strip().lower()
    if provider not in PAID_PROVIDERS:
        return False                                   # unknown paid provider: deny
    if env.get("CARPOT_PAID_PROVIDERS_OWNER_APPROVED", "").strip().lower() != "true":
        return False
    return provider in _allowed_set(env)


def provider_for_url(url):
    host = (urlsplit(str(url)).hostname or "").lower()
    for name, (_, hosts) in PAID_PROVIDERS.items():
        if any(host == h or host.endswith("." + h) for h in hosts):
            return name
    return None


def require_allowed(provider, *, url=None, env=None):
    """Raise :class:`PaidProviderBlocked` unless the owner explicitly allowed it."""
    named = (provider or "").strip().lower()
    by_url = provider_for_url(url) if url else None
    for name in {n for n in (named, by_url) if n}:
        if not is_allowed(name, env):
            with _lock:
                _blocked_attempts[name] = _blocked_attempts.get(name, 0) + 1
            log.warning("paid provider request denied: %s", name)
            raise PaidProviderBlocked(name, "default deny (issue #634): no new paid requests")
    if not named and not by_url:
        raise PaidProviderBlocked("unknown", "a paid transport must name its provider")


def status(env=None):
    """Read-only state for diagnostics/health: never includes credentials."""
    env = os.environ if env is None else env
    return {name: {"label": label, "allowed": is_allowed(name, env)}
            for name, (label, _) in PAID_PROVIDERS.items()}
