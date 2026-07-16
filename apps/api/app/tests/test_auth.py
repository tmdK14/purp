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
