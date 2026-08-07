"""Tests for deterministic strategy-run identity (Plan 7, Phase 3B)."""
from __future__ import annotations

from datetime import datetime, timezone

from app.trading.strategy.run_identity import (
    compute_strategy_run_id,
    market_snapshot_id_for,
)

_TS = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)


def _rid(**over):
    base = dict(
        environment="mainnet",
        live_agent_id=1,
        strategy_version_id=2,
        spec_hash="abc123",
        bar_timestamp=_TS,
    )
    base.update(over)
    return compute_strategy_run_id(**base)


def test_same_inputs_same_run_id():
    assert _rid() == _rid()


def test_run_id_prefix_and_lowercase():
    rid = _rid()
    assert rid.startswith("run_")
    body = rid[len("run_"):]
    # base32 lowercased, no padding.
    assert body == body.lower()
    assert "=" not in body
    assert len(body) > 0


def test_different_bar_timestamp_changes_run_id():
    other = datetime(2026, 8, 1, 13, 0, tzinfo=timezone.utc)
    assert _rid() != _rid(bar_timestamp=other)


def test_different_spec_hash_changes_run_id():
    assert _rid() != _rid(spec_hash="different")


def test_different_agent_and_version_change_run_id():
    assert _rid() != _rid(live_agent_id=99)
    assert _rid() != _rid(strategy_version_id=99)
    assert _rid() != _rid(environment="testnet")


def test_no_bar_timestamp_is_stable_and_distinct():
    a = _rid(bar_timestamp=None)
    b = _rid(bar_timestamp=None)
    assert a == b
    assert a != _rid()  # a real slot differs from the "no-bar" slot


def test_market_snapshot_id_format():
    snap = market_snapshot_id_for(market_id=7, bar_timestamp=_TS)
    assert snap == f"7:{_TS.isoformat()}"
