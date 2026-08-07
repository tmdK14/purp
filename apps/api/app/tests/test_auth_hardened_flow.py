"""Plan 5 hardened auth — production-path tests (wired issue/verify flow)."""
from __future__ import annotations

from datetime import timedelta

import pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import AuthNonce, UserSession
from app.services import auth as auth_svc
from app.services.auth import (
    _now,
    allowed_origins,
    issue_nonce,
    revoke_session,
    verify_signature,
)
from app.v1.models import User

APP_ORIGIN = "https://app.purp.win"
OTHER_ORIGIN = "https://evil.example"


def _session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def _sign(wallet, record) -> str:
    return Account.sign_message(encode_defunct(text=record.message), wallet.key).signature.hex()


def test_valid_hardened_authentication():
    wallet = Account.create()
    with _session() as s:
        nonce, rec = issue_nonce(s, wallet.address, origin=APP_ORIGIN, action="sign-in")
        assert "Origin: https://app.purp.win" in rec.message and "Action: sign-in" in rec.message
        token, us = verify_signature(s, wallet.address, nonce, _sign(wallet, rec),
                                     origin=APP_ORIGIN, action="sign-in")
        assert len(token) > 40 and us.address == wallet.address.lower()
        # A User identity was created for the wallet.
        assert s.exec(select(User).where(User.wallet_address == wallet.address.lower())).first()


def test_cross_origin_replay_rejected():
    wallet = Account.create()
    with _session() as s:
        nonce, rec = issue_nonce(s, wallet.address, origin=APP_ORIGIN)
        sig = _sign(wallet, rec)
        with pytest.raises(Exception) as ei:  # verify from a different origin
            verify_signature(s, wallet.address, nonce, sig, origin=OTHER_ORIGIN)
        assert getattr(ei.value, "status_code", None) == 401


def test_changed_action_rejected():
    wallet = Account.create()
    with _session() as s:
        nonce, rec = issue_nonce(s, wallet.address, origin=APP_ORIGIN, action="sign-in")
        sig = _sign(wallet, rec)
        with pytest.raises(Exception) as ei:
            verify_signature(s, wallet.address, nonce, sig, origin=APP_ORIGIN, action="withdraw")
        assert getattr(ei.value, "status_code", None) == 401


def test_changed_wallet_rejected():
    wallet, impostor = Account.create(), Account.create()
    with _session() as s:
        nonce, rec = issue_nonce(s, wallet.address, origin=APP_ORIGIN)
        bad = Account.sign_message(encode_defunct(text=rec.message), impostor.key).signature.hex()
        with pytest.raises(Exception) as ei:
            verify_signature(s, wallet.address, nonce, bad, origin=APP_ORIGIN)
        assert getattr(ei.value, "status_code", None) == 401


def test_cross_domain_replay_rejected():
    wallet = Account.create()
    with _session() as s:
        nonce, rec = issue_nonce(s, wallet.address, origin=APP_ORIGIN)
        # Tamper the persisted domain to a foreign one and recompute a consistent
        # content hash + message so only the domain check can catch it.
        from app.services.auth_challenge import build_challenge
        ch = build_challenge(domain="evil.com", origin=APP_ORIGIN,
                             wallet_address=wallet.address.lower(), nonce=nonce,
                             issued_at=rec.issued_at, expires_at=rec.expires_at, action="sign-in")
        rec.domain = "evil.com"
        rec.message = ch.message()
        rec.content_hash = auth_svc._content_hash(
            address=rec.address, domain="evil.com", origin=rec.origin, action=rec.action,
            nonce_hash=rec.nonce_hash, issued_at=rec.issued_at, expires_at=rec.expires_at,
            session_ref=rec.session_ref)
        s.add(rec); s.commit()
        sig = _sign(wallet, rec)
        with pytest.raises(Exception) as ei:
            verify_signature(s, wallet.address, nonce, sig, origin=APP_ORIGIN)
        assert getattr(ei.value, "status_code", None) == 401


def test_expired_challenge_rejected():
    wallet = Account.create()
    with _session() as s:
        nonce, rec = issue_nonce(s, wallet.address, origin=APP_ORIGIN)
        sig = _sign(wallet, rec)
        rec.expires_at = _now() - timedelta(seconds=1)
        s.add(rec); s.commit()
        with pytest.raises(Exception) as ei:
            verify_signature(s, wallet.address, nonce, sig, origin=APP_ORIGIN)
        assert getattr(ei.value, "status_code", None) == 401


def test_already_consumed_challenge_rejected():
    wallet = Account.create()
    with _session() as s:
        nonce, rec = issue_nonce(s, wallet.address, origin=APP_ORIGIN)
        sig = _sign(wallet, rec)
        verify_signature(s, wallet.address, nonce, sig, origin=APP_ORIGIN)
        with pytest.raises(Exception) as ei:  # simultaneous/second use
            verify_signature(s, wallet.address, nonce, sig, origin=APP_ORIGIN)
        assert getattr(ei.value, "status_code", None) == 401


def test_session_rotation_invalidates_pre_auth_session():
    wallet = Account.create()
    with _session() as s:
        pre = UserSession(address=wallet.address.lower(), token_hash="preauth",
                          expires_at=_now() + timedelta(hours=1))
        s.add(pre); s.commit(); s.refresh(pre)
        nonce, rec = issue_nonce(s, wallet.address, origin=APP_ORIGIN, session_ref=str(pre.id))
        verify_signature(s, wallet.address, nonce, _sign(wallet, rec), origin=APP_ORIGIN)
        s.refresh(pre)
        assert pre.revoked_at is not None  # pre-auth session invalidated


def test_logout_invalidates_session_in_store():
    wallet = Account.create()
    with _session() as s:
        nonce, rec = issue_nonce(s, wallet.address, origin=APP_ORIGIN)
        _, us = verify_signature(s, wallet.address, nonce, _sign(wallet, rec), origin=APP_ORIGIN)
        revoke_session(s, str(us.id))
        s.refresh(us)
        assert us.revoked_at is not None


def test_no_silent_wallet_rebind_and_multiple_wallets_are_distinct_identities():
    w1, w2 = Account.create(), Account.create()
    with _session() as s:
        for w in (w1, w2):
            nonce, rec = issue_nonce(s, w.address, origin=APP_ORIGIN)
            verify_signature(s, w.address, nonce, _sign(w, rec), origin=APP_ORIGIN)
        users = s.exec(select(User)).all()
        # Two wallets -> two distinct identities; neither silently rebound.
        addrs = {u.wallet_address for u in users}
        assert w1.address.lower() in addrs and w2.address.lower() in addrs
        assert len(users) == 2
