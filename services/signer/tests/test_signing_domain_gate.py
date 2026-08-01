"""Release gate: the signer refuses to sign without a verified signing domain."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.envelope import EncryptionContext, wrap_credential
from app.kms import LocalTestKmsPort
from app.main import AuthoritativeState, SignerService
from app.venue_signer import VenueSigner
from purp_trading_core.mandate import MandateSpec
from purp_trading_core.signer_contracts import CreateLimitIocOrderRequest

_KMS = LocalTestKmsPort.for_tests()
NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


def _mandate():
    return MandateSpec(
        permitted_markets=("ETH",), max_leverage=Decimal("10"),
        max_position_notional_per_market=Decimal("100000"),
        max_total_deployed_margin=Decimal("100000"),
        max_single_order_notional=Decimal("100000"), max_open_positions=5,
        daily_loss_halt=Decimal("100000"), max_drawdown=Decimal("100000"),
        normal_slippage_bps=Decimal("50"), max_emergency_slippage_bps=Decimal("150"),
        recovery_mode="manual")


def test_signer_refuses_when_signing_domain_unverified():
    wrapped = wrap_credential("0f" * 32, kms=_KMS, context=EncryptionContext(
        environment="testnet", agent_id="a", subaccount_index=11,
        credential_version=1, signer_policy_version=1))
    state = AuthoritativeState(
        agent_id="a", subaccount_index=11, environment="testnet", policy_active=True,
        policy_version=1, mandate_version=1, effective_risk_version=1, strategy_version=1,
        current_fencing_generation=1, halted=False, revoked=False,
        unknown_orders_present=False, reconciliation_fresh=True, eligible=True,
        email_ready=True, push_ready=True, signing_domain_verified=False,
        wrapped_credential=wrapped, credential_version=1, size_decimals=4,
        price_decimals=2, mandate=_mandate(), effective_leverage=Decimal("10"),
        effective_position_notional=Decimal("100000"),
        effective_order_notional=Decimal("100000"),
        effective_total_margin=Decimal("100000"), current_market_position=Decimal("0"),
        open_positions_count=0, deployed_margin=Decimal("0"), nav=Decimal("10000"),
        day_start_nav=Decimal("10000"), peak_nav=Decimal("10000"))

    class _State:
        def load(self, r): return state
        def record_request(self, r, h): return True
        def fencing_generation(self, a): return 1
        def record_decision(self, d): pass

    vs = VenueSigner(client_factory=lambda **kw: None,
                     base_url="https://api.rh-testnet.lighter.xyz", chain_id=46630)
    called = {"n": 0}

    async def _never(**kw):
        called["n"] += 1
    vs.submit_create_limit_ioc = _never  # type: ignore

    req = CreateLimitIocOrderRequest(
        request_id="r", correlation_id="c", issued_at=NOW,
        expires_at=NOW + timedelta(minutes=5), agent_id="a", subaccount_index=11,
        environment="testnet", policy_version=1, mandate_version=1,
        effective_risk_version=1, fencing_generation=1, market="ETH", market_id=0,
        is_ask=False, reduce_only=False, quantity=Decimal("0.5"),
        limit_price=Decimal("2005.00"), order_expiry_ms=1922000000000,
        expected_pre_position=Decimal("0"), max_post_position=Decimal("1.0"),
        execution_mode="normal", slippage_ceiling_bps=Decimal("30"),
        client_order_index=1, nonce=1, api_key_index=7)

    dec = asyncio.run(SignerService(state=_State(), kms=_KMS, venue_signer=vs).handle(req, now=NOW))
    assert dec.decision == "REJECTED"
    assert dec.reject_code == "SIGNING_DOMAIN_UNVERIFIED"
    assert called["n"] == 0
