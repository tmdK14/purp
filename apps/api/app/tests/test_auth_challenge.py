"""Plan 5 hardened EIP-191 challenge binding + replay/expiry/action tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.services.auth_challenge import (
    Challenge,
    ChallengeError,
    build_challenge,
    verify_challenge,
)

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)
WALLET = "0x1111111111111111111111111111111111111111"
ORIGINS = frozenset({"https://app.purp.win"})


def _challenge(**kw) -> Challenge:
    base = dict(
        domain="purp.win", origin="https://app.purp.win", wallet_address=WALLET,
        nonce="n-abc", issued_at=NOW, expires_at=NOW + timedelta(minutes=5),
        action="sign-in",
    )
    base.update(kw)
    return build_challenge(**base)


def _verify(ch, *, now=NOW, seen=lambda n: False, recovered=WALLET, **kw):
    base = dict(
        expected_domain="purp.win", allowed_origins=ORIGINS, expected_wallet=WALLET,
        expected_action="sign-in", now=now, nonce_seen=seen, recovered_wallet=recovered,
    )
    base.update(kw)
    verify_challenge(ch, **base)


def test_message_binds_every_field():
    msg = _challenge(session_id="s1").message()
    for token in ("purp.win", "https://app.purp.win", WALLET, "sign-in", "n-abc",
                  "Issued At", "Expires At", "Session: s1"):
        assert token in msg


def test_valid_challenge_passes():
    _verify(_challenge())  # must not raise


def test_cross_domain_replay_rejected():
    with pytest.raises(ChallengeError) as ei:
        _verify(_challenge(domain="evil.com"))
    assert ei.value.code == "DOMAIN_MISMATCH"


def test_cross_origin_rejected():
    with pytest.raises(ChallengeError) as ei:
        _verify(_challenge(origin="https://evil.example"))
    assert ei.value.code == "ORIGIN_MISMATCH"


def test_expired_challenge_rejected():
    with pytest.raises(ChallengeError) as ei:
        _verify(_challenge(), now=NOW + timedelta(minutes=10))
    assert ei.value.code == "EXPIRED"


def test_reused_nonce_rejected():
    with pytest.raises(ChallengeError) as ei:
        _verify(_challenge(), seen=lambda n: True)
    assert ei.value.code == "REPLAYED"


def test_changed_wallet_rejected():
    other = "0x2222222222222222222222222222222222222222"
    with pytest.raises(ChallengeError) as ei:
        _verify(_challenge(wallet_address=other))  # expected_wallet is still WALLET
    assert ei.value.code == "WALLET_MISMATCH"


def test_signature_from_other_wallet_rejected():
    other = "0x2222222222222222222222222222222222222222"
    with pytest.raises(ChallengeError) as ei:
        _verify(_challenge(), recovered=other)
    assert ei.value.code == "SIGNATURE_MISMATCH"


def test_changed_action_rejected():
    with pytest.raises(ChallengeError) as ei:
        _verify(_challenge(action="withdraw"))  # expected_action is "sign-in"
    assert ei.value.code == "ACTION_MISMATCH"


def test_expiry_must_be_after_issued_at():
    with pytest.raises(ChallengeError):
        build_challenge(domain="purp.win", origin="https://app.purp.win", wallet_address=WALLET,
                        nonce="n", issued_at=NOW, expires_at=NOW, action="sign-in")
