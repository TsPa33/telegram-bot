from uuid import UUID
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
import re
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Text100 = Annotated[str, Field(min_length=1, max_length=100)]
Money = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Credentials(Input):
    email: Annotated[str, Field(min_length=3, max_length=254)]
    password: Annotated[str, Field(min_length=12, max_length=128)]

    @field_validator("email")
    @classmethod
    def email_valid(cls, v):
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", v):
            raise ValueError("Некоректна електронна пошта")
        return v.lower()

    @field_validator("password", mode="before")
    @classmethod
    def preserve_password(cls, v):
        # Passwords must not silently lose leading/trailing whitespace.
        if isinstance(v, str) and v != v.strip():
            raise ValueError("Пароль не повинен починатися чи закінчуватися пробілами")
        return v


class Registration(Credentials):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    referral_code: str | None = Field(default=None, pattern=r"^[A-F0-9]{16}$")


class VinConflict(Input):
    primary: str = Field(max_length=200)
    secondary: str = Field(max_length=200)


class VinAttribute(Input):
    alternative: str | None = Field(default=None,max_length=200)
    alternative_source: str | None = Field(default=None,max_length=100)
    label: str = Field(min_length=1,max_length=120)
    value: str = Field(max_length=200)
    source: str = Field(max_length=100)


class VinYearObservation(Input):
    reported_year: Annotated[str,Field(max_length=80)] | int | None = None
    reason: Literal['provider_model_year_uncertain']
    codes: list[Annotated[str,Field(max_length=10)]] = Field(default_factory=list,max_length=20)


class VinDiagnostics(Input):
    year_observation: VinYearObservation | None = None


class VinDetails(Input):
    diagnostics: VinDiagnostics = Field(default_factory=VinDiagnostics)
    consistency_issues: dict[str,Annotated[str,Field(max_length=500)]] = Field(default_factory=dict,max_length=40)
    additional: dict[str,VinAttribute] = Field(default_factory=dict,max_length=40)
    decoded_additional: dict[str,VinAttribute] = Field(default_factory=dict,max_length=40)
    conflicts: dict[str,VinConflict] = Field(default_factory=dict,max_length=40)
    characteristics: dict[str,str|int|float|None] = Field(default_factory=dict,max_length=40)
    decoded: dict[str,str|int|float|None] = Field(default_factory=dict,max_length=40)
    field_sources: dict[str,str] = Field(default_factory=dict,max_length=40)
    source: str = Field(default='manual',max_length=100)
    observed_at: str = Field(default='',max_length=80)

    @model_validator(mode='after')
    def bounded(self):
        from app.services.vin_fields import PRIMARY_KEYS,EXTRA_KEYS
        allowed=PRIMARY_KEYS
        if not set(self.additional)<=EXTRA_KEYS or not set(self.decoded_additional)<=EXTRA_KEYS:raise ValueError('Неприпустимі додаткові VIN-дані')

        for values in (self.characteristics,self.decoded):
            if not set(values)<=allowed or any(len(str(v))>200 for v in values.values()):
                raise ValueError('Неприпустимі VIN-характеристики')
        if not set(self.consistency_issues)<=allowed:raise ValueError('Неприпустиме уточнення VIN')
        if not set(self.conflicts)<=allowed:raise ValueError('Неприпустимі конфлікти VIN')
        if not set(self.field_sources)<=allowed or any(len(v)>100 for v in self.field_sources.values()):raise ValueError('Неприпустиме джерело VIN')
        return self


class VinSourceIdentity(Input):
    """Oracle discovery is an identity only, not a validated parts graph."""
    kind: Literal["passenger","commercial"]
    manufacturer_id: int = Field(strict=True,gt=0)
    model_id: int = Field(strict=True,gt=0)
    source_modification_id: int = Field(strict=True,gt=0)
    confirmed: Literal[True]


class VinCatalogueSelection(Input):
    """Explicit choice from the authenticated, immutable Catalogue directory."""
    source_modification_id: int = Field(strict=True, gt=0)
    model_id: int = Field(strict=True, gt=0)
    manufacturer_id: int = Field(strict=True, gt=0)
    source_snapshot_sha: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmed: Literal[True]


class VinClarifications(Input):
    answers: dict[str, Annotated[str, Field(max_length=160)] | None] = Field(default_factory=dict, max_length=18)
    reviewed: bool = False
    model_correction: Annotated[str, Field(min_length=1, max_length=100)] | None = None


class VinResolutionInput(Input):
    accept_base_catalogue: bool = False
    context: Annotated[str, Field(min_length=1, max_length=12000)]
    clarifications: VinClarifications = Field(default_factory=VinClarifications)
    choice: Annotated[str, Field(min_length=1, max_length=1800)] | None = None
    graph_sha: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None


class CatalogueModelInput(Input):
    kind: Literal["passenger", "commercial"]
    manufacturer_id: int = Field(strict=True, gt=0)
    model_id: int = Field(strict=True, gt=0)


class ConstructionInput(Input):
    kind: Literal["passenger", "lcv", "heavy_truck"] | None = None
    body: Literal["sedan", "hatch", "suv", "coupe", "wagon", "van", "pickup", "tractor", "truck", "convertible"] | None = None
    side_doors: Literal[2, 4] | None = None
    axle_wheels_per_side: Annotated[
        list[Annotated[int, Field(strict=True, ge=1, le=2)] | None], Field(min_length=1, max_length=12)
    ] | None = None

    @model_validator(mode="after")
    def supported_topology(self):
        if self.body == "coupe" and self.side_doors == 4:
            raise ValueError("Купе має двоє бічних дверей")
        if self.axle_wheels_per_side is not None and self.kind != "heavy_truck":
            raise ValueError("Конфігурація коліс на осях потребує класу вантажного автомобіля")
        if self.kind == "heavy_truck" and self.body not in (None, "tractor", "truck"):
            raise ValueError("Оберіть кузов вантажного автомобіля")
        if self.kind == "passenger" and self.body in ("tractor", "truck"):
            raise ValueError("Оберіть клас вантажного автомобіля")
        return self


class VehicleInput(Input):
    construction: ConstructionInput | None = None
    catalogue_model: CatalogueModelInput | None = None
    vin_intake_mode: Literal["manual", "catalogue"] | None = None
    intake_request_key: Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")] | None = None
    accept_base_catalogue: bool = False
    catalogue_graph_sha: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    vin_resolution: VinResolutionInput | None = None
    source_identity: VinSourceIdentity | None = None
    catalogue_selection: VinCatalogueSelection | None = None
    vin_details: VinDetails | None = None
    ktype: Annotated[int, Field(gt=0, le=2147483647, strict=True)] | None = None
    manufacturer: Text100
    model: Text100
    generation: Annotated[str, Field(max_length=100)] = ""
    year: Annotated[int, Field(ge=1886, le=2100)] | None = None
    engine: Annotated[str, Field(max_length=100)] = ""
    fuel_type: Annotated[str, Field(max_length=50)] = ""
    transmission: Annotated[str, Field(max_length=50)] = ""
    engine_displacement_l: Annotated[Decimal, Field(gt=0, le=99.9, max_digits=4, decimal_places=1)] | None = None
    engine_variant: Annotated[str, Field(max_length=50)] | None = None
    engine_code: Annotated[str, Field(max_length=80)] | None = None
    drive_type: Literal["", "FWD", "RWD", "AWD", "4WD"] | None = None
    vin: Annotated[str, Field(pattern=r"^[A-HJ-NPR-Z0-9]{17}$")] | None = None
    donor_id: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    acquisition_cost: Money | None = None
    acquisition_date: date | None = None
    notes: Annotated[str, Field(max_length=10000)] = ""
    status: Literal["planned", "dismantling", "completed"] = "dismantling"

    @field_validator('drive_type',mode='before')
    @classmethod
    def normalized_drive(cls,value):
        if not value:return value
        from app.services.vin_normalize import drive_code
        return drive_code(value) or value

    @field_validator('vin',mode='before')
    @classmethod
    def normalized_vin(cls,value):
        return value.strip().upper() if isinstance(value,str) else value


class VehicleSpecificationsInput(Input):
    """Partial patch for verified or owner-reported donor facts; never infer fitment."""
    engine_displacement_l: Annotated[Decimal, Field(gt=0, le=99.9, max_digits=4, decimal_places=1)] | None = None
    engine_variant: Annotated[str, Field(max_length=50)] | None = None
    engine_code: Annotated[str, Field(max_length=80)] | None = None
    drive_type: Literal["", "FWD", "RWD", "AWD", "4WD"] | None = None
    fuel_type: Annotated[str, Field(max_length=50)] | None = None
    transmission: Annotated[str, Field(max_length=50)] | None = None
    engine: Annotated[str, Field(max_length=100)] | None = None

    @model_validator(mode="after")
    def has_changes(self):
        if not self.model_fields_set:
            raise ValueError("Укажіть характеристику для зміни")
        return self


class VehiclePowertrainInput(Input):
    fuel_type: Annotated[str, Field(max_length=50)] = ""
    engine: Annotated[str, Field(max_length=100)] = ""
    transmission: Annotated[str, Field(max_length=50)] = ""

    @model_validator(mode='after')
    def nonempty_patch(self):
        if not self.model_fields_set:
            raise ValueError('Вкажіть двигун або КПП')
        return self


class CategoryNode(Input):
    key: Annotated[str, Field(min_length=1, max_length=200)]
    parent_key: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    name: Annotated[str, Field(min_length=1, max_length=200)]
    kind: Literal["category", "subcategory", "part"]


class CategoryImport(Input):
    source: Text100
    nodes: Annotated[list[CategoryNode], Field(min_length=1, max_length=10000)]


class PartInput(Input):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    category_id: str | None = None
    subcategory_id: str | None = None
    vehicle_id: str | None = None
    color_name: Annotated[str, Field(max_length=80)] | None = None
    paint_code: Annotated[str, Field(max_length=40)] | None = None
    oem_number: Annotated[str, Field(max_length=150)] = ""
    article_number: Annotated[str, Field(max_length=150)] = ""
    condition: Literal["unknown", "used", "new", "damaged", "refurbished"] = "used"
    unit_cost: Money | None = None
    selling_price: Money | None = None
    currency: Literal["UAH", "USD"] = "UAH"
    location: Annotated[str, Field(max_length=120)] = ""
    compatibility_notes: Annotated[str, Field(max_length=10000)] = ""
    description: Annotated[str, Field(max_length=10000)] = ""
    internal_notes: Annotated[str, Field(max_length=10000)] = ""
    availability: Literal["unchecked", "present", "absent", "damaged"] = "unchecked"
    individually_tracked: bool = False
    serial_number: Annotated[str, Field(min_length=1, max_length=120)] | None = None

    @field_validator('color_name','paint_code')
    @classmethod
    def optional_color_text(cls,value):
        if value is not None and any(ord(c)<32 for c in value):
            raise ValueError('Керувальні символи у кольорі не дозволені')
        return value or None

    # Serial requirement is checked at the API boundary against existing physical identity.


class StockInput(Input):
    assembly_token: Annotated[str, Field(min_length=64,max_length=64)] | None = None
    assembly_description: Annotated[str, Field(max_length=200)] = ''
    assembly_remainder: bool = False
    type: Literal[
        "receipt", "write_off", "sale", "reserve", "release", "correction", "transfer"
    ]
    physical_location_kind: Literal["unknown","on_vehicle","on_shelf"] | None = None
    quantity: Annotated[int, Field(ge=0, le=1000000)] = 0
    location: Annotated[str, Field(max_length=120)] | None = None
    reason: Annotated[str, Field(max_length=2000)] = ""
    request_key: Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")] | None = None

    sale_price: Money | None = None
    sale_currency: Literal["UAH", "USD"] | None = None

    @model_validator(mode="after")
    def operation_valid(self):
        if self.physical_location_kind is not None and self.type!="transfer":raise ValueError("Physical location applies only to transfer")
        if (self.sale_price is None) != (self.sale_currency is None):
            raise ValueError("Вкажіть фактичну ціну та валюту разом")
        if self.sale_price is not None and self.type != "sale":
            raise ValueError("Ціна продажу дозволена лише для продажу")
        if self.type == "sale" and not self.reason:
            self.reason = "Продаж"
        if self.type != "sale" and len(self.reason) < 3:
            raise ValueError("Вкажіть причину операції (від 3 символів)")
        if (
            self.type in ("receipt", "write_off", "sale", "reserve", "release")
            and self.quantity == 0
        ):
            raise ValueError("Кількість має бути більшою за нуль")
        if self.type == "transfer" and not self.location:
            raise ValueError("Вкажіть нове місце зберігання")
        return self


class BulkInput(Input):
    ids: Annotated[list[str], Field(min_length=1, max_length=100)]
    action: Literal["archive", "restore", "transfer"]
    location: Annotated[str, Field(max_length=120)] | None = None
    reason: Annotated[str, Field(min_length=3, max_length=2000)]


class PriceInput(Input):
    expected_token: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    request_key: UUID | None = None
    selling_price: Money | None
    currency: Literal['UAH','USD']


class PartCharacteristicsInput(Input):
    # Exact expected values prevent overwriting another editor. Retrying a value
    # already present is a no-op; no duplicate audit or stock operation is created.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    values: dict[Literal['oem_number','color_name','paint_code'], str | None]
    expected: dict[Literal['oem_number','color_name','paint_code'], str | None]
    confirm_physical_oem: bool = False

    @model_validator(mode='after')
    def validate_fields(self):
        if not self.values or self.values.keys()!=self.expected.keys():
            raise ValueError('Передайте однакові непорожні поля values та expected')
        for group in (self.values,self.expected):
            for key,value in group.items():
                if value is not None and (len(value)>{'oem_number':150,'color_name':80,'paint_code':40}[key] or any(ord(c)<32 for c in value)):
                    raise ValueError('Некоректна довжина або керувальні символи у характеристиці')
        self.values={key:((value or '').strip() or ('' if key=='oem_number' else None)) for key,value in self.values.items()}
        if self.confirm_physical_oem and not self.values.get('oem_number'):
            raise ValueError('Підтвердьте непорожній фізичний OEM')
        return self
