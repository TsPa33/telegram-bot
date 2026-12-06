"""Shared market evidence (carpot.market-evidence.v1): public offers of source catalogues, one copy for every workspace.

The Debian agent normalises the parser results per source catalogue (an Aleto model/generation page) and sends them
through the Data Studio hub; the Warehouse reads them after its cursor. There is no workspace, VIN, customer, stock
or own price here. The offers are evidence only: the Data Engine decides types, places and OEM status per vehicle,
and an OEM seen here is never confirmed for a modification by its presence alone.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, DateTime, Index, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MarketEvidenceBatch(Base):
    __tablename__ = "market_evidence_batches"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)          # sha256 of the batch content
    catalogue: Mapped[str] = mapped_column(String(120))
    source: Mapped[str] = mapped_column(String(40))
    manufacturer: Mapped[str] = mapped_column(String(60))
    model: Mapped[str] = mapped_column(String(80))
    model_key: Mapped[str] = mapped_column(String(80))
    generation: Mapped[str] = mapped_column(String(40), default="")
    year_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    year_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    collection: Mapped[str] = mapped_column(String(20), default="")       # completed | partial | ... as the parser reported
    parts: Mapped[int] = mapped_column(Integer)
    received: Mapped[list] = mapped_column(JSON, default=list)
    offers: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[str] = mapped_column(String(20), default="receiving")    # receiving | applied | replaced
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (Index("ix_market_evidence_batches_catalogue", "catalogue", "received_at"),)


class MarketEvidenceOffer(Base):
    __tablename__ = "market_evidence_offers"
    source: Mapped[str] = mapped_column(String(40), primary_key=True)
    catalogue: Mapped[str] = mapped_column(String(120), primary_key=True)
    article: Mapped[str] = mapped_column(String(40), primary_key=True)
    manufacturer: Mapped[str] = mapped_column(String(60))
    model_key: Mapped[str] = mapped_column(String(80))
    year_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    year_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(Text)
    oem: Mapped[str] = mapped_column(String(80), default="")              # as the offer writes it
    condition: Mapped[str] = mapped_column(String(60), default="")
    price_uah: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    observed_at: Mapped[str] = mapped_column(String(40), default="")
    paths: Mapped[list] = mapped_column(JSON, default=list)
    batch: Mapped[str] = mapped_column(String(64))
    __table_args__ = (Index("ix_market_evidence_offers_model", "manufacturer", "model_key"),)


class MarketEvidenceCursor(Base):
    """One row: the last hub part read, and the report of the last synchronisation."""
    __tablename__ = "market_evidence_cursor"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    report: Mapped[dict] = mapped_column(JSON, default=dict)
