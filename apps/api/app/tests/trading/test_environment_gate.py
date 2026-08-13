"""Shared environment dispatch gate (the single authoritative decision).

These prove the one gate that replaced the three hard ``!= "testnet"`` guards on
the live execution path:

* testnet is dispatchable ONLY for a testnet-bound deployment (both directions);
* mainnet is dispatchable ONLY when the deployment is explicitly + completely
  armed (production identity + mainnet venue + live switch on + both indices
  resolved). Dropping ANY single condition refuses it, with a sanitized reason;
* the coordinator refuses a non-dispatchable environment BEFORE any DB write.

Every message is sanitized: it carries only environment names and boolean arming
state, never a credential, token, or payload. No test touches the network.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.trading.execution.environment_gate import (
    EnvironmentNotDispatchable,
    assert_environment_dispatchable,
    mainnet_arming_status,
)
from app.trading.execution.live_submission import (
    EnvironmentNotPermittedError,
    LiveSubmissionCoordinator,
    NonTestnetEnvironmentError,
)
from app.trading.execution.preparation import OrderPreparationRequest

_TOKEN = "s3cr3t-internal-token-value"


class _Settings:
    """Duck-typed settings object. Mainnet-arming attrs default to the UNARMED
    sentinels so an unqualified mainnet is refused unless every field is set."""

    def __init__(
        self,
        *,
        lighter_environment: str = "testnet",
        environment: str = "development",
        live_submission_enabled: bool = False,
        mainnet_account_index: int = -1,
        mainnet_api_key_index: int = -1,
    ) -> None:
        self.lighter_environment = lighter_environment
        self.environment = environment
        self.live_submission_enabled = live_submission_enabled
        self.mainnet_account_index = mainnet_account_index
        self.mainnet_api_key_index = mainnet_api_key_index


def _armed(**overrides) -> _Settings:
    params = dict(
        lighter_environment="mainnet",
        environment="production",
        live_submission_enabled=True,
        mainnet_account_index=0,
        mainnet_api_key_index=3,
    )
    params.update(overrides)
    return _Settings(**params)


# --------------------------------------------------------------------------- #
# (a) default (testnet) settings: testnet allowed, mainnet refused with reasons
# --------------------------------------------------------------------------- #
def test_default_settings_permit_testnet() -> None:
    assert assert_environment_dispatchable("testnet", _Settings()) == "testnet"


def test_default_settings_refuse_mainnet_with_reasons() -> None:
    with pytest.raises(EnvironmentNotDispatchable) as exc:
        assert_environment_dispatchable("mainnet", _Settings())
    err = exc.value
    assert err.environment == "mainnet"
    # Every arming condition is unmet on a default testnet deployment.
    assert err.reasons  # non-empty, sanitized
    joined = "; ".join(err.reasons)
    assert "production" in joined
    assert "mainnet" in joined
    assert "live_submission_enabled" in joined
    # Sanitized: no credential/token material leaks into the reasons.
    assert _TOKEN not in joined


def test_unknown_environment_refused() -> None:
    with pytest.raises(EnvironmentNotDispatchable) as exc:
        assert_environment_dispatchable("paper", _Settings())
    assert "unknown environment" in "; ".join(exc.value.reasons)


def test_testnet_command_on_mainnet_deployment_refused_both_directions() -> None:
    # A mainnet-bound deployment must NOT quietly accept a testnet command.
    with pytest.raises(EnvironmentNotDispatchable) as exc:
        assert_environment_dispatchable("testnet", _armed())
    assert "lighter_environment=" in "; ".join(exc.value.reasons)


# --------------------------------------------------------------------------- #
# (b) fully-armed settings permit mainnet
# --------------------------------------------------------------------------- #
def test_fully_armed_permits_mainnet() -> None:
    assert assert_environment_dispatchable("mainnet", _armed()) == "mainnet"
    assert mainnet_arming_status(_armed()) == []


# --------------------------------------------------------------------------- #
# (c) partially-armed: each single missing condition refuses
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "override, needle",
    [
        ({"environment": "staging"}, "production"),
        ({"lighter_environment": "testnet"}, "lighter_environment is not 'mainnet'"),
        ({"live_submission_enabled": False}, "live_submission_enabled"),
        ({"mainnet_account_index": -1}, "mainnet_account_index"),
        ({"mainnet_api_key_index": -1}, "mainnet_api_key_index"),
    ],
)
def test_partially_armed_mainnet_refused(override, needle) -> None:
    settings = _armed(**override)
    with pytest.raises(EnvironmentNotDispatchable) as exc:
        assert_environment_dispatchable("mainnet", settings)
    assert needle in "; ".join(exc.value.reasons)


def test_mainnet_arming_status_lists_only_unmet() -> None:
    # Only the toggled-off condition is reported; the rest are satisfied.
    status = mainnet_arming_status(_armed(live_submission_enabled=False))
    assert any("live_submission_enabled" in r for r in status)
    assert not any("mainnet_account_index" in r for r in status)


# --------------------------------------------------------------------------- #
# (d) coordinator refuses a non-dispatchable environment BEFORE any DB write
# --------------------------------------------------------------------------- #
class _ExplodingSession:
    """Any DB access is a test failure: the gate must refuse before it."""

    def exec(self, *a, **k):  # pragma: no cover - must never be called
        raise AssertionError("coordinator touched the DB before the environment gate")

    def commit(self):  # pragma: no cover - must never be called
        raise AssertionError("coordinator committed before the environment gate")

    def get(self, *a, **k):  # pragma: no cover - must never be called
        raise AssertionError("coordinator read the DB before the environment gate")


class _ExplodingDispatchClient:
    async def submit(self, intent):  # pragma: no cover - must never be called
        raise AssertionError("coordinator dispatched before the environment gate")


def _mainnet_request() -> OrderPreparationRequest:
    return OrderPreparationRequest(
        live_agent_id=1,
        venue_account_index=42,
        api_key_index=1,
        strategy_version_id=1,
        mandate_version_id=1,
        effective_risk_authorization_id=1,
        market="ETH-PERP",
        market_id=0,
        side="buy",
        reduce_only=False,
        quantity=Decimal("1"),
        limit_price=Decimal("100"),
        slippage_bps=Decimal("5"),
        expected_pre_position=Decimal("0"),
        max_post_position=Decimal("10"),
        max_notional=Decimal("5000"),
        order_expiry_ms=1922000000000,
        nonce=0,
        environment="mainnet",
        idempotency_key="idem-gate-1",
        correlation_id="corr-gate-1",
    )


def test_coordinator_refuses_mainnet_on_unarmed_deployment_before_db_write() -> None:
    import asyncio

    coordinator = LiveSubmissionCoordinator(settings=_Settings())

    async def _go():
        await coordinator.submit(
            _ExplodingSession(),
            _mainnet_request(),
            market_meta=None,
            dispatch_client=_ExplodingDispatchClient(),
        )

    with pytest.raises(EnvironmentNotPermittedError) as exc:
        asyncio.run(_go())
    # Sanitized reasons are propagated for the route to surface.
    assert exc.value.environment == "mainnet"
    assert exc.value.reasons
    assert _TOKEN not in "; ".join(exc.value.reasons)


def test_deprecated_alias_is_subclass_of_environment_not_permitted() -> None:
    # Backward compatibility: existing importers of the old name keep working.
    assert issubclass(NonTestnetEnvironmentError, EnvironmentNotPermittedError)
