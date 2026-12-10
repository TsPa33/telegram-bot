"""Provider adapter contract. A new source is one class; the core does not change."""
from dataclasses import dataclass, field
from typing import Protocol

EXACT_VIN = "exact_vin_lookup"
PATTERN = "vin_pattern_matching"
RULES = "manufacturer_rules"
TECHNICAL = "technical_configuration_lookup"
CATALOGUE = "vehicle_catalogue_lookup"

OK, NO_DATA, UNAVAILABLE, SKIPPED = "ok", "no_data", "unavailable", "skipped"


@dataclass(frozen=True)
class ProviderInfo:
    name: str
    version: str
    kind: str                      # local_database | open_data | rules | carpot_cache | remote_service
    capabilities: tuple
    license: str
    retention_allowed: bool        # may observations be stored in the CarPot registry
    cost_per_request: float        # must be 0 for every enabled provider (free-only policy)
    fields: tuple = ()
    independence_group: str = ""


@dataclass
class ProviderResult:
    provider: str
    status: str
    observations: list = field(default_factory=list)
    configurations: list = field(default_factory=list)   # pattern candidates (never facts)
    detail: dict = field(default_factory=dict)
    elapsed_ms: float = 0.0
    error: str = ""                 # internal; never shown to end users


class Provider(Protocol):
    info: ProviderInfo

    def lookup(self, vin: dict) -> ProviderResult:
        """``vin`` is the validated dict from :func:`vin.validate`."""
