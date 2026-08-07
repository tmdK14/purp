"""Copy-allocation preferences + notification preferences (Plan 7, Phase 4).

Both are **configuration only** — non-executing. An :class:`AllocationPreference`
records how a user *would* allocate to a vault or agent (percentage + optional
caps + risk limits); it never moves funds or submits trades and is always
inactive (`active=False`) until a future approved execution phase. A
:class:`NotificationPreference` records per-category opt-in for the existing
notification backend. Money/percent fields are exact :class:`~decimal.Decimal`
and reject floats at the domain boundary. No secret material is stored.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.v1.models import decimal_field, utcnow

_ALLOC_DECIMAL_FIELDS: tuple[str, ...] = (
    "allocation_pct",
    "max_notional_usd",
    "max_leverage",
)


def _reject_floats(model_name: str, fields: tuple[str, ...], data: dict) -> None:
    for name in fields:
        if isinstance(data.get(name), float):
            raise TypeError(
                f"{model_name}.{name} must be a Decimal, not a float; "
                "financial values must never be floats"
            )


class AllocationPreference(SQLModel, table=True):
    """A user's non-executing allocation configuration for a vault or agent."""

    __tablename__ = "live_allocation_preferences"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "environment", "target_type", "target_id",
            name="uq_allocation_pref_target",
        ),
        Index("ix_allocation_pref_user", "user_id"),
        CheckConstraint(
            "environment IN ('testnet','mainnet')", name="ck_allocation_pref_environment"
        ),
        CheckConstraint(
            "target_type IN ('VAULT','AGENT')", name="ck_allocation_pref_target_type"
        ),
        # NOTE: the 0..100 range is enforced server-side in the API
        # (routes_account._parse_pct). A DB range CHECK on this NUMERIC column is
        # deliberately omitted: PreciseNumeric has TEXT affinity on SQLite, where
        # TEXT sorts above INTEGER, so a numeric range CHECK is not portable
        # across SQLite (dev/tests) and PostgreSQL.
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id")
    environment: str
    target_type: str  # VAULT | AGENT
    target_id: int
    allocation_pct: Decimal = decimal_field("0")
    max_notional_usd: Optional[Decimal] = decimal_field(nullable=True)
    max_leverage: Optional[Decimal] = decimal_field(nullable=True)
    # Always inactive in this phase — no execution prerequisites exist.
    active: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        _reject_floats("AllocationPreference", _ALLOC_DECIMAL_FIELDS, data)
        super().__init__(**data)


class NotificationPreference(SQLModel, table=True):
    """Per-category notification opt-in for the existing notification backend."""

    __tablename__ = "live_notification_preferences"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "environment", "category", name="uq_notification_pref"
        ),
        Index("ix_notification_pref_user", "user_id"),
        CheckConstraint(
            "environment IN ('testnet','mainnet')",
            name="ck_notification_pref_environment",
        ),
        CheckConstraint(
            "category IN ('SYSTEM','RISK','STRATEGY','RECONCILIATION','ACCOUNT_FUNDING')",
            name="ck_notification_pref_category",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id")
    environment: str
    category: str
    enabled: bool = True
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


__all__ = ["AllocationPreference", "NotificationPreference"]
