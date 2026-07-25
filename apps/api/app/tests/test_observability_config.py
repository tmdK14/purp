"""Phase 6 WS3 Task 1: environment + metrics-token config startup guards.

`environment` is validated to exactly {development, staging, production};
any other value fails Settings construction. staging and production must
fail startup (`validate_metrics_config`) when `metrics_token` is empty --
metrics endpoints are not safe to expose unauthenticated outside development.
"""
from __future__ import annotations

import pytest

from app.config import Settings, validate_metrics_config


def test_invalid_environment_fails_startup(monkeypatch):
    monkeypatch.setenv("PURP_ENVIRONMENT", "prod")  # not an allowed value
    with pytest.raises(Exception):
        Settings()


def test_invalid_environment_local_fails_startup(monkeypatch):
    monkeypatch.setenv("PURP_ENVIRONMENT", "local")
    with pytest.raises(Exception):
        Settings()


def test_staging_requires_metrics_token(monkeypatch):
    monkeypatch.delenv("PURP_METRICS_TOKEN", raising=False)
    s = Settings(environment="staging", metrics_token="")
    with pytest.raises(Exception):
        validate_metrics_config(s)


def test_production_requires_metrics_token(monkeypatch):
    monkeypatch.delenv("PURP_METRICS_TOKEN", raising=False)
    s = Settings(environment="production", metrics_token="")
    with pytest.raises(Exception):
        validate_metrics_config(s)


def test_staging_with_token_does_not_raise():
    s = Settings(environment="staging", metrics_token="s3cr3t")
    validate_metrics_config(s)  # no raise


def test_production_with_token_does_not_raise():
    s = Settings(environment="production", metrics_token="s3cr3t")
    validate_metrics_config(s)  # no raise


def test_development_default_and_token_optional():
    s = Settings()
    assert s.environment == "development"
    assert s.metrics_token == ""
    validate_metrics_config(s)  # no raise


def test_metrics_allow_unauthenticated_loopback_defaults_false():
    s = Settings()
    assert s.metrics_allow_unauthenticated_loopback is False
