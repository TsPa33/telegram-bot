"""Account-scoped publications of immutable Data Engine contracts."""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import now, uid


class CatalogueContractSnapshot(Base):
    __tablename__ = "catalogue_contract_snapshots"
    __table_args__ = (
        UniqueConstraint("account_id", "scope", "content_sha", name="uq_contract_snapshot_content"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    scope: Mapped[str] = mapped_column(String(64))
    content_sha: Mapped[str] = mapped_column(String(64))
    source_sha: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CatalogueContractHead(Base):
    __tablename__ = "catalogue_contract_heads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["account_id", "scope", "content_sha"],
            ["catalogue_contract_snapshots.account_id", "catalogue_contract_snapshots.scope",
             "catalogue_contract_snapshots.content_sha"],
            name="fk_contract_head_snapshot",
        ),
    )

    account_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    scope: Mapped[str] = mapped_column(String(64), primary_key=True)
    content_sha: Mapped[str] = mapped_column(String(64))
