from eth_account import Account
from eth_account.messages import encode_defunct
from sqlmodel import Session, SQLModel, create_engine

from app.models import AuthNonce, UserSession  # noqa: F401
from app.services.auth import issue_nonce, verify_signature


def _session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def test_wallet_signature_creates_single_use_session():
    wallet = Account.create()
    with _session() as session:
        nonce, record = issue_nonce(session, wallet.address)
        signature = Account.sign_message(encode_defunct(text=record.message), wallet.key).signature.hex()
        raw_token, user_session = verify_signature(session, wallet.address, nonce, signature)
        assert len(raw_token) > 40
        assert user_session.address == wallet.address.lower()

        try:
            verify_signature(session, wallet.address, nonce, signature)
            assert False, "nonce replay should fail"
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 401


def test_signature_must_match_requested_wallet():
    wallet = Account.create()
    impostor = Account.create()
    with _session() as session:
        nonce, record = issue_nonce(session, wallet.address)
        signature = Account.sign_message(encode_defunct(text=record.message), impostor.key).signature.hex()
        try:
            verify_signature(session, wallet.address, nonce, signature)
            assert False, "mismatched signer should fail"
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 401


# --- Task 3.5: no-commit primitives + preserved legacy invariants -------------
from datetime import timedelta  # noqa: E402

from sqlmodel import select  # noqa: E402

from app.config import settings  # noqa: E402
from app.services.auth import (  # noqa: E402
    _aware,
    _hash,
    _now,
    build_session_token,
    load_valid_nonce,
    recover_signer,
    require_principal,
)


def _sign(wallet, message):
    return Account.sign_message(encode_defunct(text=message), wallet.key).signature.hex()


def test_verify_signature_invariants_preserved_end_to_end():
    """Successful legacy verify is unchanged: normalized address, default scopes,
    TTL, hash storage, nonce consumption, and the token works with /auth/me."""
    wallet = Account.create()
    with _session() as session:
        nonce, record = issue_nonce(session, wallet.address)
        raw_token, us = verify_signature(session, wallet.address, nonce, _sign(wallet, record.message))

        # normalized address + default scopes + ttl + hash storage
        assert us.address == wallet.address.lower()
        assert us.scopes == "account:read,account:trade"
        assert us.token_hash == _hash(raw_token)
        expected_exp = _now() + timedelta(hours=settings.auth_session_ttl_hours)
        assert abs((_aware(us.expires_at) - expected_exp).total_seconds()) < 120

        # successful verification consumes the nonce
        consumed = session.exec(
            select(AuthNonce).where(AuthNonce.nonce_hash == _hash(nonce))
        ).first()
        assert consumed.used_at is not None

        # returned token works with /auth/me's dependency (require_principal)
        principal = require_principal(authorization=f"Bearer {raw_token}", session=session)
        assert principal.address == wallet.address.lower()
        assert principal.scopes == frozenset({"account:read", "account:trade"})

        # reuse fails
        try:
            verify_signature(session, wallet.address, nonce, _sign(wallet, record.message))
            assert False, "nonce replay should fail"
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 401


def test_invalid_signature_leaves_nonce_unused():
    wallet = Account.create()
    with _session() as session:
        nonce, record = issue_nonce(session, wallet.address)
        try:
            verify_signature(session, wallet.address, nonce, "0x" + "00" * 65)  # garbage sig
            assert False, "invalid signature should fail"
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 401
        still = session.exec(select(AuthNonce).where(AuthNonce.nonce_hash == _hash(nonce))).first()
        assert still.used_at is None  # invalid crypto never consumes the nonce


def test_expired_nonce_behavior_unchanged():
    wallet = Account.create()
    with _session() as session:
        nonce, record = issue_nonce(session, wallet.address)
        record.expires_at = _now() - timedelta(seconds=10)
        session.add(record)
        session.commit()
        try:
            verify_signature(session, wallet.address, nonce, _sign(wallet, record.message))
            assert False, "expired nonce should fail"
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 401
            assert exc.detail == "nonce expired"


def test_load_valid_nonce_is_no_commit_no_mutation():
    wallet = Account.create()
    with _session() as session:
        nonce, record = issue_nonce(session, wallet.address)
        loaded = load_valid_nonce(session, wallet.address, nonce)
        assert loaded.nonce_hash == _hash(nonce)
        assert loaded.used_at is None                       # did NOT consume
        assert session.exec(select(UserSession)).all() == []  # created nothing
        # invalid/expired paths raise the exact legacy messages
        try:
            load_valid_nonce(session, wallet.address, "wrong-nonce")
            assert False
        except Exception as exc:
            assert exc.status_code == 401 and exc.detail == "invalid or used nonce"


def test_build_session_token_no_add_and_fields_match_legacy():
    wallet = Account.create()
    addr = wallet.address.lower()
    with _session() as session:
        raw, us = build_session_token(addr)
        assert us.id is None                                # not flushed/added
        assert us.address == addr
        assert us.scopes == "account:read,account:trade"    # default scopes unchanged
        assert us.token_hash == _hash(raw)
        assert _aware(us.expires_at) > _now()
        assert session.exec(select(UserSession)).all() == []  # helper added nothing


def test_recover_signer_matches_and_rejects():
    wallet = Account.create()
    sig = _sign(wallet, "hello")
    assert recover_signer("hello", sig, wallet.address.lower()) == wallet.address.lower()
    try:
        recover_signer("hello", sig, "0x" + "1" * 40)  # mismatch
        assert False
    except Exception as exc:
        assert exc.status_code == 401 and exc.detail == "signature does not match address"
