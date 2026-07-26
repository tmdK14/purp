"""Phase 6 WS5: production fail-closed database configuration.

`validate_database_config` must reject a staging/production deployment that
would run on ephemeral SQLite or a localhost DB, while leaving development (the
intended local SQLite default) untouched. Mirrors `validate_metrics_config`.
"""
from __future__ import annotations

import pytest

from app.config import Settings, validate_database_config


@pytest.fixture(autouse=True)
def _clear_ambient_db_env(monkeypatch):
    # `_resolve_database_url` consults these; clear them so each test's explicit
    # `database_url=` kwarg is what actually gets validated.
    monkeypatch.delenv("PURP_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)


def _settings(environment: str, database_url: str) -> Settings:
    return Settings(environment=environment, database_url=database_url)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_rejects_sqlite_in_real_environments(environment):
    settings = _settings(environment, "sqlite:///./purp.db")
    with pytest.raises(RuntimeError, match="SQLite"):
        validate_database_config(settings)


def test_rejects_empty_url_that_fell_back_to_sqlite():
    # Blank URL -> _resolve_database_url falls back to sqlite -> guard rejects.
    settings = _settings("production", "")
    assert settings.database_url.startswith("sqlite")
    with pytest.raises(RuntimeError, match="SQLite"):
        validate_database_config(settings)


def test_rejects_unresolved_reference_in_production():
    # An unresolved Railway reference also falls back to sqlite.
    settings = _settings("production", "${{Postgres.DATABASE_URL}}")
    assert settings.database_url.startswith("sqlite")
    with pytest.raises(RuntimeError, match="SQLite"):
        validate_database_config(settings)


@pytest.mark.parametrize(
    "host",
    ["localhost", "127.0.0.1", "127.0.0.2", "0.0.0.0", "[::1]", "[0:0:0:0:0:0:0:1]"],
)
def test_rejects_loopback_host_in_production(host):
    # IPv6 literals are bracketed in a URL; urlsplit(...).hostname strips them.
    # Broadened coverage: 127.0.0.0/8, 0.0.0.0, and expanded IPv6 loopback.
    settings = _settings("production", f"postgresql://u:p@{host}:5432/purp")
    with pytest.raises(RuntimeError, match="loopback|unspecified"):
        validate_database_config(settings)


def test_accepts_real_remote_postgres_in_production():
    settings = _settings("production", "postgresql://u:p@db.internal:5432/purp")
    validate_database_config(settings)  # must not raise


def test_accepts_legacy_postgres_scheme_normalized():
    # postgres:// is normalized to postgresql:// by _resolve_database_url; a
    # non-loopback host must pass.
    settings = _settings("production", "postgres://u:p@db.internal/purp")
    assert settings.database_url.startswith("postgresql://")
    validate_database_config(settings)  # must not raise


def test_development_sqlite_is_allowed():
    settings = _settings("development", "sqlite:///./purp.db")
    validate_database_config(settings)  # must not raise
