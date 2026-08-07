"""PrivyLighterSigner — DEPRECATED as the Lighter ORDER signer (Plan 6 correction).

.. deprecated::
   SDK evidence (docs/live-trading/plan6-lighter-sdk-evidence.md) proves Lighter
   orders are signed by a Lighter-native API key (80-byte signature), NOT by a
   Privy secp256k1 wallet. Privy is the L1 OWNER wallet only. The order signer is
   ``app.signer.lighter_boundary.LighterOrderSignerPort`` (fail-closed) running in
   the isolated signer service. Do NOT use ``PrivyLighterSigner`` to sign orders.
   It is retained only for its fail-closed contract tests and will be removed once
   the isolated Lighter signer service is wired.

Original docstring (historical):
PrivyLighterSigner — the production ``SignerPort`` implementation (Plan 6).

Flow per signature:
  1. resolve the agent's ACTIVE Privy wallet binding by (agent_id, environment) —
     NEVER by address alone;
  2. enforce the trading policy (venue-op only, market allowlist, environment);
  3. compute the exact Lighter hash via the codec (fail-closed until verified);
  4. ask Privy to sign the hash with that wallet (policy-bound authorization sig);
  5. encode the venue signature (tx_type/tx_info) via the codec;
  6. return an opaque ``SignedOrderRequest`` — never a key.

Any unavailability (no binding, no Privy, unverified codec, policy denial) raises
``SignerUnavailable`` — the Plan 2 fail-closed default is preserved.
"""
from __future__ import annotations

from typing import Optional

from sqlmodel import Session, select

from ..canonical import CanonicalCancelPayload, CanonicalOrderPayload
from ..port import (
    SignedCancelRequest,
    SignedOrderRequest,
    SignerPort,
    SignerUnavailable,
)
from .client import PrivyClientPort, PrivyUnavailable
from .codec import LighterCodecUnverified, LighterPayloadCodec
from .policy import TradingWalletPolicy


def resolve_agent_privy_wallet(session: Session, *, agent_id: int, environment: str):
    """Return the single ACTIVE agent↔Privy-wallet binding, or None.

    Resolution is by (agent_id, environment) only — never by wallet address. A
    testnet binding can never satisfy a mainnet lookup (environment is matched)."""
    from app.v1.models import AgentPrivyWallet  # local import to avoid cycles

    if environment not in {"testnet", "mainnet"}:
        raise SignerUnavailable(f"invalid environment {environment!r}")
    row = session.exec(
        select(AgentPrivyWallet).where(
            AgentPrivyWallet.agent_id == agent_id,
            AgentPrivyWallet.environment == environment,
            AgentPrivyWallet.status == "ACTIVE",
        )
    ).first()
    return row


class PrivyLighterSigner:
    """Implements ``SignerPort`` (sign_order/sign_cancel) via Privy."""

    def __init__(
        self,
        *,
        client: PrivyClientPort,
        codec: LighterPayloadCodec,
        privy_wallet_id: str,
        environment: str,
        policy: TradingWalletPolicy,
    ) -> None:
        self._client = client
        self._codec = codec
        self._wallet_id = privy_wallet_id
        self._env = environment
        self._policy = policy

    def sign_order(self, payload: CanonicalOrderPayload) -> SignedOrderRequest:
        self._require_available()
        if not self._policy.permits(
            "lighter_order_create", market_id=payload.market_id, environment=self._env
        ):
            raise SignerUnavailable(
                f"policy denies order on market {payload.market_id} in {self._env}"
            )
        try:
            hash_hex = self._codec.order_hash(payload)
            signature = self._client.sign_hash(
                wallet_id=self._wallet_id, hash_hex=hash_hex, environment=self._env
            )
            tx_type, tx_info = self._codec.encode_order_signature(payload, signature)
        except (PrivyUnavailable, LighterCodecUnverified) as exc:
            raise SignerUnavailable(str(exc)) from exc
        return SignedOrderRequest(
            payload_hash=hash_hex,
            tx_type=tx_type,
            tx_info=tx_info,
            client_order_index=payload.client_order_index,
        )

    def sign_cancel(self, payload: CanonicalCancelPayload) -> SignedCancelRequest:
        self._require_available()
        if not self._policy.permits(
            "lighter_order_cancel", market_id=payload.market_id, environment=self._env
        ):
            raise SignerUnavailable(
                f"policy denies cancel on market {payload.market_id} in {self._env}"
            )
        try:
            hash_hex = self._codec.cancel_hash(payload)
            signature = self._client.sign_hash(
                wallet_id=self._wallet_id, hash_hex=hash_hex, environment=self._env
            )
            tx_type, tx_info = self._codec.encode_cancel_signature(payload, signature)
        except (PrivyUnavailable, LighterCodecUnverified) as exc:
            raise SignerUnavailable(str(exc)) from exc
        return SignedCancelRequest(
            payload_hash=hash_hex,
            tx_type=tx_type,
            tx_info=tx_info,
            order_index=payload.order_index,
        )

    def _require_available(self) -> None:
        if not self._client.is_available():
            raise SignerUnavailable("Privy signer is unavailable (fail closed)")
