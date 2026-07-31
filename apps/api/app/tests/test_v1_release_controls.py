"""Phase 6 WS7: release-controls flag audit.

Asserts the exact V1 default feature-flag posture that gates a release:
the security-critical flags are OFF, the product flags are ON, and the
financial-enable flags ship OFF (operator-enabled via env override in
production -- see docs/v1/deploy-config.md). The "no runtime credential can
enable a live flag" invariant is asserted in
``test_v1_forbidden_capabilities.py`` for both live flags.

Audits the committed CODE defaults: ``Settings(_env_file=None)`` disables the
``.env`` file, and the fixture additionally clears any ambient ``PURP_*`` from
``os.environ`` so the assertion is truly independent of the runner's environment
(a stray ``PURP_*`` would otherwise be read by pydantic-settings).
"""
from __future__ import annotations

import os

import pytest

from app.config import Settings


@pytest.fixture()
def defaults(monkeypatch) -> Settings:
    for key in list(os.environ):
        if key.startswith("PURP_"):
            monkeypatch.delenv(key, raising=False)
    return Settings(_env_file=None)


# The release-blocking safety invariant: these MUST be False by default.
SECURITY_CRITICAL_FALSE = [
    "restricted_live_enabled",
    "public_live_enabled",
    "agent_live_trading_enabled",
    "agent_network_enabled",   # Phase 6 WS7: flipped True -> False
    "execution_enabled",
]

# Product surface that is ON for V1. Plan 1: paper_trading_enabled and
# shadow_mode_enabled were removed alongside the archived paper-simulation
# execution path, so they are no longer settings to audit.
PRODUCT_TRUE = [
    "agent_creation_enabled",
    "custom_agents_enabled",
    "template_agents_enabled",
]

# Financial-enable flags: ship OFF (safe default); production turns them on via
# an explicit env override. Plan 1: paper_deposits_enabled and
# paper_withdrawals_enabled were removed with the archived paper deposit /
# withdrawal path, leaving developer_fees_enabled as the remaining flag.
FINANCIAL_ENABLE_DEFAULT_FALSE = [
    "developer_fees_enabled",
]


@pytest.mark.parametrize("flag", SECURITY_CRITICAL_FALSE)
def test_security_critical_flags_are_off_by_default(defaults, flag):
    assert getattr(defaults, flag) is False, f"{flag} MUST default False for release"


@pytest.mark.parametrize("flag", PRODUCT_TRUE)
def test_product_flags_are_on_by_default(defaults, flag):
    assert getattr(defaults, flag) is True, f"{flag} should default True for V1"


@pytest.mark.parametrize("flag", FINANCIAL_ENABLE_DEFAULT_FALSE)
def test_financial_enable_flags_ship_off(defaults, flag):
    assert getattr(defaults, flag) is False, (
        f"{flag} must ship False; production enables it via env override"
    )


def test_two_live_flags_are_the_hard_release_blockers(defaults):
    # The two flags that must be impossible to enable in V1.
    assert defaults.restricted_live_enabled is False
    assert defaults.public_live_enabled is False
