"""Unit coverage for the derived Alembic-head helper used by the PostgreSQL
release gate.

These run without a PostgreSQL service (unlike `postgres_release_gate.py`),
so the head-derivation contract is verified on every default suite run. They
prove the gate now follows the repository's real migration head instead of a
manually maintained revision string, and that the previous Phase 2 constant
would now be rejected.
"""
from __future__ import annotations

import pytest

import app.database as database
from app.database import repository_alembic_head, repository_alembic_heads

# The revision the gate hardcoded before this change (Phase 2 runtime protocol).
STALE_PHASE2_HEAD = "74ac0c85427e"


def test_repository_head_is_the_single_derived_script_head():
    heads = repository_alembic_heads()
    assert len(heads) == 1, f"expected a single linear head, got {sorted(heads)}"
    # The gate's target is derived from the scripts, not a literal string.
    assert repository_alembic_head() == heads[0]


def test_repository_head_no_longer_equals_the_stale_phase2_constant():
    # With the real database at the current head, the old hardcoded constant
    # would have produced a mismatch: the gate would (correctly) have rejected
    # it. The derived head must therefore differ from that stale revision.
    assert repository_alembic_head() != STALE_PHASE2_HEAD


def test_single_head_guard_rejects_zero_heads(monkeypatch):
    monkeypatch.setattr(database, "repository_alembic_heads", lambda: [])
    with pytest.raises(AssertionError, match="no Alembic head"):
        database.repository_alembic_head()


def test_single_head_guard_rejects_multiple_heads(monkeypatch):
    monkeypatch.setattr(
        database, "repository_alembic_heads", lambda: ["aaaa", "bbbb"]
    )
    with pytest.raises(AssertionError, match="multiple Alembic head"):
        database.repository_alembic_head()


def test_single_head_guard_returns_the_only_head(monkeypatch):
    monkeypatch.setattr(database, "repository_alembic_heads", lambda: ["only"])
    assert database.repository_alembic_head() == "only"
