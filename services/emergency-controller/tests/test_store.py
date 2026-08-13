"""Durable incident store tests (Plan 3). Offline; SQLite via SQLAlchemy.

Exercises round-trip, upsert, append-only audit, cross-process durability (a new
store over the same file DB reads the committed state back), and sanitized
fail-closed behaviour (a broken engine raises ControllerPortUnavailable with no
DSN/credential in the message).
"""
from __future__ import annotations

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.ports import ControllerPortUnavailable, ExitAttempt, ExitState
from app.store import (
    SqlIncidentStore,
    create_engine_from_dsn,
    ensure_schema,
)

AGENT = "agent-1"


def _store(dsn: str) -> SqlIncidentStore:
    engine = create_engine_from_dsn(dsn)
    ensure_schema(engine)
    return SqlIncidentStore(engine=engine)


def test_load_returns_none_for_unknown_agent():
    store = _store("sqlite://")
    assert store.load_state("nobody") is None


def test_save_then_load_round_trips_state():
    store = _store("sqlite://")
    state = ExitState(status="EMERGENCY_EXIT_INCOMPLETE", attempt_number=2, last_reason="r")
    store.save_state(AGENT, state)
    loaded = store.load_state(AGENT)
    assert loaded == state


def test_save_state_upserts_in_place():
    store = _store("sqlite://")
    store.save_state(AGENT, ExitState("EMERGENCY_EXIT_INCOMPLETE", 1, "first"))
    store.save_state(AGENT, ExitState("COMPLETE", 3, "flat"))
    loaded = store.load_state(AGENT)
    assert loaded == ExitState("COMPLETE", 3, "flat")


def test_ensure_schema_is_idempotent():
    engine = create_engine_from_dsn("sqlite://")
    ensure_schema(engine)
    ensure_schema(engine)  # second call must not raise
    store = SqlIncidentStore(engine=engine)
    store.save_state(AGENT, ExitState("COMPLETE", 0, "ok"))
    assert store.load_state(AGENT).status == "COMPLETE"


def test_record_attempt_is_append_only(tmp_path):
    db = tmp_path / "incidents.sqlite"
    store = _store(f"sqlite:///{db}")
    store.record_attempt(AGENT, ExitAttempt("submit", 0, "exit-1", "ref-a"))
    store.record_attempt(AGENT, ExitAttempt("cancel_failed", -1, "tolerated"))
    # Read the audit table directly to confirm both rows persisted (append-only).
    engine = create_engine_from_dsn(f"sqlite:///{db}")
    from sqlalchemy import text

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT kind, submission_ref FROM emergency_exit_attempts ORDER BY id")
        ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("submit", "ref-a"),
        ("cancel_failed", None),
    ]


def test_state_is_durable_across_a_new_store_over_same_file(tmp_path):
    db = tmp_path / "incidents.sqlite"
    first = _store(f"sqlite:///{db}")
    first.save_state(AGENT, ExitState("EMERGENCY_EXIT_INCOMPLETE", 5, "mid-flatten"))

    # Simulate a process restart: a brand-new store/engine over the SAME file DB
    # must read the committed state back.
    second = _store(f"sqlite:///{db}")
    loaded = second.load_state(AGENT)
    assert loaded == ExitState("EMERGENCY_EXIT_INCOMPLETE", 5, "mid-flatten")


def test_custom_table_prefix_is_honoured(tmp_path):
    db = tmp_path / "p.sqlite"
    engine = create_engine_from_dsn(f"sqlite:///{db}")
    ensure_schema(engine, table_prefix="custom_")
    store = SqlIncidentStore(engine=engine, table_prefix="custom_")
    store.save_state(AGENT, ExitState("COMPLETE", 0, "ok"))
    from sqlalchemy import inspect

    tables = set(inspect(engine).get_table_names())
    assert "custom_exit_state" in tables
    assert "custom_exit_attempts" in tables


def test_create_engine_from_bad_dsn_is_sanitized():
    with pytest.raises(ControllerPortUnavailable) as exc:
        create_engine_from_dsn("not-a-real-dialect://user:secret@host/db")
    msg = str(exc.value)
    assert "secret" not in msg
    assert "host" not in msg
    assert "not-a-real-dialect" not in msg


class _BrokenEngine:
    """Engine stand-in whose transactions/connections raise a DB error."""

    def connect(self):
        raise SQLAlchemyError("connection refused to secret-host:5432")

    def begin(self):
        raise SQLAlchemyError("connection refused to secret-host:5432")


def test_broken_engine_raises_sanitized_on_read():
    store = SqlIncidentStore(engine=_BrokenEngine())
    with pytest.raises(ControllerPortUnavailable) as exc:
        store.load_state(AGENT)
    assert "secret-host" not in str(exc.value)
    assert "5432" not in str(exc.value)


def test_broken_engine_raises_sanitized_on_write():
    store = SqlIncidentStore(engine=_BrokenEngine())
    with pytest.raises(ControllerPortUnavailable) as exc:
        store.save_state(AGENT, ExitState("COMPLETE", 0, "ok"))
    assert "secret-host" not in str(exc.value)


def test_broken_engine_raises_sanitized_on_record_attempt():
    store = SqlIncidentStore(engine=_BrokenEngine())
    with pytest.raises(ControllerPortUnavailable) as exc:
        store.record_attempt(AGENT, ExitAttempt("submit", 0, "r", "ref"))
    assert "secret-host" not in str(exc.value)
