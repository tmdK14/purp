"""Tests for ``/health/execution`` and its read-only safety counts.

A minimal SQLite schema stands in for the four live-execution tables (only the
columns the counts read are created), so the queries run without the full ORM
or a PostgreSQL instance. The binding properties: the counts are correct, and a
database error fails closed to ``503`` rather than reporting a false all-clear.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.config import settings
from app.database import get_session
from app.main import app

_DDL = (
    "CREATE TABLE live_halt_incidents (id INTEGER PRIMARY KEY, resolved BOOLEAN)",
    "CREATE TABLE live_venue_orders "
    "(id INTEGER PRIMARY KEY, state TEXT, resolved_at TIMESTAMP)",
    "CREATE TABLE lighter_api_key_bindings "
    "(id INTEGER PRIMARY KEY, registration_status TEXT, status TEXT)",
)


def _seed(conn) -> None:
    # Halts: one active (resolved False), one resolved.
    conn.execute(
        text("INSERT INTO live_halt_incidents (resolved) VALUES (:r)"), {"r": False}
    )
    conn.execute(
        text("INSERT INTO live_halt_incidents (resolved) VALUES (:r)"), {"r": True}
    )
    # Orders: one UNKNOWN; one SUBMITTED unreconciled; one SUBMITTED reconciled;
    # one FILLED (neither).
    conn.execute(
        text("INSERT INTO live_venue_orders (state, resolved_at) VALUES ('UNKNOWN', NULL)")
    )
    conn.execute(
        text("INSERT INTO live_venue_orders (state, resolved_at) VALUES ('SUBMITTED', NULL)")
    )
    conn.execute(
        text(
            "INSERT INTO live_venue_orders (state, resolved_at) "
            "VALUES ('SUBMITTED', '2026-08-05T00:00:00')"
        )
    )
    conn.execute(
        text("INSERT INTO live_venue_orders (state, resolved_at) VALUES ('FILLED', NULL)")
    )
    # Bindings: one PENDING registration; one PENDING_REGISTRATION status; one ACTIVE.
    conn.execute(
        text(
            "INSERT INTO lighter_api_key_bindings (registration_status, status) "
            "VALUES ('PENDING', 'ACTIVE')"
        )
    )
    conn.execute(
        text(
            "INSERT INTO lighter_api_key_bindings (registration_status, status) "
            "VALUES ('COMPLETE', 'PENDING_REGISTRATION')"
        )
    )
    conn.execute(
        text(
            "INSERT INTO lighter_api_key_bindings (registration_status, status) "
            "VALUES ('COMPLETE', 'ACTIVE')"
        )
    )


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with engine.begin() as conn:
        for ddl in _DDL:
            conn.execute(text(ddl))
        _seed(conn)

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


def test_execution_health_counts(client):
    response = client.get("/health/execution")

    assert response.status_code == 200
    assert response.json() == {
        "active_halt_count": 1,
        "unknown_venue_order_count": 1,
        "pending_registration_count": 2,
        "submitted_unreconciled_count": 1,
    }


def test_execution_health_db_error_fails_closed(client):
    # Drop a table the counts depend on; the route must fail closed, not 500 or
    # report a partial/false all-clear.
    with client.engine.begin() as conn:
        conn.execute(text("DROP TABLE live_venue_orders"))

    response = client.get("/health/execution")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_execution_health_response_hides_secrets(client):
    body = client.get("/health/execution").text

    assert "postgres://" not in body
    assert "redis://" not in body
    assert settings.database_url not in body
