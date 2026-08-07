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


# --- Privy hybrid-login config (Task 1) ---------------------------------------
import json

import pytest

from app.config import validate_privy_config

_SECRET_KEY_BODY = "PEM-BODY-DO-NOT-LEAK-abc123def456"


def test_privy_disabled_defaults_boot_without_credentials():
    s = Settings()
    assert s.privy_auth_enabled is False
    assert s.privy_app_id == ""
    assert s.privy_verification_key.get_secret_value() == ""
    assert s.privy_identity_max_age_seconds == 300
    # disabled mode must validate cleanly with no Privy credentials
    validate_privy_config(s)


def test_privy_env_uses_purp_prefix(monkeypatch):
    monkeypatch.setenv("PURP_PRIVY_AUTH_ENABLED", "true")
    monkeypatch.setenv("PURP_PRIVY_APP_ID", "app-xyz")
    monkeypatch.setenv("PURP_PRIVY_VERIFICATION_KEY", _SECRET_KEY_BODY)
    monkeypatch.setenv("PURP_PRIVY_IDENTITY_MAX_AGE_SECONDS", "120")
    s = Settings()
    assert s.privy_auth_enabled is True
    assert s.privy_app_id == "app-xyz"
    assert s.privy_verification_key.get_secret_value() == _SECRET_KEY_BODY
    assert s.privy_identity_max_age_seconds == 120


def test_privy_enabled_valid_config_passes():
    s = Settings(privy_auth_enabled=True, privy_app_id="app-123",
                 privy_verification_key=_SECRET_KEY_BODY)
    validate_privy_config(s)  # must not raise


def test_privy_enabled_missing_app_id_fails():
    s = Settings(privy_auth_enabled=True, privy_app_id="",
                 privy_verification_key=_SECRET_KEY_BODY)
    with pytest.raises(ValueError) as ei:
        validate_privy_config(s)
    assert "PURP_PRIVY_APP_ID" in str(ei.value)


def test_privy_enabled_missing_verification_key_fails():
    s = Settings(privy_auth_enabled=True, privy_app_id="app-123",
                 privy_verification_key="")
    with pytest.raises(ValueError) as ei:
        validate_privy_config(s)
    msg = str(ei.value)
    assert "PURP_PRIVY_VERIFICATION_KEY" in msg  # names the setting
    assert _SECRET_KEY_BODY not in msg           # never leaks a value


@pytest.mark.parametrize("bad", [0, -1, -300])
def test_privy_zero_or_negative_max_age_fails(bad):
    s = Settings(privy_identity_max_age_seconds=bad)
    with pytest.raises(ValueError) as ei:
        validate_privy_config(s)
    assert "privy_identity_max_age_seconds" in str(ei.value)


def test_privy_verification_key_never_in_repr_dump_or_str():
    s = Settings(privy_auth_enabled=True, privy_app_id="app-123",
                 privy_verification_key=_SECRET_KEY_BODY)
    # repr / str / python dump / json dump must all be free of the raw value
    assert _SECRET_KEY_BODY not in repr(s)
    assert _SECRET_KEY_BODY not in str(s)
    assert _SECRET_KEY_BODY not in str(s.model_dump())
    assert _SECRET_KEY_BODY not in json.dumps(s.model_dump(mode="json"))
    # but it is intentionally retrievable for the verifier
    assert s.privy_verification_key.get_secret_value() == _SECRET_KEY_BODY


def test_startup_invokes_privy_validation_and_fails_closed(monkeypatch):
    """The lifespan must invoke validate_privy_config; an enabled-but-misconfigured
    Privy setup must abort startup (before any DB init)."""
    import app.main as main_mod
    from fastapi.testclient import TestClient

    bad = Settings(privy_auth_enabled=True, privy_app_id="app-123",
                   privy_verification_key="")  # enabled, missing key
    monkeypatch.setattr(main_mod, "settings", bad, raising=True)
    with pytest.raises(Exception) as ei:
        with TestClient(main_mod.app):
            pass
    assert _SECRET_KEY_BODY not in str(ei.value)  # startup errors never leak key material


def test_startup_healthy_when_privy_disabled(monkeypatch):
    """Default (disabled) Privy config boots the lifespan without raising."""
    import app.main as main_mod
    from fastapi.testclient import TestClient

    monkeypatch.setattr(main_mod, "settings", Settings(), raising=True)  # disabled defaults
    with TestClient(main_mod.app):
        pass  # startup + shutdown complete cleanly
