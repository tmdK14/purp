"""Plan 6 — Lighter split-custody boundary tests (item 14 subset)."""
from __future__ import annotations

import pytest
from sqlmodel import Session, SQLModel, create_engine

from app.signer.lighter_boundary import (
    ALLOWED_ORDER_OPERATIONS,
    DENIED_OPERATIONS,
    FailClosedOrderSigner,
    LighterOrderSignerPort,
    LighterSubmissionPort,
    OrderOperation,
    PrivyOwnerWalletPort,
    SignerBoundaryError,
    SubmissionDisabled,
    UnavailableApiKeyManager,
    UnavailableOwnerWallet,
    VENUE_FACTS_UNVERIFIED,
    assert_allowed_operation,
    is_allowed_order_operation,
)
from app.signer.lighter_binding import (
    assert_status_transition,
    is_legal_status_transition,
    resolve_lighter_api_key_binding,
)


# ---- operation allowlist -------------------------------------------------- #
@pytest.mark.parametrize("op", list(OrderOperation))
def test_allowed_order_ops_pass(op):
    assert is_allowed_order_operation(op)
    assert assert_allowed_operation(op) is op


@pytest.mark.parametrize("denied", sorted(DENIED_OPERATIONS))
def test_denied_ops_rejected(denied):
    assert not is_allowed_order_operation(denied)
    with pytest.raises(SignerBoundaryError):
        assert_allowed_operation(denied)


def test_withdraw_and_transfer_are_denied():
    for op in ("withdraw", "transfer", "change_api_key", "create_sub_account", "sign_bytes", "generic_sdk_call"):
        assert op in DENIED_OPERATIONS
        with pytest.raises(SignerBoundaryError):
            assert_allowed_operation(op)


def test_unknown_operation_denied():
    with pytest.raises(SignerBoundaryError):
        assert_allowed_operation("something_else")
    assert assert_allowed_operation  # sanity


# ---- fail-closed defaults ------------------------------------------------- #
def test_default_order_signer_not_ready_and_fails_closed():
    s = FailClosedOrderSigner()
    assert isinstance(s, LighterOrderSignerPort)
    assert s.is_ready() is False
    assert s.readiness_reason() == VENUE_FACTS_UNVERIFIED
    with pytest.raises(SignerBoundaryError):
        s.sign(operation=OrderOperation.CREATE_ORDER, payload={})


def test_submission_disabled_by_default_and_rejects_denied_ops():
    g = SubmissionDisabled()
    assert isinstance(g, LighterSubmissionPort)
    assert g.is_ready() is False
    with pytest.raises(SignerBoundaryError):
        g.submit(operation=OrderOperation.CANCEL_ORDER, signed_tx={})
    # even a denied op string is rejected before anything else
    with pytest.raises(SignerBoundaryError):
        g.submit(operation="withdraw", signed_tx={})  # type: ignore[arg-type]


def test_owner_wallet_and_apikey_manager_fail_closed():
    w = UnavailableOwnerWallet()
    assert isinstance(w, PrivyOwnerWalletPort)
    assert w.is_available() is False
    with pytest.raises(SignerBoundaryError):
        w.register_api_key(agent_id=1, environment="testnet", public_key="0xabc")
    m = UnavailableApiKeyManager()
    assert m.registration_status(agent_id=1, environment="testnet") == "UNREGISTERED"
    with pytest.raises(SignerBoundaryError):
        m.generate_keypair()


# ---- rotation / revocation state machine ---------------------------------- #
def test_rotation_and_revocation_state_machine():
    assert is_legal_status_transition("PENDING_REGISTRATION", "ACTIVE")
    assert is_legal_status_transition("ACTIVE", "ROTATING")
    assert is_legal_status_transition("ROTATING", "ACTIVE")
    assert is_legal_status_transition("ACTIVE", "REVOKED")
    # REVOKED is terminal
    assert not is_legal_status_transition("REVOKED", "ACTIVE")
    assert not is_legal_status_transition("ACTIVE", "PENDING_REGISTRATION")
    with pytest.raises(SignerBoundaryError):
        assert_status_transition("REVOKED", "ACTIVE")


# ---- binding isolation ---------------------------------------------------- #
def _seed(session, **kw):
    from app.v1.models import LighterApiKeyBinding

    defaults = dict(
        agent_id=42, environment="testnet", lighter_account_index=100,
        lighter_subaccount_index=0, api_key_index=1, public_key="0xpub",
        public_key_fingerprint="fp1", signer_service_id="purp-lighter-signer",
        registration_status="REGISTERED", status="ACTIVE",
    )
    defaults.update(kw)
    row = LighterApiKeyBinding(**defaults)
    session.add(row)
    session.commit()
    return row


def test_binding_resolves_by_agent_env_never_by_pubkey():
    eng = create_engine("sqlite://")
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        _seed(s)
        assert resolve_lighter_api_key_binding(s, agent_id=42, environment="testnet").api_key_index == 1
        # cross-environment isolation (no testnet -> mainnet leak)
        assert resolve_lighter_api_key_binding(s, agent_id=42, environment="mainnet") is None
        # cross-agent isolation
        assert resolve_lighter_api_key_binding(s, agent_id=99, environment="testnet") is None
        with pytest.raises(SignerBoundaryError):
            resolve_lighter_api_key_binding(s, agent_id=42, environment="bogus")
