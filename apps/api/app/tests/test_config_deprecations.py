"""Deprecated simulation env vars: an ENABLING value is REJECTED (fail closed);
an inert leftover (``=false``/``=0``) warns and still constructs.

Paper/simulation is not a runtime mode. Per Plan 6A a request to *select* it
(a truthy flag / non-zero paper balance) must be rejected at startup rather than
silently ignored, so no environment can attempt to turn paper on. A present but
disabled legacy variable must not crash a deployment — it is surfaced as a clear
deprecation warning.
"""
from __future__ import annotations

import warnings

import pytest

from app.config import (
    DEPRECATED_SIMULATION_ENV_VARS,
    Settings,
    SimulationModeRejected,
    reject_enabled_simulation_env,
    warn_deprecated_simulation_env,
)


def _enabling_value(name: str) -> str:
    return "100" if name == "PURP_V1_PAPER_INITIAL_BALANCE" else "true"


def _inert_value(name: str) -> str:
    return "0" if name == "PURP_V1_PAPER_INITIAL_BALANCE" else "false"


# --- enabling value => rejected (fail closed) ------------------------------

def test_enabling_paper_env_var_is_rejected_at_construction(monkeypatch):
    monkeypatch.setenv("PURP_PAPER_TRADING_ENABLED", "true")
    with pytest.raises(SimulationModeRejected, match="PURP_PAPER_TRADING_ENABLED"):
        Settings(_env_file=None)


@pytest.mark.parametrize("name", DEPRECATED_SIMULATION_ENV_VARS)
def test_each_enabling_var_is_rejected(monkeypatch, name):
    for other in DEPRECATED_SIMULATION_ENV_VARS:
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, _enabling_value(name))
    with pytest.raises(SimulationModeRejected, match=name):
        reject_enabled_simulation_env()


# --- inert leftover => warns and still constructs --------------------------

def test_inert_leftover_warns_and_still_constructs(monkeypatch):
    for other in DEPRECATED_SIMULATION_ENV_VARS:
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv("PURP_PAPER_TRADING_ENABLED", "false")

    with pytest.warns(DeprecationWarning, match="PURP_PAPER_TRADING_ENABLED"):
        config = Settings(_env_file=None)

    # The removed field must not reappear as an attribute or unknown field.
    assert not hasattr(config, "paper_trading_enabled")
    assert "paper_trading_enabled" not in config.model_dump()


@pytest.mark.parametrize("name", DEPRECATED_SIMULATION_ENV_VARS)
def test_each_inert_var_warns_and_does_not_raise(monkeypatch, name):
    for other in DEPRECATED_SIMULATION_ENV_VARS:
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, _inert_value(name))
    # inert value: reject must NOT raise...
    reject_enabled_simulation_env()
    # ...and warn must surface it.
    with pytest.warns(DeprecationWarning, match=name):
        warn_deprecated_simulation_env()


# --- nothing set => silent -------------------------------------------------

def test_no_warning_or_rejection_when_no_deprecated_var_is_set(monkeypatch):
    for name in DEPRECATED_SIMULATION_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        reject_enabled_simulation_env()  # must not raise
        warn_deprecated_simulation_env()  # must not warn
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
