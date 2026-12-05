from sqlalchemy import Column, DateTime, ForeignKey, Index, JSON, String, Table, Text
from app.db import Base
from app.models import now

nonce = Table(
    "control_request_nonces", Base.metadata,
    Column("id", String(36), primary_key=True),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Index("ix_control_nonces_expiry", "expires_at"),
)

receipt = Table(
    "control_operation_receipts", Base.metadata,
    Column("workspace_id", String(36), ForeignKey("accounts.id"), primary_key=True),
    Column("request_id", String(36), primary_key=True),
    Column("actor_id", String(36), nullable=False),
    Column("action", String(40), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("reason", Text, nullable=True),
    Column("response", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), default=now, nullable=False),
    Index("ix_control_receipt_history", "workspace_id", "created_at"),
)

test_workspace = Table(
    "control_test_workspaces", Base.metadata,
    Column("workspace_id", String(36), ForeignKey("accounts.id"), primary_key=True),
    Column("confirmed_by", String(120), nullable=False),
    Column("confirmed_at", DateTime(timezone=True), default=now, nullable=False),
)

test_vehicle = Table(
    "control_test_vehicles", Base.metadata,
    Column("workspace_id", String(36), ForeignKey("accounts.id"), primary_key=True),
    Column("vehicle_id", String(36), primary_key=True),
    Column("confirmed_at", DateTime(timezone=True), default=now, nullable=False),
)
