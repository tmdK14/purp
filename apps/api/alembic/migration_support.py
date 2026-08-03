"""Frozen, migration-safe helpers for Alembic revisions.

Historical migrations must remain executable at any future point, so they must
NOT import mutable application code (runtime enums, ORM models, settings,
network clients). This module provides the small set of values/types those
migrations need, **frozen at their historical point in time**:

* ``AGENT_STATE_NAMES`` / ``ORDER_STATE_NAMES`` — the exact state names that the
  ``live01``/``live02`` CHECK constraints originally enumerated from
  ``app.trading.domain.states`` (captured from Plan 6A ``efee776``). They are
  literals here so a later enum change can never silently rewrite a historical
  CHECK constraint.
* ``PreciseNumeric`` — a migration-local copy of the ``Numeric(38, 18)`` /
  SQLite-TEXT type used by ``live04``/``live05`` column definitions, with no
  dependency on ``app.v1.models`` or ``app.v1.money``.

Only ``alembic``, ``sqlalchemy`` and the standard library may be imported here.
The import-isolation test (``app/tests/test_migration_import_isolation.py``)
permits migrations to import this module and nothing else under ``app``/runtime.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import Numeric, String
from sqlalchemy.types import TypeDecorator

DECIMAL_PRECISION = 38
DECIMAL_SCALE = 18

# Frozen historical state-machine names (Plan 6A efee776). Order preserved to
# match the original ``", ".join(state.name for state in <Enum>)`` output.
AGENT_STATE_NAMES: tuple[str, ...] = (
    "DRAFT", "BACKTEST_READY", "PROVISIONING", "TESTNET_READY", "MAINNET_READY",
    "ACTIVE", "PAUSING", "EMERGENCY_EXIT", "EMERGENCY_EXIT_INCOMPLETE", "HALTED",
    "RECOVERING", "REVOKED", "ARCHIVED", "ERROR",
)
ORDER_STATE_NAMES: tuple[str, ...] = (
    "INTENT_CREATED", "POLICY_APPROVED", "SIGNED", "SUBMITTED", "ACKNOWLEDGED",
    "PARTIALLY_FILLED", "FILLED", "CANCEL_REQUESTED", "CANCELLED", "REJECTED",
    "EXPIRED", "UNKNOWN",
)


def state_names_sql(names: tuple[str, ...]) -> str:
    """Render a tuple of state names as the ``'A','B',...`` fragment used inside a
    ``state IN (...)`` CHECK constraint (matches the original migration output)."""
    return ", ".join(f"'{n}'" for n in names)


_QUANTUM = Decimal(1).scaleb(-DECIMAL_SCALE)  # 1e-18


class PreciseNumeric(TypeDecorator):
    """``Numeric(38, 18)`` that stays exact on SQLite (TEXT affinity), migration-safe.

    A frozen copy of the application ``PreciseNumeric`` type with no application
    imports. PostgreSQL keeps the native ``NUMERIC(38, 18)`` column; SQLite
    stores canonical decimal strings. Financial values must never be floats.
    """

    impl = Numeric(DECIMAL_PRECISION, DECIMAL_SCALE)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String())
        return dialect.type_descriptor(Numeric(DECIMAL_PRECISION, DECIMAL_SCALE))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, float):
            raise ValueError("financial values must never be floats")
        if dialect.name == "sqlite":
            return format(Decimal(value).quantize(_QUANTUM), "f")
        return value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value))

    def compare_against_backend(self, dialect, conn_type):
        from sqlalchemy import String as _String, Text as _Text

        if dialect.name == "sqlite":
            return isinstance(conn_type, (_String, _Text))
        return (
            isinstance(conn_type, Numeric)
            and conn_type.precision == DECIMAL_PRECISION
            and conn_type.scale == DECIMAL_SCALE
        )
