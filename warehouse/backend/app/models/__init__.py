from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4
from sqlalchemy import (
    true,
    Index,
    text,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    or_,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.db import Base


class PartNumber(String):
    """An OEM or article number. It is stored exactly as entered; a text search also finds it in any other spelling:
    ``1K0407151BC`` finds ``1K0 407 151 BC``. Queries without a digit stay plain text searches."""

    class comparator_factory(String.Comparator):
        def ilike(self, other, escape=None):
            found = super().ilike(other, escape=escape)
            code = "".join(char for char in other.casefold() if char.isalnum()) if isinstance(other, str) else ""
            if len(code) < 4 or not any(char.isdigit() for char in code):
                return found
            return or_(found, func.warehouse_search_code(self.expr).contains(code, autoescape=True))


def uid():
    return str(uuid4())


def now():
    return datetime.now(timezone.utc)


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(Text)
    registration_referral_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    registration_referral_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    workspace_account_id: Mapped[str | None] = mapped_column(ForeignKey('accounts.id'), nullable=True, index=True)
    role: Mapped[str] = mapped_column(String(20), default='DIRECTOR', server_default='DIRECTOR')
    permissions: Mapped[list] = mapped_column(JSON, default=list, server_default='[]')
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, server_default='false')
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (CheckConstraint("(role='DIRECTOR' AND workspace_account_id IS NULL) OR (role IN ('ADMIN','MANAGER') AND workspace_account_id IS NOT NULL AND workspace_account_id<>id)", name='ck_account_workspace_role'),)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Session(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    csrf_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Owned:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Vehicle(Owned, Base):
    vin_details: Mapped[dict | None] = mapped_column(JSON,nullable=True)
    dismantling_v3: Mapped[dict] = mapped_column(JSON,default=dict,server_default="{}")
    __tablename__ = "vehicles"
    __table_args__ = (
        UniqueConstraint("account_id", "donor_id"),
        UniqueConstraint("account_id", "number", name="uq_vehicle_account_number"),
        CheckConstraint("number > 0", name="ck_vehicle_number_positive"),
        UniqueConstraint("id", "account_id", name="uq_vehicles_id_account"),
        CheckConstraint("year BETWEEN 1886 AND 2100"),
        CheckConstraint("acquisition_cost IS NULL OR acquisition_cost >= 0"),
        CheckConstraint("ktype IS NULL OR ktype > 0", name="ck_vehicle_ktype_positive"),
    )
    manufacturer: Mapped[str] = mapped_column(String(100))
    ktype: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checklist_ktype: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checklist_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    model: Mapped[str] = mapped_column(String(100))
    generation: Mapped[str] = mapped_column(String(100), default="")
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    engine: Mapped[str] = mapped_column(String(100), default="")
    fuel_type: Mapped[str] = mapped_column(String(50), default="")
    transmission: Mapped[str] = mapped_column(String(50), default="")
    engine_displacement_l: Mapped[Decimal | None] = mapped_column(Numeric(4, 1), nullable=True)
    engine_variant: Mapped[str | None] = mapped_column(String(50), nullable=True)
    engine_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    drive_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    vin: Mapped[str | None] = mapped_column(String(17), nullable=True)
    donor_id: Mapped[str] = mapped_column(String(80))
    number: Mapped[int] = mapped_column(Integer)
    acquisition_cost: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 2), nullable=True
    )
    acquisition_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(30), default="dismantling")


class Category(Owned, Base):
    __tablename__ = "categories"
    __table_args__ = (
        UniqueConstraint("account_id", "source", "external_key"),
        CheckConstraint("kind IN ('category','subcategory','part')"),
    )
    name: Mapped[str] = mapped_column(String(200))
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("categories.id"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(100))
    external_key: Mapped[str] = mapped_column(String(200))


class VehicleChecklistItem(Base):
    """Potential type for one donor, never an inventory/quantity record."""
    __tablename__ = "vehicle_checklist_items"
    __table_args__ = (
        ForeignKeyConstraint(["vehicle_id", "account_id"], ["vehicles.id", "vehicles.account_id"], name="fk_checklist_vehicle_account"),
        UniqueConstraint("vehicle_id", "source", "ktype", "pt_id", name="uq_checklist_vehicle_type"),
        CheckConstraint("ktype > 0 AND pt_id > 0 AND article_count >= 0", name="ck_checklist_provider_values"),
        CheckConstraint("status IN ('unchecked','present','absent','damaged')", name="ck_checklist_status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    vehicle_id: Mapped[str] = mapped_column(String(36), index=True)
    source: Mapped[str] = mapped_column(String(100), default="plan.parts")
    ktype: Mapped[int] = mapped_column(Integer)
    pt_id: Mapped[int] = mapped_column(Integer)
    name_en: Mapped[str] = mapped_column(String(200))
    name_uk: Mapped[str] = mapped_column(String(200), default="")
    article_count: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="unchecked")
    notes: Mapped[str] = mapped_column(Text, default="")
    last_synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Part(Owned, Base):
    catalogue_origin: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    assortment_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    inventory_origin: Mapped[str] = mapped_column(String(20), default='legacy', server_default='legacy')
    quantity_basis: Mapped[str] = mapped_column(String(20), default='legacy', server_default='legacy')
    physical_location_kind: Mapped[str] = mapped_column(String(20), default='unknown', server_default='unknown')
    canonical_placement_id: Mapped[str | None] = mapped_column(ForeignKey('canonical_placements.id'), nullable=True)
    activation_operation_id: Mapped[str | None] = mapped_column(ForeignKey('operations.id', use_alter=True, name='fk_part_activation_operation'), nullable=True, unique=True)

    __tablename__ = "parts"
    __table_args__ = (
        UniqueConstraint("id", "account_id", name="uq_part_id_account"),
        UniqueConstraint("vehicle_id", "checklist_category_id"),
        UniqueConstraint("account_id", "serial_number"),
        CheckConstraint(
            "quantity >= 0 AND reserved_quantity >= 0 AND reserved_quantity <= quantity"
        ),
        CheckConstraint("NOT individually_tracked OR quantity <= 1"),
        CheckConstraint("selling_price IS NULL OR selling_price >= 0"),
        CheckConstraint("currency IN ('UAH','USD')", name="ck_part_currency"),
        CheckConstraint("unit_cost IS NULL OR unit_cost >= 0"),
        CheckConstraint("availability IN ('unchecked','present','absent','damaged')"),
        CheckConstraint("condition IN ('unknown','used','new','damaged','refurbished')", name='ck_part_condition'),
        CheckConstraint("inventory_origin IN ('legacy','manual','virtual_donor')", name='ck_part_origin'),
        CheckConstraint("quantity_basis IN ('legacy','assumed','verified')", name='ck_part_basis'),
        CheckConstraint("physical_location_kind IN ('unknown','on_vehicle','on_shelf')", name='ck_part_location_kind'),
        Index('uq_part_canonical_donor','account_id','vehicle_id','canonical_placement_id',unique=True,postgresql_where=text('canonical_placement_id IS NOT NULL')),
    )
    name: Mapped[str] = mapped_column(String(200))
    category_id: Mapped[str | None] = mapped_column(
        ForeignKey("categories.id"), nullable=True, index=True
    )
    subcategory_id: Mapped[str | None] = mapped_column(
        ForeignKey("categories.id"), nullable=True
    )
    vehicle_id: Mapped[str | None] = mapped_column(
        ForeignKey("vehicles.id"), nullable=True, index=True
    )
    checklist_category_id: Mapped[str | None] = mapped_column(
        ForeignKey("categories.id"), nullable=True
    )
    color_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    paint_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    oem_number: Mapped[str] = mapped_column(PartNumber(150), default="")
    article_number: Mapped[str] = mapped_column(PartNumber(150), default="")
    article_brand: Mapped[str] = mapped_column(String(200), default="", server_default="")
    article_provenance: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    oem_provenance: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    condition: Mapped[str] = mapped_column(String(30), default="used")
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    reserved_quantity: Mapped[int] = mapped_column(Integer, default=0)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    selling_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default="UAH", server_default="UAH")
    location: Mapped[str] = mapped_column(String(120), default="")
    compatibility_notes: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    internal_notes: Mapped[str] = mapped_column(Text, default="")
    availability: Mapped[str] = mapped_column(String(30), default="unchecked")
    individually_tracked: Mapped[bool] = mapped_column(Boolean, default=False)
    serial_number: Mapped[str | None] = mapped_column(String(120), nullable=True)

    @property
    def available_quantity(self):
        return self.quantity - self.reserved_quantity


class Operation(Base):
    __tablename__ = "operations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    part_id: Mapped[str | None] = mapped_column(
        ForeignKey("parts.id"), nullable=True, index=True
    )
    vehicle_id: Mapped[str | None] = mapped_column(
        ForeignKey("vehicles.id"), nullable=True
    )
    entity_id: Mapped[str] = mapped_column(String(36))
    entity_type: Mapped[str] = mapped_column(String(30))
    type: Mapped[str] = mapped_column(String(50), index=True)
    reason: Mapped[str] = mapped_column(Text)
    before: Mapped[dict] = mapped_column(JSON)
    after: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now, index=True
    )


class Photo(Base):
    __tablename__ = "photos"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    part_id: Mapped[str] = mapped_column(ForeignKey("parts.id"), index=True)
    filename: Mapped[str] = mapped_column(String(80))
    media_type: Mapped[str] = mapped_column(String(30))



class VehiclePhoto(Base):
    """Workspace-scoped reference to one persisted donor photo."""
    __tablename__ = "vehicle_photos"
    __table_args__ = (
        ForeignKeyConstraint(
            ["vehicle_id", "account_id"], ["vehicles.id", "vehicles.account_id"],
            name="fk_vehicle_photo_owner"
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    vehicle_id: Mapped[str] = mapped_column(String(36), index=True)
    filename: Mapped[str] = mapped_column(String(80))
    media_type: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class DismantlingItem(Base):
    assembly_completeness: Mapped[str | None] = mapped_column(String(20),nullable=True)
    assembly_consumed_operation_id: Mapped[str | None] = mapped_column(ForeignKey('operations.id'),nullable=True)
    plan_v3: Mapped[dict] = mapped_column(JSON,default=dict,server_default="{}")
    """Local workflow state; actual stock is exclusively Part + Operation."""
    __tablename__ = "dismantling_items"
    __table_args__ = (
        UniqueConstraint('id','account_id','vehicle_id',name='uq_dismantling_assembly_scope'),
        CheckConstraint("assembly_completeness IS NULL OR assembly_completeness IN ('unchecked','complete','incomplete')",name='ck_assembly_completeness'),
        Index('uq_dismantling_v3_placement','vehicle_id',text("(plan_v3 ->> 'placement_id')"),unique=True,postgresql_where=text("(plan_v3 ->> 'placement_id') IS NOT NULL")),
        ForeignKeyConstraint(["vehicle_id", "account_id"], ["vehicles.id", "vehicles.account_id"], name="fk_dismantling_vehicle_account"),
        UniqueConstraint("vehicle_id", "source", "catalog_key", name="uq_dismantling_catalog_key"),
        UniqueConstraint("part_id", name="uq_dismantling_part"),
        CheckConstraint("status IN ('unchecked','dismantled','absent','damaged')", name="ck_dismantling_status"),
        CheckConstraint("quantity > 0 AND quantity <= 1000000", name="ck_dismantling_quantity"),
        CheckConstraint("condition IS NULL OR condition IN ('used','new','damaged','refurbished')", name="ck_dismantling_condition"),
        CheckConstraint("received_at IS NULL OR part_id IS NOT NULL", name="ck_dismantling_receipt_link"),
        ForeignKeyConstraint(['part_id','account_id'], ['parts.id','parts.account_id'], name='fk_dismantling_part_account'),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    vehicle_id: Mapped[str] = mapped_column(String(36), index=True)
    source: Mapped[str] = mapped_column(String(100))
    included: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    catalog_key: Mapped[str] = mapped_column(String(100))
    category_key: Mapped[str] = mapped_column(String(100))
    category_name: Mapped[str] = mapped_column(String(100))
    subcategory_key: Mapped[str] = mapped_column(String(100))
    subcategory_name: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200))
    position: Mapped[str] = mapped_column(String(100), default="")
    status: Mapped[str] = mapped_column(String(20), default="unchecked")
    quantity: Mapped[int | None] = mapped_column(Integer().evaluates_none(), default=1, nullable=True)
    condition: Mapped[str | None] = mapped_column(String(30), nullable=True)
    part_id: Mapped[str | None] = mapped_column(ForeignKey("parts.id"), nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class DismantlingCatalogSource(Base):
    __tablename__ = 'dismantling_catalog_sources'
    __table_args__ = (UniqueConstraint('account_id', 'source', name='uq_dcatalog_source'),
                     UniqueConstraint('id', 'account_id', name='uq_dcatalog_source_account'))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey('accounts.id'), index=True)
    source: Mapped[str] = mapped_column(String(100))
    provenance: Mapped[str] = mapped_column(Text)
    license_reference: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class DismantlingCatalogType(Base):
    __tablename__ = 'dismantling_catalog_types'
    __table_args__ = (
        ForeignKeyConstraint(['source_id','account_id'], ['dismantling_catalog_sources.id','dismantling_catalog_sources.account_id'], name='fk_dcatalog_source_account'),
        UniqueConstraint('source_id','catalog_key',name='uq_dcatalog_type_key'),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey('accounts.id'), index=True)
    source_id: Mapped[str] = mapped_column(String(36), index=True)
    catalog_key: Mapped[str] = mapped_column(String(100))
    category_key: Mapped[str] = mapped_column(String(100))
    category_name: Mapped[str] = mapped_column(String(100))
    subcategory_key: Mapped[str] = mapped_column(String(100))
    subcategory_name: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200))
    position: Mapped[str] = mapped_column(String(100), default='')
    # NULL preserves legacy account-wide imports; an explicit nonempty list is model-scoped.
    applicability: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)


class StockRequest(Base):
    """Replay protection only; Operation remains the single inventory ledger."""
    __tablename__ = 'stock_requests'
    __table_args__ = (UniqueConstraint('account_id','request_key',name='uq_stock_request_account_key'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey('accounts.id'), index=True)
    part_id: Mapped[str] = mapped_column(ForeignKey('parts.id'))
    actor_id: Mapped[str] = mapped_column(ForeignKey('accounts.id'))
    request_key: Mapped[str] = mapped_column(String(36))
    fingerprint: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(JSON)


from app.models.orders import Buyer, Order, OrderLine, OrderReservation, OrderEvent, OrderRequest  # noqa: E402,F401

# Expression indexes match the Smart Search migration, so Alembic check remains
# useful rather than hiding application-owned indexes from schema comparison.
from sqlalchemy import Index, func, literal_column, text  # noqa: E402
Index('ix_parts_smart_fts',func.to_tsvector(literal_column("'simple'::regconfig"),func.warehouse_search_text(Part.name)),postgresql_using='gin',postgresql_where=text('NOT archived'),_table=Part.__table__)
Index('ix_parts_smart_trgm',func.warehouse_search_text(Part.name).label('smart_name'),postgresql_using='gin',postgresql_ops={'smart_name':'gin_trgm_ops'},postgresql_where=text('NOT archived'))
Index('ix_parts_smart_oem_number',Part.account_id,func.warehouse_search_code(Part.oem_number),postgresql_where=text("NOT archived AND oem_number <> ''"))
Index('ix_parts_smart_article_number',Part.account_id,func.warehouse_search_code(Part.article_number),postgresql_where=text("NOT archived AND article_number <> ''"))
Index('ix_vehicle_smart_model',func.to_tsvector(literal_column("'simple'::regconfig"),func.warehouse_search_text(Vehicle.model)),postgresql_using='gin',_table=Vehicle.__table__)
Index('ix_vehicle_smart_brand',Vehicle.account_id,func.warehouse_search_text(Vehicle.manufacturer))


class TeamEvent(Base):
    __tablename__ = 'team_events'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    workspace_account_id: Mapped[str] = mapped_column(ForeignKey('accounts.id'), index=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey('accounts.id'))
    target_id: Mapped[str] = mapped_column(ForeignKey('accounts.id'))
    type: Mapped[str] = mapped_column(String(40))
    data: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

from app.models.aleto import AletoModel, AletoOffer, AletoPrice, AletoApplication, AletoTaxonomy  # noqa: E402,F401
from app.models.catalogue import CatalogueEntity, CatalogueAlias, CatalogueSource, CatalogueOffer, CataloguePrice, CatalogueApplication, CataloguePath, CatalogueState, CatalogueJob  # noqa: E402,F401
from app.models.canonical import CanonicalType,CanonicalPlacement,CanonicalVariant,CanonicalAlias,CanonicalFitment,CanonicalRun,CanonicalState,CanonicalMapping  # noqa: E402,F401
from app.models.vehicle_configuration import VehicleConfiguration  # noqa: E402,F401

from app.models.dismantling_request import DismantlingRequest  # noqa: E402,F401
from app.models.pricing import PriceDecision  # noqa: E402,F401

# Exact opaque OEM lookup preserves punctuation/suffixes; no fuzzy code matching.
from sqlalchemy import literal_column
Index('ix_catalogue_price_oem',func.upper(func.regexp_replace(func.normalize(CatalogueOffer.properties.op('->>')('oem'),literal_column('NFKC')),r'\s+','','g')),_table=CatalogueOffer.__table__)
Index('ix_aleto_price_oem',AletoOffer.account_id,func.upper(func.regexp_replace(func.normalize(AletoOffer.oem,literal_column('NFKC')),r'\s+','','g')))

from app.models.import_runner import ImportJob,ImportJobEvent,ImportJobArtifact  # noqa: E402,F401

from app.models.vehicle_directory import VehicleDirectoryVariant, VehicleDirectoryImport  # noqa: E402,F401

from app.models.plan_parts_receipt import PlanPartsArticleReceipt  # noqa: E402,F401

from app.models.plan_parts_response import PlanPartsResponse  # noqa: E402,F401
from app.models.dismantling_ui import DismantlingAnnotation,PartNameTranslation  # noqa: E402,F401
from app.models.source_type_mapping import SourceTypeMapping  # noqa: E402,F401
from app.models.billing import WorkspaceSubscription,BillingPayment,DismantlingCredit,DismantlingUsage,BillingEvent  # noqa: E402,F401

from app.models.assemblies import AssemblyMembership, AssemblyTemplate  # noqa: E402,F401

from app.models.entitlements import EntitlementWorkspace, EntitlementReceipt, DonorProvenance, EntitlementReturn

from app.models.vin_evidence import VinEvidenceSnapshot  # noqa: E402,F401

from app.models.catalogue_contract import CatalogueContractHead, CatalogueContractSnapshot  # noqa: E402,F401
from app.models import control_operations  # noqa: E402,F401
from app.models.price_lookup import SharedPriceReference, PriceLookupSpend  # noqa: E402,F401
from app.models.market_evidence import MarketEvidenceBatch, MarketEvidenceCursor, MarketEvidenceOffer  # noqa: E402,F401
from app.models.recognition import RecognitionJob, RecognitionResult, RecognitionAuditEvent  # noqa: E402,F401
