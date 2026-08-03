"""Tests for apps/api/alembic/migration_support.py (frozen, migration-safe helpers).

Proves the frozen state-name constants match the exact historical values the
live01/live02 CHECK constraints originally enumerated, and that the migration-safe
``PreciseNumeric`` preserves precision/scale + dialect behavior. Light deps
(sqlalchemy + pytest); no application package required.
"""
from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path

import pytest

_SUPPORT = Path(__file__).resolve().parents[2] / "apps" / "api" / "alembic" / "migration_support.py"
_spec = importlib.util.spec_from_file_location("migration_support", _SUPPORT)
ms = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
sys.modules[_spec.name] = ms
_spec.loader.exec_module(ms)  # type: ignore[union-attr]

# Historical values captured from Plan 6A efee776 app.trading.domain.states.
_EXPECTED_AGENT = (
    "DRAFT", "BACKTEST_READY", "PROVISIONING", "TESTNET_READY", "MAINNET_READY",
    "ACTIVE", "PAUSING", "EMERGENCY_EXIT", "EMERGENCY_EXIT_INCOMPLETE", "HALTED",
    "RECOVERING", "REVOKED", "ARCHIVED", "ERROR",
)
_EXPECTED_ORDER = (
    "INTENT_CREATED", "POLICY_APPROVED", "SIGNED", "SUBMITTED", "ACKNOWLEDGED",
    "PARTIALLY_FILLED", "FILLED", "CANCEL_REQUESTED", "CANCELLED", "REJECTED",
    "EXPIRED", "UNKNOWN",
)


def test_agent_state_names_match_historical():
    assert ms.AGENT_STATE_NAMES == _EXPECTED_AGENT


def test_order_state_names_match_historical():
    assert ms.ORDER_STATE_NAMES == _EXPECTED_ORDER


def test_state_names_sql_matches_original_join_format():
    assert ms.state_names_sql(("A", "B")) == "'A', 'B'"
    # exact fragment the original migration emitted:
    assert ms.state_names_sql(ms.AGENT_STATE_NAMES).startswith("'DRAFT', 'BACKTEST_READY'")


def test_precise_numeric_precision_scale():
    assert ms.DECIMAL_PRECISION == 38 and ms.DECIMAL_SCALE == 18
    assert ms.PreciseNumeric.impl.precision == 38 and ms.PreciseNumeric.impl.scale == 18
    assert ms.PreciseNumeric.cache_ok is True


class _FakeDialect:
    def __init__(self, name):
        self.name = name

    def type_descriptor(self, t):
        return t


def test_precise_numeric_sqlite_uses_string_affinity():
    from sqlalchemy import Numeric, String
    t = ms.PreciseNumeric()
    assert isinstance(t.load_dialect_impl(_FakeDialect("sqlite")), String)
    assert isinstance(t.load_dialect_impl(_FakeDialect("postgresql")), Numeric)


def test_precise_numeric_rejects_floats():
    with pytest.raises(ValueError):
        ms.PreciseNumeric().process_bind_param(1.5, _FakeDialect("postgresql"))


def test_precise_numeric_sqlite_quantizes_to_scale():
    out = ms.PreciseNumeric().process_bind_param(Decimal("1.5"), _FakeDialect("sqlite"))
    assert out == "1.500000000000000000"  # scale 18


def test_precise_numeric_result_is_decimal():
    assert ms.PreciseNumeric().process_result_value("2.25", _FakeDialect("sqlite")) == Decimal("2.25")
    assert ms.PreciseNumeric().process_result_value(None, _FakeDialect("postgresql")) is None


def test_precise_numeric_compare_against_backend():
    from sqlalchemy import Numeric, String
    t = ms.PreciseNumeric()
    assert t.compare_against_backend(_FakeDialect("sqlite"), String()) is True
    assert t.compare_against_backend(_FakeDialect("postgresql"), Numeric(38, 18)) is True
    assert t.compare_against_backend(_FakeDialect("postgresql"), Numeric(10, 2)) is False
