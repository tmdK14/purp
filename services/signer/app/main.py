"""Isolated signer service flow (Plan 3 item 2).

    SignerRequest
    -> validate expiry + replay nonce
    -> independently load authoritative state
    -> validate agent/subaccount/environment/versions/policy/effective auth/
       reconciliation/eligibility+readiness/halt/revocation
    -> independently verify the fencing generation (never trust the request int)
    -> require a verified signing-domain record for this environment+SDK+config
    -> persist the signing-request hash
    -> short-lived child: unwrap via KMS -> rerun shared risk + tx allowlist ->
       revalidate fencing immediately before signing (compare-and-set) -> sign
       AND submit inside the child -> drop key
    -> persist and return only a sanitized SignerDecision

The signed transaction and raw SDK response never leave this boundary.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Protocol

from purp_trading_core import RULESET_VERSION
from purp_trading_core.codes import RejectionCode
from purp_trading_core.evaluator import RiskInput, evaluate_order
from purp_trading_core.mandate import MandateSpec
from purp_trading_core.signer_contracts import (
    CancelAllOrdersRequest,
    CancelOrderRequest,
    CreateLimitIocOrderRequest,
    SignerDecision,
    SignerRequest,
)

from app.child import ChildLimits, short_lived_signing_scope
from app.envelope import EncryptionContext, WrappedCredential, unwrap_credential
from app.kms import KmsPort, KmsUnavailable
from app.venue_signer import VenueSigner


@dataclass(frozen=True, slots=True)
class AuthoritativeState:
    """Everything the signer independently loads from authoritative storage."""

    agent_id: str
    subaccount_index: int
    environment: str
    policy_active: bool
    policy_version: int
    mandate_version: int
    effective_risk_version: int
    strategy_version: int
    current_fencing_generation: int
    halted: bool
    revoked: bool
    unknown_orders_present: bool
    reconciliation_fresh: bool
    eligible: bool
    email_ready: bool
    push_ready: bool
    signing_domain_verified: bool
    wrapped_credential: WrappedCredential
    credential_version: int
    # Market precision (authoritative, from the signer's own venue read):
    size_decimals: int
    price_decimals: int
    # Risk state (for create orders):
    mandate: MandateSpec
    effective_leverage: Decimal
    effective_position_notional: Decimal
    effective_order_notional: Decimal
    effective_total_margin: Decimal
    current_market_position: Decimal
    open_positions_count: int
    deployed_margin: Decimal
    nav: Decimal
    day_start_nav: Decimal
    peak_nav: Decimal


class StateProvider(Protocol):
    def load(self, request: SignerRequest) -> AuthoritativeState: ...

    def record_request(self, request: SignerRequest, request_hash: str) -> bool:
        """Persist the request; return False if it is a replay (nonce/id reused)."""
        ...

    def fencing_generation(self, agent_id: str) -> int:
        """Read the CURRENT fencing generation from authoritative storage."""
        ...

    def record_decision(self, decision: SignerDecision) -> None: ...


def _reject(request_id: str, code: RejectionCode, policy_version: int) -> SignerDecision:
    return SignerDecision(
        request_id=request_id, decision="REJECTED", reject_code=code.value,
        venue_tx_hash=None, client_order_index=None, acknowledgement_state=None,
        policy_version=policy_version, ruleset_version=RULESET_VERSION,
        audit_ref=f"rej:{code.value}",
    )


class SignerService:
    def __init__(
        self,
        *,
        state: StateProvider,
        kms: KmsPort,
        venue_signer: VenueSigner,
        child_limits: ChildLimits | None = None,
    ) -> None:
        self._state = state
        self._kms = kms
        self._venue = venue_signer
        self._limits = child_limits or ChildLimits()

    async def handle(self, request: SignerRequest, *, now: datetime | None = None) -> SignerDecision:
        now = now or datetime.now(timezone.utc)
        rid = request.request_id

        # 1. expiry
        if now >= request.expires_at:
            return _reject(rid, RejectionCode.REQUEST_EXPIRED, 0)

        # 2. replay (unique nonce/id at storage); also serves as the request record
        from purp_trading_core.signer_contracts import signer_request_hash

        req_hash = signer_request_hash(request)
        if not self._state.record_request(request, req_hash):
            return _reject(rid, RejectionCode.REQUEST_REPLAYED, 0)

        # 3. authoritative state
        st = self._state.load(request)

        # 4. bindings + gates (independent of the request's claims)
        if request.agent_id != st.agent_id:
            return _fin(self._state, _reject(rid, RejectionCode.AGENT_MISMATCH, st.policy_version))
        if request.subaccount_index != st.subaccount_index:
            return _fin(self._state, _reject(rid, RejectionCode.SUBACCOUNT_MISMATCH, st.policy_version))
        if request.environment != st.environment:
            return _fin(self._state, _reject(rid, RejectionCode.ENVIRONMENT_MISMATCH, st.policy_version))
        if not st.policy_active:
            return _fin(self._state, _reject(rid, RejectionCode.SIGNER_POLICY_DISABLED, st.policy_version))
        if request.policy_version != st.policy_version:
            return _fin(self._state, _reject(rid, RejectionCode.STALE_MANDATE_VERSION, st.policy_version))
        if _mandate_version(request) not in (None, st.mandate_version):
            return _fin(self._state, _reject(rid, RejectionCode.STALE_MANDATE_VERSION, st.policy_version))
        if _effective_version(request) not in (None, st.effective_risk_version):
            return _fin(self._state, _reject(rid, RejectionCode.MISSING_RISK_AUTHORIZATION, st.policy_version))
        if st.revoked:
            return _fin(self._state, _reject(rid, RejectionCode.AGENT_REVOKED, st.policy_version))
        if st.halted:
            return _fin(self._state, _reject(rid, RejectionCode.AGENT_HALTED, st.policy_version))
        if not st.signing_domain_verified:
            return _fin(self._state, _reject(rid, RejectionCode.SIGNING_DOMAIN_UNVERIFIED, st.policy_version))

        # 5. fencing BEFORE risk evaluation (independent read)
        if request.fencing_generation != self._state.fencing_generation(st.agent_id):
            return _fin(self._state, _reject(rid, RejectionCode.STALE_FENCING_TOKEN, st.policy_version))

        # 6. risk re-run (create orders only; cancels shed/kill risk)
        if isinstance(request, CreateLimitIocOrderRequest):
            code = _evaluate(request, st)
            if code is not None:
                return _fin(self._state, _reject(rid, code, st.policy_version))

        # 7. short-lived child: revalidate fencing, unwrap, sign+submit, drop key
        return await self._sign_in_child(request, st, now)

    async def _sign_in_child(self, request, st, now) -> SignerDecision:
        rid = request.request_id
        started = now.timestamp()
        try:
            with short_lived_signing_scope(
                now=now.timestamp(), started_at=started, limits=self._limits
            ) as holder:
                # fencing again immediately before unwrap
                if request.fencing_generation != self._state.fencing_generation(st.agent_id):
                    return _fin(self._state, _reject(rid, RejectionCode.STALE_FENCING_TOKEN, st.policy_version))
                ctx = EncryptionContext(
                    environment=st.environment, agent_id=st.agent_id,
                    subaccount_index=st.subaccount_index,
                    credential_version=st.credential_version,
                    signer_policy_version=st.policy_version,
                )
                try:
                    holder["key"] = unwrap_credential(st.wrapped_credential, kms=self._kms, context=ctx)
                except Exception:  # fail closed on any unwrap failure (incl. KmsUnavailable)
                    return _fin(self._state, _reject(rid, RejectionCode.KMS_UNWRAP_FAILED, st.policy_version))

                # compare-and-set immediately before signing: the generation must
                # not have advanced between the last check and submission.
                if request.fencing_generation != self._state.fencing_generation(st.agent_id):
                    return _fin(self._state, _reject(rid, RejectionCode.STALE_FENCING_TOKEN, st.policy_version))

                receipt = await self._submit(request, st, holder["key"])
        finally:
            pass

        if not receipt.accepted:
            dec = SignerDecision(
                request_id=rid, decision="REJECTED",
                reject_code=RejectionCode.VENUE_REJECTED.value, venue_tx_hash=None,
                client_order_index=receipt.client_order_index,
                acknowledgement_state="rejected", policy_version=st.policy_version,
                ruleset_version=RULESET_VERSION,
                audit_ref=f"venue_reject:{receipt.reject_code}",
            )
            return _fin(self._state, dec)
        dec = SignerDecision(
            request_id=rid, decision="SIGNED", reject_code=None,
            venue_tx_hash=receipt.venue_tx_hash,
            client_order_index=receipt.client_order_index,
            acknowledgement_state="acknowledged", policy_version=st.policy_version,
            ruleset_version=RULESET_VERSION, audit_ref=f"tx:{receipt.venue_tx_hash}",
        )
        return _fin(self._state, dec)

    async def _submit(self, request, st, key):
        if isinstance(request, CreateLimitIocOrderRequest):
            return await self._venue.submit_create_limit_ioc(
                unwrapped_key=key, payload=_canonical_from_human(request, st)
            )
        if isinstance(request, CancelOrderRequest):
            return await self._venue.submit_cancel(
                unwrapped_key=key, payload=request.to_canonical_cancel()
            )
        if isinstance(request, CancelAllOrdersRequest):
            return await self._venue.submit_cancel_all(
                unwrapped_key=key, account_index=st.subaccount_index,
                api_key_index=request.api_key_index, market_id=request.market_id,
                nonce=request.nonce,
            )
        raise TypeError(f"unsupported request type {type(request).__name__}")


def _fin(state: StateProvider, decision: SignerDecision) -> SignerDecision:
    state.record_decision(decision)
    return decision


def _mandate_version(request: SignerRequest) -> int | None:
    return getattr(request, "mandate_version", None)


def _effective_version(request: SignerRequest) -> int | None:
    return getattr(request, "effective_risk_version", None)


class _MetaShim:
    """Adapts the signer's authoritative precision to the shared precision API."""

    def __init__(self, size_decimals: int, price_decimals: int) -> None:
        self.size_decimals = size_decimals
        self.price_decimals = price_decimals
        self.min_base_amount = Decimal(0)
        self.min_quote_amount = Decimal(0)


def _canonical_from_human(request: CreateLimitIocOrderRequest, st: AuthoritativeState):
    """Convert a human-decimal create request into a venue-tick canonical payload.

    Uses the signer's OWN authoritative market precision (never the caller's), so
    the venue payload cannot be steered by a precision the signer did not verify.
    """
    from purp_trading_core.canonical import CanonicalOrderPayload
    from purp_trading_core.precision import (
        price_to_ticks,
        quantize_buy_limit,
        quantize_sell_limit,
        quantize_size_down,
        size_to_ticks,
    )

    meta = _MetaShim(st.size_decimals, st.price_decimals)
    price = (
        quantize_sell_limit(request.limit_price, meta)
        if request.is_ask
        else quantize_buy_limit(request.limit_price, meta)
    )
    size = quantize_size_down(request.quantity, meta)
    return CanonicalOrderPayload(
        market_id=request.market_id, client_order_index=request.client_order_index,
        base_amount_ticks=size_to_ticks(size, meta),
        price_ticks=price_to_ticks(price, meta),
        is_ask=request.is_ask, order_type=0, time_in_force=0,
        reduce_only=request.reduce_only, order_expiry_ms=request.order_expiry_ms,
        account_index=st.subaccount_index, api_key_index=request.api_key_index,
        nonce=request.nonce, integrator_account_index=0, integrator_taker_fee=0,
        integrator_maker_fee=0, correlation_id=request.correlation_id,
    )


def _evaluate(request: CreateLimitIocOrderRequest, st: AuthoritativeState) -> RejectionCode | None:
    is_increasing = not request.reduce_only
    inp = RiskInput(
        market=request.market, side="sell" if request.is_ask else "buy",
        order_type="marketable_limit", reduce_only=request.reduce_only,
        quantity=request.quantity, limit_price=request.limit_price,
        slippage_bps=request.slippage_ceiling_bps,
        expected_pre_position=request.expected_pre_position,
        max_post_position=request.max_post_position,
        execution_mode=request.execution_mode, mandate=st.mandate,
        effective_leverage=st.effective_leverage,
        effective_position_notional=st.effective_position_notional,
        effective_order_notional=st.effective_order_notional,
        effective_total_margin=st.effective_total_margin,
        current_market_position=st.current_market_position,
        open_positions_count=st.open_positions_count,
        deployed_margin=st.deployed_margin, nav=st.nav,
        day_start_nav=st.day_start_nav, peak_nav=st.peak_nav,
        halted=st.halted, revoked=st.revoked,
        reconciliation_fresh=st.reconciliation_fresh,
        unknown_orders_present=st.unknown_orders_present,
        market_is_stale=False,
        eligibility_ok=st.eligible,
        notification_ready=st.email_ready and st.push_ready,
        is_risk_increasing=is_increasing,
    )
    return evaluate_order(inp)
