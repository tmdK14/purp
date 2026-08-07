"""Shared fixtures for the live-trading test suite.

The Phase 3C risk engine reads the process-global ``app.config.settings`` for the
emergency-stop and submission flags. To keep every trading test deterministic and
independent of collection order / ambient global state, this autouse fixture
pins both flags to their phase-invariant values (emergency stop OFF, submission
DISABLED) at the start of each trading test. Tests that need other values
override them locally via their own ``monkeypatch`` after this fixture runs.
"""
from __future__ import annotations

import pytest

from app.config import settings as _settings


@pytest.fixture(autouse=True)
def _pin_risk_global_flags(monkeypatch):
    monkeypatch.setattr(_settings, "emergency_stop_enabled", False, raising=False)
    monkeypatch.setattr(_settings, "live_submission_enabled", False, raising=False)
    yield
