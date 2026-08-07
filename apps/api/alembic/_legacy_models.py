"""Migration-only, import-isolated table definitions for the frozen paper
investor estate.

The ``paper_balances`` and ``paper_balance_entries`` tables were part of the V1
paper-balance investor runtime, which has been removed from the running product
(routers unmounted, services deleted, schemas and ORM usage stripped). The
tables themselves are NOT dropped: they are retained, inert, for audit and
migration history.

To keep those tables out of the *active* application metadata while still
letting Alembic account for them (so ``alembic check`` sees no spurious DROP),
their definitions live here instead of in ``app.v1.models``. This module:

* is imported ONLY by ``alembic/env.py`` -- never by the running app, a route, a
  worker, a scheduler, a service registry, or a dependency provider;
* has NO ``app.*`` runtime imports, so importing it pulls in no application
  runtime; and
* registers the tables on the shared ``SQLModel.metadata`` exactly as the
  original definitions did, so the Alembic autogenerate/compare surface is
  byte-identical to before the relocation.

The column type (``PreciseNumeric``) and the ``utcnow`` default are copied here
verbatim from the original ``app.v1.models`` definitions so the generated DDL /
compared metadata are unchanged.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import CheckConstraint, Column, Index, Numeric, String
from sqlalchemy.types import TypeDecorator
from sqlmodel import Field, SQLModel

DECIMAL_PRECISION = 38
DECIMAL_SCALE = 18
_QUANTUM = Decimal(1).scaleb(-DECIMAL_SCALE)


class PreciseNumeric(TypeDecorator):
    """``Numeric(38, 18)`` that stays exact on SQLite.

    Copied verbatim from ``app.v1.models.PreciseNumeric`` so the frozen tables'
    column type -- and therefore Alembic's type comparison -- is identical to
    the original definition. These tables are never written by the app, so the
    bind path never runs; it is kept faithful only so metadata comparison holds.
    """

    impl = Numeric(DECIMAL_PRECISION, DECIMAL_SCALE)
    cache_ok = True

    def load_dialect_impl(self, dialect):  # noqa: ANN001
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String())
        return dialect.type_descriptor(Numeric(DECIMAL_PRECISION, DECIMAL_SCALE))

    def process_bind_param(self, value, dialect):  # noqa: ANN001
        if value is None:
            return None
        if isinstance(value, float):
            raise ValueError("financial values must never be floats")
        if dialect.name == "sqlite":
            return format(Decimal(value).quantize(_QUANTUM), "f")
        return value

    def process_result_value(self, value, dialect):  # noqa: ANN001
        if value is None:
            return None
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value))

    def compare_against_backend(self, dialect, conn_type):  # noqa: ANN001
        from sqlalchemy import String as _String, Text as _Text

        if dialect.name == "sqlite":
            return isinstance(conn_type, (_String, _Text))
        return (
            isinstance(conn_type, Numeric)
            and conn_type.precision == DECIMAL_PRECISION
            and conn_type.scale == DECIMAL_SCALE
        )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _decimal_field(default: str = "0", *, nullable: bool = False):
    return Field(
        default=None if nullable else Decimal(default),
        sa_column=Column(PreciseNumeric(), nullable=nullable),
    )


class PaperBalance(SQLModel, table=True):
    """FROZEN: cached materialization of one user's paper USDC ledger.

    Retained for audit only; the paper-balance investor runtime has been
    removed and no application code reads or writes this table.
    """

    __tablename__ = "paper_balances"
    __table_args__ = (
        Index("uq_paper_balance_user", "user_id", unique=True),
        CheckConstraint("balance >= 0", name="ck_paper_balance_nonnegative"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id")
    balance: Decimal = _decimal_field("0")
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class PaperBalanceEntry(SQLModel, table=True):
    """FROZEN: append-only paper USDC ledger entry. Retained for audit only."""

    __tablename__ = "paper_balance_entries"
    __table_args__ = (
        Index("ix_paper_balance_entry_user_created", "user_id", "created_at"),
        Index(
            "uq_paper_balance_entry_idempotency",
            "user_id",
            "entry_type",
            "idempotency_key",
            unique=True,
        ),
        CheckConstraint(
            "entry_type IN ('initial_grant','admin_grant','deposit_debit',"
            "'withdrawal_credit','adjustment')",
            name="ck_paper_balance_entry_type",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    entry_type: str
    amount: Decimal = _decimal_field("0")  # signed
    balance_after: Decimal = _decimal_field("0")
    reference_type: str = ""
    reference_id: Optional[int] = None
    idempotency_key: str
    note: str = ""
    created_at: datetime = Field(default_factory=_utcnow)
