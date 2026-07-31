"""Deprecated simulation env vars must not break startup and must warn.

The paper-simulation settings (`paper_trading_enabled`, `shadow_mode_enabled`,
`paper_deposits_enabled`, `paper_withdrawals_enabled`, `v1_paper_initial_balance`,
`allow_mock_fallback`) were removed. A legacy production environment may still
set their `PURP_`-prefixed variables; that must be ignored (never re-activated)
and surfaced as a clear deprecation warning, not a crash.
"""
from __future__ import annotations

import warnings

import pytest

from app.config import (
    DEPRECATED_SIMULATION_ENV_VARS,
    Settings,
    warn_deprecated_simulation_env,
)


def test_deprecated_env_var_still_constructs_settings_and_warns(monkeypatch):
    monkeypatch.setenv("PURP_PAPER_TRADING_ENABLED", "true")

    with pytest.warns(DeprecationWarning, match="PURP_PAPER_TRADING_ENABLED"):
        config = Settings(_env_file=None)

    # The removed field must not reappear as an attribute...
    assert not hasattr(config, "paper_trading_enabled")
    # ...and it must not have leaked in as an unknown field either.
    assert "paper_trading_enabled" not in config.model_dump()


@pytest.mark.parametrize("name", DEPRECATED_SIMULATION_ENV_VARS)
def test_each_deprecated_var_is_warned_and_ignored(monkeypatch, name):
    monkeypatch.setenv(name, "true")

    with pytest.warns(DeprecationWarning, match=name):
        warn_deprecated_simulation_env()


def test_no_warning_when_no_deprecated_var_is_set(monkeypatch):
    for name in DEPRECATED_SIMULATION_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        # Must not raise: no deprecated var present means no warning.
        warn_deprecated_simulation_env()
        Settings(_env_file=None)


def test_deprecated_var_names_are_all_prefixed():
    assert all(name.startswith("PURP_") for name in DEPRECATED_SIMULATION_ENV_VARS)
    assert set(DEPRECATED_SIMULATION_ENV_VARS) == {
        "PURP_PAPER_TRADING_ENABLED",
        "PURP_SHADOW_MODE_ENABLED",
        "PURP_PAPER_DEPOSITS_ENABLED",
        "PURP_PAPER_WITHDRAWALS_ENABLED",
        "PURP_V1_PAPER_INITIAL_BALANCE",
        "PURP_ALLOW_MOCK_FALLBACK",
    }
