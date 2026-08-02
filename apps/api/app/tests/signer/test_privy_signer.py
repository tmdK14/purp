"""Plan 6 — PrivyLighterSigner unit tests (no live Privy creds; fakes)."""
from __future__ import annotations

import pytest
from sqlmodel import Session, SQLModel, create_engine

from app.signer.canonical import CanonicalOrderPayload
from app.signer.port import SignerPort, SignerUnavailable
from app.signer.privy import (
    ManagementPolicy,
    PrivyLighterSigner,
    TradingWalletPolicy,
    UnavailablePrivyClient,
    UnverifiedLighterCodec,
    resolve_agent_privy_wallet,
)


def _order(market_id=1, account_index=2):
    return CanonicalOrderPayload(
        market_id=market_id, client_order_index=5, base_amount_ticks=10, price_ticks=100,
        is_ask=False, order_type=0, time_in_force=0, reduce_only=False, order_expiry_ms=1000,
        account_index=account_index, api_key_index=0, nonce=1, integrator_account_index=0,
        integrator_taker_fee=0, integrator_maker_fee=0, correlation_id="c-1",
    )


class FakePrivy:
    def __init__(self, available=True): self._a = available; self.calls = []
    def is_available(self): return self._a
    def sign_hash(self, *, wallet_id, hash_hex, environment):
        self.calls.append((wallet_id, hash_hex, environment)); return "ab" * 32 + "01"


class FakeCodec:
    def order_hash(self, p): return "deadbeef"
    def cancel_hash(self, p): return "feedface"
    def encode_order_signature(self, p, sig): return (11, "TXINFO:" + sig[:6])
    def encode_cancel_signature(self, p, sig): return (12, "TXINFO:" + sig[:6])


def _policy(env="testnet", markets=frozenset({1})):
    return TradingWalletPolicy(environment=env, market_allowlist=markets,
                               max_notional_ticks=1000, max_leverage=3, max_orders_per_minute=60)


def _signer(client, codec=None, env="testnet", policy=None):
    return PrivyLighterSigner(client=client, codec=codec or FakeCodec(),
                              privy_wallet_id="wlt_123", environment=env, policy=policy or _policy(env))


def test_is_a_signer_port():
    assert isinstance(_signer(FakePrivy()), SignerPort)


def test_happy_path_returns_opaque_signed_order():
    c = FakePrivy()
    out = _signer(c).sign_order(_order())
    assert out.payload_hash == "deadbeef" and out.tx_type == 11 and out.client_order_index == 5
    assert c.calls == [("wlt_123", "deadbeef", "testnet")]


def test_fail_closed_without_privy():
    with pytest.raises(SignerUnavailable):
        _signer(UnavailablePrivyClient()).sign_order(_order())


def test_fail_closed_when_codec_unverified():
    with pytest.raises(SignerUnavailable):
        _signer(FakePrivy(), codec=UnverifiedLighterCodec()).sign_order(_order())


def test_policy_denies_non_allowlisted_market():
    with pytest.raises(SignerUnavailable):
        _signer(FakePrivy(), policy=_policy(markets=frozenset({99}))).sign_order(_order(market_id=1))


def test_testnet_policy_never_authorizes_mainnet():
    p = _policy(env="testnet")
    assert p.permits("lighter_order_create", market_id=1, environment="mainnet") is False


def test_policy_rejects_denied_operations_and_management_key_reuse():
    with pytest.raises(ValueError):
        TradingWalletPolicy(environment="testnet", market_allowlist=frozenset({1}),
                            max_notional_ticks=1, max_leverage=1, max_orders_per_minute=1,
                            allowed_operations=frozenset({"withdrawal"}))
    with pytest.raises(ValueError):
        ManagementPolicy(trading_authorization_key_id="k1", management_authorization_key_id="k1")


def test_binding_resolves_by_agent_and_env_never_by_address():
    from app.v1.models import AgentPrivyWallet
    eng = create_engine("sqlite://")
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        s.add(AgentPrivyWallet(user_id=1, agent_id=42, privy_user_id="pu", privy_wallet_id="wlt_42",
                               wallet_address="0xabc", environment="testnet", policy_id="pol_1"))
        s.commit()
        # correct env resolves; wrong env does NOT (no testnet->mainnet leak)
        assert resolve_agent_privy_wallet(s, agent_id=42, environment="testnet").privy_wallet_id == "wlt_42"
        assert resolve_agent_privy_wallet(s, agent_id=42, environment="mainnet") is None
        assert resolve_agent_privy_wallet(s, agent_id=99, environment="testnet") is None
