"""Config resolver tests — a misconfigured DB URL must never crash-loop the app."""
from __future__ import annotations

from app.config import Settings


def test_blank_db_url_falls_back_to_sqlite(monkeypatch):
    monkeypatch.setenv("PURP_DATABASE_URL", "")
    assert Settings().database_url.startswith("sqlite")


def test_unresolved_reference_falls_back_to_sqlite(monkeypatch):
    # A Railway variable reference that didn't resolve (wrong service name).
    monkeypatch.setenv("PURP_DATABASE_URL", "${{Postgres.DATABASE_URL}}")
    assert Settings().database_url.startswith("sqlite")


def test_legacy_postgres_scheme_normalized(monkeypatch):
    monkeypatch.setenv("PURP_DATABASE_URL", "postgres://u:p@host:5432/db")
    assert Settings().database_url.startswith("postgresql://")


def test_railway_database_url_adopted_when_prefixed_unset(monkeypatch):
    monkeypatch.delenv("PURP_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host:5432/db")
    assert Settings().database_url == "postgresql://u:p@host:5432/db"
