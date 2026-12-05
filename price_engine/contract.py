"""Contract carpot.price-reference.v1: request, result and signatures. See docs/CARPOT_PRICE_REFERENCE_V1.md."""
import hashlib
import hmac
import json
import re
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

CONTRACT = "carpot.price-reference.v1"
STATES = ("queued", "running", "completed", "no_results", "worker_offline", "failed", "cancelled")
TERMINAL = ("completed", "no_results", "failed", "cancelled")

# The request describes a part, never a person or one particular car.
_PERSONAL = re.compile(r"@|\+?\d(?:[\s()-]*\d){9,}")
_VIN = re.compile(r"(?<![A-Z0-9])(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-HJ-NPR-Z0-9]{17}(?![A-Z0-9])", re.I)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Placement(Strict):
    side: Literal["left", "right", "unknown"] = "unknown"
    position: Literal["front", "rear", "unknown"] = "unknown"
    mount: list[Literal["upper", "lower", "inner", "outer"]] = Field(default_factory=list, max_length=4)


class PriceRequest(Strict):
    """One position. There is deliberately no list of parts and no field for a VIN, customer or stock card."""
    canonical_type_id: UUID
    name: str = Field(min_length=2, max_length=200)
    oem: list[str] = Field(default_factory=list, max_length=30)
    manufacturer: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=60)
    generation: str = Field(default="", max_length=60)
    year: int | None = Field(default=None, ge=1950, le=2100)
    modification: str = Field(default="", max_length=120)
    engine: str = Field(default="", max_length=60)
    placement: Placement = Field(default_factory=Placement)
    condition: Literal["used", "damaged", "new_original"] = "used"
    assembly: Literal["complete", "bare"] | None = None
    currency: Literal["UAH", "USD"] = "UAH"

    @field_validator("name", "manufacturer", "model", "generation", "modification", "engine")
    @classmethod
    def no_personal_data(cls, value):
        if _PERSONAL.search(value) or _VIN.search(value):
            raise ValueError("personal data or a VIN is not accepted")
        return value

    @field_validator("oem")
    @classmethod
    def oem_codes(cls, value):
        for code in value:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./()-]{2,39}", code) or _VIN.search(code):
                raise ValueError("invalid OEM number")
        return value


class Submit(Strict):
    request: PriceRequest
    refresh: bool = False  # ask for a new search although a current result exists
    priority: Literal["point", "bulk"] = "point"  # a person waiting for one part goes before mass updates


class Outlier(Strict):
    amount: Decimal
    direction: Literal["low", "high"]


class MarketReference(Strict):
    currency: Literal["UAH", "USD"]
    found: int = Field(ge=0)
    accepted: int = Field(ge=0)
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    average: Decimal | None = None
    median: Decimal | None = None
    recommended: Decimal | None = None
    recommended_basis: Literal["average", "average_without_outliers"] | None = None
    outliers: list[Outlier] = Field(default_factory=list, max_length=500)
    limited_sample: bool
    searched_at: str
    observed_from: str | None = None
    observed_to: str | None = None
    confidence: Literal["none", "low", "medium", "high"]
    confidence_reasons: list[str] = Field(default_factory=list, max_length=20)


class Variant(Strict):
    """Accepted offers of one construction; the recommendation mixes them when the request does not choose."""
    oem: str
    assembly: Literal["complete", "bare", "unspecified"]
    technology: list[str]
    count: int = Field(ge=1)
    average: Decimal
    minimum: Decimal
    maximum: Decimal


class Rejection(Strict):
    reason: str = Field(max_length=60)
    reason_uk: str = Field(max_length=200)
    count: int = Field(ge=1)


class Search(Strict):
    local_offers: int = Field(ge=0)
    external: Literal["not_needed", "disabled", "used", "unavailable", "budget_exhausted"]
    external_pages: int = Field(default=0, ge=0)
    external_error: str = Field(default="", max_length=80)
    cached: bool = False


class Evidence(Strict):
    """Internal provenance of one accepted offer. Served only by the audit endpoint."""
    source: str = Field(max_length=40)
    article: str = Field(max_length=80)
    url: str = Field(max_length=2000)
    title: str = Field(max_length=500)
    oem: str = Field(max_length=80)
    condition: str = Field(max_length=80)
    amount: Decimal
    observed_at: str
    tier: Literal["exact_oem", "name_model", "compatible_link"]
    origin: str = Field(max_length=80)
    flags: list[str] = Field(default_factory=list)


class PriceResult(Strict):
    contract: Literal["carpot.price-reference.v1"] = CONTRACT
    engine: str = Field(max_length=40)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["completed", "no_results"]
    is_sale_price: Literal[False] = False
    market_reference: MarketReference
    tiers: dict[Literal["exact_oem", "name_model", "compatible_link"], int]
    variants: list[Variant] = Field(default_factory=list, max_length=30)
    rejections: list[Rejection] = Field(default_factory=list, max_length=40)
    search: Search
    evidence: list[Evidence] = Field(default_factory=list, max_length=200)


PUBLIC_FIELDS = ("contract", "engine", "status", "is_sale_price", "market_reference", "tiers", "variants", "rejections", "search")


def public_result(result):
    """What a client interface may show: no source names, links, titles or article numbers."""
    return {k: result[k] for k in PUBLIC_FIELDS}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def fingerprint(request: PriceRequest):
    """Identity of the question: equal questions share one job and one cached answer."""
    data = request.model_dump(mode="json")
    for key in ("name", "manufacturer", "model", "generation", "modification", "engine"):
        data[key] = " ".join(data[key].casefold().split())
    data["oem"] = sorted({re.sub(r"[\s.-]+", "", code).upper() for code in data["oem"]})
    data["placement"]["mount"] = sorted(set(data["placement"]["mount"]))
    return hashlib.sha256(canonical([CONTRACT, data])).hexdigest()


def sign(key: str, purpose: str, payload) -> str:
    return hmac.new(key.encode(), purpose.encode() + b"\n" + canonical(payload), hashlib.sha256).hexdigest()


def verified(key: str, purpose: str, payload, signature) -> bool:
    return hmac.compare_digest(sign(key, purpose, payload), str(signature))
