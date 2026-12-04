"""The question of contract carpot.price-reference.v1. The answer a client may see is built in warehouse.py."""
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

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
