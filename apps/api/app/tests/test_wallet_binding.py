"""Plan 5 multi-wallet identity: bindings, add-wallet flow, ownership preservation."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401
from app.models import AuthNonce  # noqa: F401
from app.services.auth import issue_nonce, verify_add_wallet, verify_signature
from app.services.wallet_binding import (
    WalletBindingError,
    add_wallet,
    ensure_primary_identity,
    list_wallets,
    remove_wallet,
    resolve_user_id_for_wallet,
)
from app.v1.models import User, UserWalletBinding

NOW = datetime(2026, 8, 2, tzinfo=timezone.utc)
APP_ORIGIN = "https://app.purp.win"


def _session():
    e = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(e)
    return Session(e)


def test_first_signin_creates_identity_and_primary_binding():
    with _session() as s:
        uid = ensure_primary_identity(s, "0xAAA", NOW)
        s.commit()
        binding = list_wallets(s, uid)
        assert len(binding) == 1 and binding[0].is_primary and binding[0].wallet_address == "0xaaa"


def test_second_signin_same_wallet_resolves_same_user():
    with _session() as s:
        u1 = ensure_primary_identity(s, "0xAAA", NOW); s.commit()
        u2 = ensure_primary_identity(s, "0xAAA", NOW); s.commit()
        assert u1 == u2


def test_add_wallet_attaches_to_same_user_and_resolves_same_identity():
    with _session() as s:
        uid = ensure_primary_identity(s, "0xAAA", NOW); s.commit()
        add_wallet(s, user_id=uid, new_address="0xBBB", now=NOW)
        # Both wallets resolve to the same user (agent ownership by user preserved).
        assert resolve_user_id_for_wallet(s, "0xaaa") == uid
        assert resolve_user_id_for_wallet(s, "0xbbb") == uid
        assert len(list_wallets(s, uid)) == 2


def test_wallet_bound_to_another_user_cannot_be_reassigned():
    with _session() as s:
        u1 = ensure_primary_identity(s, "0xAAA", NOW); s.commit()
        u2 = ensure_primary_identity(s, "0xCCC", NOW); s.commit()
        with pytest.raises(WalletBindingError) as ei:
            add_wallet(s, user_id=u1, new_address="0xCCC", now=NOW)
        assert ei.value.code == "WALLET_MISMATCH"


def test_db_blocks_two_active_bindings_for_same_wallet():
    with _session() as s:
        u1 = ensure_primary_identity(s, "0xAAA", NOW); s.commit()
        u2 = ensure_primary_identity(s, "0xCCC", NOW); s.commit()
        s.add(UserWalletBinding(user_id=u2, wallet_address="0xaaa", is_primary=False,
                                status="ACTIVE", created_at=NOW, updated_at=NOW, verified_at=NOW))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()


def test_cannot_remove_last_wallet():
    with _session() as s:
        uid = ensure_primary_identity(s, "0xAAA", NOW); s.commit()
        with pytest.raises(WalletBindingError) as ei:
            remove_wallet(s, user_id=uid, address="0xAAA", now=NOW)
        assert ei.value.code == "LAST_WALLET"


def test_cannot_remove_primary_and_primary_does_not_auto_change():
    with _session() as s:
        uid = ensure_primary_identity(s, "0xAAA", NOW); s.commit()
        add_wallet(s, user_id=uid, new_address="0xBBB", now=NOW)
        with pytest.raises(WalletBindingError) as ei:
            remove_wallet(s, user_id=uid, address="0xAAA", now=NOW)  # primary
        assert ei.value.code == "PRIMARY_WALLET"
        # A non-primary wallet can be removed.
        remove_wallet(s, user_id=uid, address="0xBBB", now=NOW)
        remaining = list_wallets(s, uid)
        assert len(remaining) == 1 and remaining[0].is_primary  # primary unchanged


def test_add_wallet_flow_requires_fresh_signature_from_new_wallet():
    with _session() as s:
        w1, w2 = Account.create(), Account.create()
        uid = ensure_primary_identity(s, w1.address, NOW); s.commit()
        # Issue an add-wallet challenge for w2, bound to the session.
        nonce, rec = issue_nonce(s, w2.address, origin=APP_ORIGIN, action="add-wallet",
                                 session_ref="sess-1")
        sig = Account.sign_message(encode_defunct(text=rec.message), w2.key).signature.hex()
        binding = verify_add_wallet(s, current_user_id=uid, address=w2.address,
                                    nonce=nonce, signature=sig, origin=APP_ORIGIN)
        assert binding.user_id == uid
        assert resolve_user_id_for_wallet(s, w2.address.lower()) == uid


def test_add_wallet_rejects_signin_action_challenge():
    with _session() as s:
        w1, w2 = Account.create(), Account.create()
        uid = ensure_primary_identity(s, w1.address, NOW); s.commit()
        # A plain sign-in challenge must not be usable to add a wallet.
        nonce, rec = issue_nonce(s, w2.address, origin=APP_ORIGIN, action="sign-in")
        sig = Account.sign_message(encode_defunct(text=rec.message), w2.key).signature.hex()
        with pytest.raises(Exception) as ei:
            verify_add_wallet(s, current_user_id=uid, address=w2.address,
                              nonce=nonce, signature=sig, origin=APP_ORIGIN)
        assert getattr(ei.value, "status_code", None) == 401
