"""Shared price references found on demand («Взнати ціни»).

One row per question, shared by every workspace: the question holds only the part facts that a market price depends on
(maker, model, year, OEM, part type, condition, place). There is no workspace, part id, VIN, stock or selling price
in it, so a second workspace asking the same question reuses the answer and never sees whose question it was.
"""
from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class SharedPriceReference(Base):
    __tablename__ = "shared_price_references"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))            # used | new
    fingerprint: Mapped[str] = mapped_column(String(64))     # of the question, not of a workspace
    state: Mapped[str] = mapped_column(String(20))           # searching | found | not_enough | unavailable
    question: Mapped[dict] = mapped_column(JSON)
    answer: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    error: Mapped[str] = mapped_column(String(60), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (UniqueConstraint("kind", "fingerprint", name="uq_shared_price_question"),
                      CheckConstraint("kind IN ('used','new')", name="ck_shared_price_kind"),
                      CheckConstraint("state IN ('searching','found','not_enough','unavailable')", name="ck_shared_price_state"),
                      Index("ix_shared_price_pending", "state", "asked_at"))


class PriceLookupSpend(Base):
    """Paid external requests per day and workspace: the budget is checked before a request, never after."""
    __tablename__ = "price_lookup_spend"
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    provider: Mapped[str] = mapped_column(String(20), primary_key=True)
    requester: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the workspace, or "*" for the total
    count: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (CheckConstraint("count >= 0", name="ck_price_lookup_spend_count"),)
