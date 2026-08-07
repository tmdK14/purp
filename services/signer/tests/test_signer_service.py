"""Isolated signer service flow (Plan 3 item 2 + fencing item 3).

Exercises every independent rejection and the happy path with injected fakes —
no real DB, KMS, or SDK. Proves the signer never trusts the request's claims,
re-reads fencing (including the pre-send CAS), and returns only a sanitized
decision.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.envelope import EncryptionContext, wrap_credential
from app.kms import LocalTestKmsPort
from app.main import AuthoritativeState, SignerService
from app.venue_signer import VenueSigner
from purp_trading_core.mandate import MandateSpec
from purp_trading_core.signer_contracts import CreateLimitIocOrderRequest

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)
_PRIV = "0f" * 32


def _mandate() -> MandateSpec:
    return MandateSpec(
        permitted_markets=("ETH",), max_leverage=Decimal("10"),
        max_position_notional_per_market=Decimal("100000"),
        max_total_deployed_margin=Decimal("100000"),
        max_single_order_notional=Decimal("100000"), max_open_positions=5,
        daily_loss_halt=Decimal("100000"), max_drawdown=Decimal("100000"),
        normal_slippage_bps=Decimal("50"), max_emergency_slippage_bps=Decimal("150"),
        recovery_mode="manual",
    )


class FakeKmsHolder:
    def __init__(self):
        self.kms = LocalTestKmsPort.for_tests()


_KMS = LocalTestKmsPort.for_tests()


def _wrapped(*, credential_version=1, policy_version=1):
    ctx = EncryptionContext(environment="testnet", agent_id="agent-1",
                            subaccount_index=11, credential_version=credential_version,
                            signer_policy_version=policy_version)
    return wrap_credential(_PRIV, kms=_KMS, context=ctx)


def _state(**over) -> AuthoritativeState:
    base = dict(
        agent_id="agent-1", subaccount_index=11, environment="testnet",
        policy_active=True, policy_version=1, mandate_version=1,
        effective_risk_version=1, strategy_version=1, current_fencing_generation=7,
        halted=False, revoked=False, unknown_orders_present=False,
        reconciliation_fresh=True, eligible=True, email_ready=True, push_ready=True,
        signing_domain_verified=True, wrapped_credential=_wrapped(),
        credential_version=1, size_decimals=4, price_decimals=2, mandate=_mandate(),
        effective_leverage=Decimal("10"), effective_position_notional=Decimal("100000"),
        effective_order_notional=Decimal("100000"), effective_total_margin=Decimal("100000"),
        current_market_position=Decimal("0"), open_positions_count=0,
        deployed_margin=Decimal("0"), nav=Decimal("10000"),
        day_start_nav=Decimal("10000"), peak_nav=Decimal("10000"),
    )
    base.update(over)
    return AuthoritativeState(**base)


class FakeVenue:
    def __init__(self, accepted=True, code=None):
        self.calls = 0
        self._accepted = accepted
        self._code = code

    async def submit_create_limit_ioc(self, *, unwrapped_key, payload):
        self.calls += 1
        assert unwrapped_key == _PRIV  # the child unwrapped the real key
        from app.venue_signer import VenueSubmitReceipt
        if self._accepted:
            return VenueSubmitReceipt(True, "0xabc", 500001, payload.client_order_index, None)
        return VenueSubmitReceipt(False, None, None, payload.client_order_index, self._code)


class FakeState:
    def __init__(self, state: AuthoritativeState, *, fencing_now=None, replay=False):
        self._state = state
        self._fencing_sequence = fencing_now if fencing_now is not None else state.current_fencing_generation
        self._replay = replay
        self.decisions = []
        self.requests = []
        self.fencing_reads = 0

    def load(self, request):
        return self._state

    def record_request(self, request, request_hash):
        if self._replay:
            return False
        self.requests.append((request.request_id, request_hash))
        return True

    def fencing_generation(self, agent_id):
        self.fencing_reads += 1
        # Allow a callable/list to model a generation that advances between reads.
        if callable(self._fencing_sequence):
            return self._fencing_sequence(self.fencing_reads)
        return self._fencing_sequence

    def record_decision(self, decision):
        self.decisions.append(decision)


def _request(**over) -> CreateLimitIocOrderRequest:
    base = dict(
        request_id="req-1", correlation_id="c", issued_at=NOW,
        expires_at=NOW + timedelta(minutes=5), agent_id="agent-1", subaccount_index=11,
        environment="testnet", policy_version=1, mandate_version=1,
        effective_risk_version=1, fencing_generation=7, market="ETH", market_id=0,
        is_ask=False, reduce_only=False, quantity=Decimal("0.5"),
        limit_price=Decimal("2005.00"), order_expiry_ms=1922000000000,
        expected_pre_position=Decimal("0"), max_post_position=Decimal("1.0"),
        execution_mode="normal", slippage_ceiling_bps=Decimal("30"),
        client_order_index=1, nonce=1, api_key_index=7,
    )
    base.update(over)
    return CreateLimitIocOrderRequest(**base)


def _run(state: FakeState, request, venue=None):
    svc = SignerService(state=state, kms=_KMS, venue_signer=_venue_signer(venue or FakeVenue()))
    return asyncio.run(svc.handle(request, now=NOW))


def _venue_signer(fake):
    vs = VenueSigner(client_factory=lambda **kw: None, base_url="https://api.rh-testnet.lighter.xyz", chain_id=46630)
    vs.submit_create_limit_ioc = fake.submit_create_limit_ioc  # type: ignore
    return vs


def test_happy_path_signs_and_returns_sanitized_decision():
    venue = FakeVenue()
    state = FakeState(_state())
    dec = _run(state, _request(), venue)
    assert dec.decision == "SIGNED"
    assert dec.venue_tx_hash == "0xabc"
    assert dec.reject_code is None
    assert dec.ruleset_version  # recorded
    # sanitized: no signed tx / key fields
    assert set(dec.__dataclass_fields__).isdisjoint({"signed_tx", "tx_info", "private_key"})
    assert venue.calls == 1


@pytest.mark.parametrize("over,code", [
    (dict(agent_id="other"), "AGENT_MISMATCH"),
    (dict(subaccount_index=99), "SUBACCOUNT_MISMATCH"),
    (dict(environment="mainnet"), "ENVIRONMENT_MISMATCH"),
    (dict(fencing_generation=999), "STALE_FENCING_TOKEN"),
    (dict(issued_at=NOW - timedelta(minutes=10),
          expires_at=NOW - timedelta(seconds=1)), "REQUEST_EXPIRED"),
])
def test_binding_and_fencing_rejections(over, code):
    dec = _run(FakeState(_state()), _request(**over))
    assert dec.decision == "REJECTED"
    assert dec.reject_code == code


@pytest.mark.parametrize("state_over,code", [
    (dict(policy_active=False), "SIGNER_POLICY_DISABLED"),
    (dict(revoked=True), "AGENT_REVOKED"),
    (dict(halted=True), "AGENT_HALTED"),
    (dict(signing_domain_verified=False), "SIGNING_DOMAIN_UNVERIFIED"),
    (dict(eligible=False), "ELIGIBILITY_FAILED"),
    (dict(email_ready=False), "NOTIFICATION_NOT_READY"),
    (dict(unknown_orders_present=True), "UNKNOWN_ORDER_OUTSTANDING"),
    (dict(reconciliation_fresh=False), "RECONCILIATION_STALE"),
])
def test_state_gate_rejections(state_over, code):
    dec = _run(FakeState(_state(**state_over)), _request())
    assert dec.decision == "REJECTED"
    assert dec.reject_code == code


def test_replayed_request_is_rejected():
    dec = _run(FakeState(_state(), replay=True), _request())
    assert dec.reject_code == "REQUEST_REPLAYED"


def test_stale_worker_after_unwrap_before_send_is_caught_by_cas():
    # Fencing reads: 1 (pre-risk) ok=7, 2 (before unwrap) ok=7, 3 (pre-send) -> 8.
    def advancing(read_n):
        return 7 if read_n < 3 else 8
    venue = FakeVenue()
    state = FakeState(_state(), fencing_now=advancing)
    dec = _run(state, _request(), venue)
    assert dec.decision == "REJECTED"
    assert dec.reject_code == "STALE_FENCING_TOKEN"
    assert venue.calls == 0  # never submitted


def test_venue_rejection_is_reported_not_signed():
    venue = FakeVenue(accepted=False, code=21120)
    dec = _run(FakeState(_state()), _request(), venue)
    assert dec.decision == "REJECTED"
    assert dec.reject_code == "VENUE_REJECTED"
    assert dec.venue_tx_hash is None
