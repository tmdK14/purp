"""Service-level tests for the Privy exchange (app/services/privy_exchange.py).

Covers success, association, nonce policy, signature, the 409 state machine,
rollback, audit, session minting, and secret hygiene. Token fixtures use the real
spike shape: access tokens carry `sid` + no `linked_accounts`; identity tokens
carry `linked_accounts` (snake_case `chain_type`) + no `sid`.
"""
from __future__ import annotations

import json

import pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from pydantic import SecretStr
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.models import AuditEvent, AuthNonce, PrivyIdentity, UserSession
from app.services import auth as auth_svc
from app.services import privy_exchange as px
from app.services.privy_exchange import PrivyExchangeError, exchange_privy_session

APP_ID = "app-123"


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture(autouse=True)
def _cfg(privy_keys, monkeypatch):
    _, public_pem = privy_keys
    monkeypatch.setattr(settings, "privy_app_id", APP_ID, raising=False)
    monkeypatch.setattr(settings, "privy_verification_key", SecretStr(public_pem), raising=False)
    monkeypatch.setattr(settings, "privy_identity_max_age_seconds", 300, raising=False)


def _issue_and_sign(db, wallet):
    nonce, record = auth_svc.issue_nonce(db, wallet.address)
    signature = Account.sign_message(encode_defunct(text=record.message), wallet.key).signature.hex()
    return nonce, signature


def _tokens(make_token, wallet, did="did:privy:abc", linked_address=None, identity_sid=None):
    la = json.dumps([
        {"type": "wallet", "chain_type": "ethereum", "address": linked_address or wallet.address},
    ])
    access = make_token(sub=did)  # has sid, no linked_accounts
    identity = make_token(sub=did, sid=identity_sid, extra={"linked_accounts": la})
    return access, identity


def _call(db, wallet, nonce, sig, access, identity, address=None):
    return exchange_privy_session(
        db, address=address or wallet.address, nonce=nonce, signature=sig,
        access_token=access, identity_token=identity,
    )


def _nonce_used(db, nonce):
    rec = db.exec(select(AuthNonce).where(AuthNonce.nonce_hash == auth_svc._hash(nonce))).first()
    return rec.used_at is not None


def _audit_actions(db):
    return [e.action for e in db.exec(select(AuditEvent)).all()]


def _mismatch_event(db):
    return db.exec(
        select(AuditEvent).where(AuditEvent.action == "auth.privy.primary_mismatch")
    ).first()


def _fresh_db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def _trigger_did_bound_other_wallet(make_token, db) -> PrivyExchangeError:
    """Same Privy DID, second (different) wallet -> did_bound_other_wallet."""
    w1, w2 = Account.create(), Account.create()
    n1, s1 = _issue_and_sign(db, w1)
    a1, i1 = _tokens(make_token, w1, did="did:privy:same")
    _call(db, w1, n1, s1, a1, i1)  # bind did:same -> w1
    n2, s2 = _issue_and_sign(db, w2)
    a2, i2 = _tokens(make_token, w2, did="did:privy:same")
    try:
        _call(db, w2, n2, s2, a2, i2)
    except PrivyExchangeError as exc:
        return exc
    raise AssertionError("expected a 409 conflict")


def _trigger_wallet_bound_elsewhere(make_token, db) -> PrivyExchangeError:
    """Different Privy DID, same wallet -> wallet_bound_elsewhere."""
    w = Account.create()
    n1, s1 = _issue_and_sign(db, w)
    a1, i1 = _tokens(make_token, w, did="did:privy:one")
    _call(db, w, n1, s1, a1, i1)  # bind w -> did:one
    n2, s2 = _issue_and_sign(db, w)
    a2, i2 = _tokens(make_token, w, did="did:privy:two")
    try:
        _call(db, w, n2, s2, a2, i2)
    except PrivyExchangeError as exc:
        return exc
    raise AssertionError("expected a 409 conflict")


# ---------------- success + association ----------------

def test_first_login_binds_and_mints(make_token, db):
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    access, identity = _tokens(make_token, w)
    token, us = _call(db, w, nonce, sig, access, identity)
    assert token and us.address == w.address.lower()
    binding = db.get(PrivyIdentity, "did:privy:abc")
    assert binding is not None and binding.primary_wallet_address == w.address.lower()
    assert _nonce_used(db, nonce)
    assert "auth.privy.login" in _audit_actions(db)


def test_login_does_not_dual_write_plan7_identity_table(make_token, db):
    """Reconciliation invariant (main Privy is authoritative): a normal login
    writes ONLY ``privy_identities`` (main). Plan 7's ``privy_auth_identities``
    is retained as an INERT compatibility table and must NEVER receive a runtime
    binding — there is exactly ONE active identity mapping, never a dual-write."""
    from app.models import PrivyAuthIdentity

    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    access, identity = _tokens(make_token, w)
    token, _ = _call(db, w, nonce, sig, access, identity)
    assert token  # login succeeded
    assert len(db.exec(select(PrivyIdentity)).all()) == 1  # active table written
    assert len(db.exec(select(PrivyAuthIdentity)).all()) == 0  # inert table untouched


def test_second_login_same_wallet_updates_and_mints(make_token, db):
    w = Account.create()
    sessions = 0
    first_verified = None
    for _ in range(2):
        nonce, sig = _issue_and_sign(db, w)
        access, identity = _tokens(make_token, w)
        token, us = _call(db, w, nonce, sig, access, identity)
        sessions += 1
        if first_verified is None:
            first_verified = db.get(PrivyIdentity, "did:privy:abc").last_verified_at
    assert sessions == 2
    assert len(db.exec(select(PrivyIdentity)).all()) == 1  # single binding
    assert len(db.exec(select(UserSession)).all()) == 2    # two sessions


def test_identity_without_sid_is_accepted(make_token, db):
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    access, identity = _tokens(make_token, w, identity_sid=None)  # identity has no sid
    token, _ = _call(db, w, nonce, sig, access, identity)
    assert token


# ---------------- association / token failures (no nonce consumed) ----------------

def test_address_not_linked_401_nonce_untouched(make_token, db):
    w, other = Account.create(), Account.create()
    nonce, sig = _issue_and_sign(db, w)
    access, identity = _tokens(make_token, w, linked_address=other.address)  # w not linked
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, nonce, sig, access, identity)
    assert ei.value.status_code == 401
    assert not _nonce_used(db, nonce)


def test_bad_access_token_401_nonce_untouched(make_token, db):
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    _, identity = _tokens(make_token, w)
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, nonce, sig, "not-a-jwt", identity)
    assert ei.value.status_code == 401
    assert not _nonce_used(db, nonce)


def test_sub_mismatch_401(make_token, db):
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    la = json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": w.address}])
    access = make_token(sub="did:privy:one")
    identity = make_token(sub="did:privy:two", sid=None, extra={"linked_accounts": la})
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, nonce, sig, access, identity)
    assert ei.value.status_code == 401
    assert not _nonce_used(db, nonce)


def test_sid_mismatch_401(make_token, db):
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    # identity carries a sid that differs from the access sid -> reject
    access, identity = _tokens(make_token, w, identity_sid="sid-DIFFERENT")
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, nonce, sig, access, identity)
    assert ei.value.status_code == 401
    assert not _nonce_used(db, nonce)


def test_malformed_address_is_invalid_request(make_token, db):
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    access, identity = _tokens(make_token, w)
    with pytest.raises(PrivyExchangeError) as ei:
        exchange_privy_session(db, address="not-an-address", nonce=nonce, signature=sig,
                               access_token=access, identity_token=identity)
    assert ei.value.status_code == 400 and ei.value.code == "INVALID_REQUEST"


# ---------------- nonce + signature ----------------

def test_invalid_signature_after_lock_401_nonce_untouched(make_token, db):
    w, impostor = Account.create(), Account.create()
    nonce, record = auth_svc.issue_nonce(db, w.address)
    bad_sig = Account.sign_message(encode_defunct(text=record.message), impostor.key).signature.hex()
    access, identity = _tokens(make_token, w)
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, nonce, bad_sig, access, identity)
    assert ei.value.status_code == 401
    assert not _nonce_used(db, nonce)  # rollback released lock, nonce unused


def test_nonce_reused_after_success_401(make_token, db):
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    access, identity = _tokens(make_token, w)
    _call(db, w, nonce, sig, access, identity)  # 200
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, nonce, sig, access, identity)  # reuse
    assert ei.value.status_code == 401


# ---------------- 409 state machine + audit + no-binding-change ----------------

def test_different_wallet_same_did_conflicts_and_consumes_nonce(make_token, db):
    w1, w2 = Account.create(), Account.create()
    n1, s1 = _issue_and_sign(db, w1)
    a1, i1 = _tokens(make_token, w1)
    _call(db, w1, n1, s1, a1, i1)  # binds did -> w1

    n2, s2 = _issue_and_sign(db, w2)
    a2, i2 = _tokens(make_token, w2)  # same did, different wallet
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w2, n2, s2, a2, i2)
    assert ei.value.status_code == 409 and ei.value.code == "PRIMARY_WALLET_MISMATCH"
    assert _nonce_used(db, n2)  # 409 consumes the nonce
    # no session for w2; binding unchanged; mismatch audit written
    assert db.get(PrivyIdentity, "did:privy:abc").primary_wallet_address == w1.address.lower()
    assert len(db.exec(select(UserSession)).all()) == 1
    assert "auth.privy.primary_mismatch" in _audit_actions(db)
    # same DID already bound to another wallet -> did_bound_other_wallet
    assert json.loads(_mismatch_event(db).metadata_json) == {"reason": "did_bound_other_wallet"}


def test_cross_did_same_wallet_generic_409_and_consumes_nonce(make_token, db):
    w = Account.create()
    n1, s1 = _issue_and_sign(db, w)
    a1, i1 = _tokens(make_token, w, did="did:privy:one")
    _call(db, w, n1, s1, a1, i1)  # binds wallet -> did:one

    n2, s2 = _issue_and_sign(db, w)
    a2, i2 = _tokens(make_token, w, did="did:privy:two")  # different DID, same wallet
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n2, s2, a2, i2)
    assert ei.value.status_code == 409
    assert _nonce_used(db, n2)
    # no new binding for did:two; wallet still owned by did:one
    assert db.get(PrivyIdentity, "did:privy:two") is None
    assert db.get(PrivyIdentity, "did:privy:one").primary_wallet_address == w.address.lower()
    # selected wallet already bound to another DID -> wallet_bound_elsewhere
    assert json.loads(_mismatch_event(db).metadata_json) == {"reason": "wallet_bound_elsewhere"}


def test_nonce_reused_after_conflict_401(make_token, db):
    w1, w2 = Account.create(), Account.create()
    n1, s1 = _issue_and_sign(db, w1)
    a1, i1 = _tokens(make_token, w1)
    _call(db, w1, n1, s1, a1, i1)
    n2, s2 = _issue_and_sign(db, w2)
    a2, i2 = _tokens(make_token, w2)
    with pytest.raises(PrivyExchangeError):
        _call(db, w2, n2, s2, a2, i2)  # 409 consumes n2
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w2, n2, s2, a2, i2)  # reuse -> 401
    assert ei.value.status_code == 401


def test_conflict_audit_reasons_map_to_correct_fixed_codes(make_token):
    # each server-side audit reason is written for the correct conflict type
    with _fresh_db() as db1:
        _trigger_did_bound_other_wallet(make_token, db1)
        assert json.loads(_mismatch_event(db1).metadata_json) == {"reason": "did_bound_other_wallet"}
    with _fresh_db() as db2:
        _trigger_wallet_bound_elsewhere(make_token, db2)
        assert json.loads(_mismatch_event(db2).metadata_json) == {"reason": "wallet_bound_elsewhere"}


def test_both_conflicts_public_error_is_indistinguishable(make_token):
    with _fresh_db() as db1:
        e1 = _trigger_did_bound_other_wallet(make_token, db1)
    with _fresh_db() as db2:
        e2 = _trigger_wallet_bound_elsewhere(make_token, db2)
    # identical status, code, message, and generic string representation
    assert (e1.status_code, e1.code, e1.message) == (e2.status_code, e2.code, e2.message)
    assert (e1.status_code, e1.code) == (409, "PRIMARY_WALLET_MISMATCH")
    assert str(e1) == str(e2)
    # the exception itself never carries the distinguishing reason to the client...
    # (reason lives only in the audit row, not the public error surface)
    assert e1.reason == e2.reason  # the exception's public-facing reason is also identical
    assert e1.reason == "primary_wallet_mismatch"


def test_conflict_audit_metadata_has_no_sensitive_identifiers(make_token):
    for trigger in (_trigger_did_bound_other_wallet, _trigger_wallet_bound_elsewhere):
        with _fresh_db() as db:
            trigger(make_token, db)
            meta = _mismatch_event(db).metadata_json
            parsed = json.loads(meta)
            assert set(parsed.keys()) == {"reason"}  # ONLY the fixed reason
            assert parsed["reason"] in {"did_bound_other_wallet", "wallet_bound_elsewhere"}
            # no DID / wallet / sid / token / signature material in the metadata
            for needle in ("did:privy", "0x", "sid", "eyJ", "signature"):
                assert needle not in meta


def test_both_conflicts_consume_nonce_no_session_no_binding_change(make_token):
    # did_bound_other_wallet: nonce consumed, one session (from the first login), binding intact
    with _fresh_db() as db1:
        e1 = _trigger_did_bound_other_wallet(make_token, db1)
        assert e1.status_code == 409
        assert db1.get(PrivyIdentity, "did:privy:same").primary_wallet_address is not None
        assert len(db1.exec(select(UserSession)).all()) == 1  # only the first (successful) login
        used = [n.used_at is not None for n in db1.exec(select(AuthNonce)).all()]
        assert used == [True, True]  # both nonces consumed (success + the 409)
    # wallet_bound_elsewhere: no new binding for did:two, one session, both nonces consumed
    with _fresh_db() as db2:
        _trigger_wallet_bound_elsewhere(make_token, db2)
        assert db2.get(PrivyIdentity, "did:privy:two") is None
        assert len(db2.exec(select(UserSession)).all()) == 1
        used = [n.used_at is not None for n in db2.exec(select(AuthNonce)).all()]
        assert used == [True, True]


# ---------------- unexpected DB failure -> rollback + 503 ----------------

def test_unexpected_db_failure_rolls_back_503_nonce_untouched(make_token, db, monkeypatch):
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    access, identity = _tokens(make_token, w)

    def _boom(_addr):
        raise RuntimeError("db down")

    monkeypatch.setattr(px, "build_session_token", _boom)  # fail during mint
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, nonce, sig, access, identity)
    assert ei.value.status_code == 503 and ei.value.code == "AUTH_SERVICE_UNAVAILABLE"
    assert not _nonce_used(db, nonce)                       # rolled back -> nonce unused
    assert db.get(PrivyIdentity, "did:privy:abc") is None   # no binding persisted
    assert db.exec(select(UserSession)).all() == []         # no session persisted


# ---------------- secret hygiene ----------------

def test_error_is_sanitized_and_leaks_no_secrets(make_token, db):
    w = Account.create()
    secret_did = "did:privy:SECRET-DID-DO-NOT-LEAK"
    nonce, sig = _issue_and_sign(db, w)
    # unlinked address -> 401 path; use a secret-looking DID + sid in the tokens
    la = json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": Account.create().address}])
    access = make_token(sub=secret_did, sid="SECRET-SID")
    identity = make_token(sub=secret_did, sid=None, extra={"linked_accounts": la})
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, nonce, sig, access, identity)
    err = ei.value
    surface = " ".join([str(err), repr(err), err.code, err.message, err.reason, access, identity, sig])
    for needle in (secret_did, "SECRET-SID", access, identity, sig, w.address.lower()):
        assert needle not in " ".join([str(err), repr(err), err.code, err.message, err.reason])
    assert err.message == "Authentication failed" and err.code == "AUTHENTICATION_FAILED"
    assert err.__cause__ is None  # no chained JWT/DB exception surfaced


# ==================== route tests: POST /auth/privy/exchange ====================

@pytest.fixture()
def client(db, monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as main_module
    from app.database import get_session

    monkeypatch.setattr(settings, "privy_auth_enabled", True, raising=False)
    main_module._mutation_windows.clear()  # avoid cross-test limiter accumulation

    def _override():
        yield db

    main_module.app.dependency_overrides[get_session] = _override
    c = TestClient(main_module.app)  # no lifespan needed for these auth routes
    yield c
    main_module.app.dependency_overrides.clear()


def _valid_request(make_token, db, wallet=None, did="did:privy:abc"):
    wallet = wallet or Account.create()
    nonce, sig = _issue_and_sign(db, wallet)
    access, identity = _tokens(make_token, wallet, did=did)
    headers = {"Authorization": f"Bearer {access}", "privy-id-token": identity}
    body = {"address": wallet.address, "nonce": nonce, "signature": sig}
    return wallet, headers, body


def _route_exchange(client, make_token, db, wallet, did):
    nonce, sig = _issue_and_sign(db, wallet)
    access, identity = _tokens(make_token, wallet, did=did)
    return client.post(
        "/auth/privy/exchange",
        json={"address": wallet.address, "nonce": nonce, "signature": sig},
        headers={"Authorization": f"Bearer {access}", "privy-id-token": identity},
    )


def test_route_flag_off_returns_404_no_service_no_db(client, make_token, db, monkeypatch):
    import app.api.routes_auth as routes

    monkeypatch.setattr(settings, "privy_auth_enabled", False, raising=False)

    def _spy(*a, **k):
        raise AssertionError("exchange service must not be called when disabled")

    monkeypatch.setattr(routes, "exchange_privy_session", _spy)
    w, headers, body = _valid_request(make_token, db)
    before = (len(db.exec(select(PrivyIdentity)).all()), len(db.exec(select(UserSession)).all()))
    r = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert r.status_code == 404
    after = (len(db.exec(select(PrivyIdentity)).all()), len(db.exec(select(UserSession)).all()))
    assert before == after  # no binding/session mutation
    assert not _nonce_used(db, body["nonce"])  # nonce untouched


def test_route_happy_path_200_me_works_and_no_privy_leak(client, make_token, db):
    w, headers, body = _valid_request(make_token, db)
    r = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["token"] and data["address"] == w.address.lower()
    assert set(data.keys()) == {"token", "address", "scopes", "expires_at"}
    access = headers["Authorization"].split(" ", 1)[1]
    assert access not in r.text and headers["privy-id-token"] not in r.text
    assert "did:privy" not in r.text
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {data['token']}"})
    assert me.status_code == 200 and me.json()["address"] == w.address.lower()


def test_route_missing_authorization_is_structured_401(client, make_token, db):
    _, headers, body = _valid_request(make_token, db)
    r = client.post("/auth/privy/exchange", json=body, headers={"privy-id-token": headers["privy-id-token"]})
    assert r.status_code == 401
    assert r.json() == {"error": "AUTHENTICATION_FAILED", "message": "Authentication failed"}


def test_route_malformed_authorization_is_401(client, make_token, db):
    _, headers, body = _valid_request(make_token, db)
    r = client.post("/auth/privy/exchange", json=body,
                    headers={"Authorization": "Token abc", "privy-id-token": headers["privy-id-token"]})
    assert r.status_code == 401 and r.json()["error"] == "AUTHENTICATION_FAILED"


def test_route_empty_bearer_is_401(client, make_token, db):
    _, headers, body = _valid_request(make_token, db)
    r = client.post("/auth/privy/exchange", json=body,
                    headers={"Authorization": "Bearer    ", "privy-id-token": headers["privy-id-token"]})
    assert r.status_code == 401


def test_route_missing_privy_id_token_is_401(client, make_token, db):
    _, headers, body = _valid_request(make_token, db)
    r = client.post("/auth/privy/exchange", json=body, headers={"Authorization": headers["Authorization"]})
    assert r.status_code == 401 and r.json()["error"] == "AUTHENTICATION_FAILED"


def test_route_malformed_json_is_400_never_422(client, make_token, db):
    _, headers, _ = _valid_request(make_token, db)
    r = client.post("/auth/privy/exchange", content=b"not json",
                    headers={**headers, "Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json() == {"error": "INVALID_REQUEST", "message": "Invalid request"}


def test_route_missing_body_fields_is_400_never_422(client, make_token, db):
    _, headers, _ = _valid_request(make_token, db)
    r = client.post("/auth/privy/exchange", json={"nonce": "x"}, headers=headers)
    assert r.status_code == 400 and r.json()["error"] == "INVALID_REQUEST"


def test_route_wrong_type_body_is_400_never_422(client, make_token, db):
    _, headers, _ = _valid_request(make_token, db)
    r = client.post("/auth/privy/exchange",
                    json={"address": ["not", "a", "string"], "nonce": "n", "signature": "s"}, headers=headers)
    assert r.status_code == 400 and r.json()["error"] == "INVALID_REQUEST"


def test_route_service_401_mapping(client, make_token, db):
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    _, identity = _tokens(make_token, w)
    r = client.post("/auth/privy/exchange",
                    json={"address": w.address, "nonce": nonce, "signature": sig},
                    headers={"Authorization": "Bearer not-a-jwt", "privy-id-token": identity})
    assert r.status_code == 401 and r.json()["error"] == "AUTHENTICATION_FAILED"


def test_route_503_mapping(client, make_token, db, monkeypatch):
    import app.services.privy_exchange as pxmod

    def _boom(_addr):
        raise RuntimeError("db down")

    monkeypatch.setattr(pxmod, "build_session_token", _boom)
    w, headers, body = _valid_request(make_token, db)
    r = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert r.status_code == 503 and r.json()["error"] == "AUTH_SERVICE_UNAVAILABLE"


def test_route_409_did_bound_other_wallet_hides_internal_reason(client, make_token, db):
    w1, w2 = Account.create(), Account.create()
    assert _route_exchange(client, make_token, db, w1, "did:privy:same").status_code == 200
    r = _route_exchange(client, make_token, db, w2, "did:privy:same")
    assert r.status_code == 409
    assert r.json() == {"error": "PRIMARY_WALLET_MISMATCH", "message": "primary wallet mismatch"}
    assert "did_bound_other_wallet" not in r.text and "wallet_bound_elsewhere" not in r.text


def test_route_both_409_causes_have_identical_public_response(client, make_token, db):
    wa1, wa2 = Account.create(), Account.create()
    _route_exchange(client, make_token, db, wa1, "did:privy:A")
    rA = _route_exchange(client, make_token, db, wa2, "did:privy:A")  # same DID, other wallet
    wb = Account.create()
    _route_exchange(client, make_token, db, wb, "did:privy:B1")
    rB = _route_exchange(client, make_token, db, wb, "did:privy:B2")  # same wallet, other DID
    assert rA.status_code == rB.status_code == 409
    assert rA.json() == rB.json()  # indistinguishable public body
    assert "did_bound_other_wallet" not in rA.text
    assert "wallet_bound_elsewhere" not in rB.text


def test_route_429_uses_existing_mutation_limiter(client, make_token, db, monkeypatch):
    import app.main as main_module

    main_module._mutation_windows.clear()
    monkeypatch.setattr(settings, "mutation_rate_limit_per_minute", 1, raising=False)
    _, headers, body = _valid_request(make_token, db)
    first = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert first.status_code != 429  # first request counts
    second = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert second.status_code == 429
    assert second.json() == {"detail": "mutation rate limit exceeded"}  # existing limiter, not a new one


def test_route_legacy_verify_still_works(client, db):
    w = Account.create()
    nonce, record = auth_svc.issue_nonce(db, w.address)
    sig = Account.sign_message(encode_defunct(text=record.message), w.key).signature.hex()
    r = client.post("/auth/verify", json={"address": w.address, "nonce": nonce, "signature": sig})
    assert r.status_code == 200 and r.json()["token"]


def test_openapi_contains_route_request_schema_and_both_headers():
    import app.main as main_module

    schema = main_module.app.openapi()
    op = schema["paths"]["/auth/privy/exchange"]["post"]
    req_schema = op["requestBody"]["content"]["application/json"]["schema"]
    assert set(req_schema["properties"].keys()) == {"address", "nonce", "signature"}
    header_params = {p["name"] for p in op.get("parameters", []) if p["in"] == "header"}
    assert {"authorization", "privy-id-token"} <= header_params


CANONICAL_401 = {"error": "AUTHENTICATION_FAILED", "message": "Authentication failed"}


def test_all_401_failures_return_byte_identical_response(client, make_token, db):
    """Every authentication-failure cause returns the exact same 401 status + body,
    so no cause is distinguishable and the internal reason is never exposed."""
    responses = []

    def post(headers, body):
        return client.post("/auth/privy/exchange", json=body, headers=headers)

    # 1. missing Authorization
    _, headers, body = _valid_request(make_token, db)
    responses.append(("missing_authorization", post({"privy-id-token": headers["privy-id-token"]}, body)))

    # 2. malformed Bearer scheme
    _, headers, body = _valid_request(make_token, db)
    responses.append(("malformed_bearer",
                      post({"Authorization": "Token abc", "privy-id-token": headers["privy-id-token"]}, body)))

    # 3. empty Bearer value
    _, headers, body = _valid_request(make_token, db)
    responses.append(("empty_bearer",
                      post({"Authorization": "Bearer    ", "privy-id-token": headers["privy-id-token"]}, body)))

    # 4. missing privy-id-token
    _, headers, body = _valid_request(make_token, db)
    responses.append(("missing_identity_header", post({"Authorization": headers["Authorization"]}, body)))

    # 5. empty privy-id-token
    _, headers, body = _valid_request(make_token, db)
    responses.append(("empty_identity_header",
                      post({"Authorization": headers["Authorization"], "privy-id-token": ""}, body)))

    # 6. invalid access token
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    _, identity = _tokens(make_token, w)
    responses.append(("invalid_access_token",
                      post({"Authorization": "Bearer not-a-jwt", "privy-id-token": identity},
                           {"address": w.address, "nonce": nonce, "signature": sig})))

    # 7. invalid identity token
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    access, _ = _tokens(make_token, w)
    responses.append(("invalid_identity_token",
                      post({"Authorization": f"Bearer {access}", "privy-id-token": "not-a-jwt"},
                           {"address": w.address, "nonce": nonce, "signature": sig})))

    # 8. DID mismatch (access sub != identity sub)
    w = Account.create()
    nonce, sig = _issue_and_sign(db, w)
    la = json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": w.address}])
    access = make_token(sub="did:privy:one")
    identity = make_token(sub="did:privy:two", sid=None, extra={"linked_accounts": la})
    responses.append(("did_mismatch",
                      post({"Authorization": f"Bearer {access}", "privy-id-token": identity},
                           {"address": w.address, "nonce": nonce, "signature": sig})))

    # 9. unlinked wallet
    w, other = Account.create(), Account.create()
    nonce, sig = _issue_and_sign(db, w)
    access, identity = _tokens(make_token, w, linked_address=other.address)
    responses.append(("unlinked_wallet",
                      post({"Authorization": f"Bearer {access}", "privy-id-token": identity},
                           {"address": w.address, "nonce": nonce, "signature": sig})))

    # 10. invalid / unknown nonce
    w = Account.create()
    access, identity = _tokens(make_token, w)
    responses.append(("invalid_nonce",
                      post({"Authorization": f"Bearer {access}", "privy-id-token": identity},
                           {"address": w.address, "nonce": "unknown-nonce", "signature": "0xabc"})))

    # 11. reused nonce (after a successful exchange)
    _, headers, body = _valid_request(make_token, db)
    assert post(headers, body).status_code == 200
    responses.append(("reused_nonce", post(headers, body)))

    # 12. invalid signature
    w, impostor = Account.create(), Account.create()
    nonce, record = auth_svc.issue_nonce(db, w.address)
    bad_sig = Account.sign_message(encode_defunct(text=record.message), impostor.key).signature.hex()
    access, identity = _tokens(make_token, w)
    responses.append(("invalid_signature",
                      post({"Authorization": f"Bearer {access}", "privy-id-token": identity},
                           {"address": w.address, "nonce": nonce, "signature": bad_sig})))

    for label, r in responses:
        assert r.status_code == 401, f"{label}: status {r.status_code}"
        assert r.json() == CANONICAL_401, f"{label}: body {r.json()}"
    # every body is literally identical
    assert len({r.text for _, r in responses}) == 1


@pytest.mark.asyncio
async def test_route_offloads_exchange_keeping_event_loop_responsive(db, make_token, monkeypatch):
    """The blocking exchange is offloaded to a worker thread, so the event loop
    stays responsive while an exchange is mid-flight. Uses synchronization events
    (no sleeps): a synchronous fake blocks in the worker thread; concurrently a
    GET /health must complete promptly; then the fake is released and the exchange
    completes. If the route stopped offloading (ran the blocking call on the loop),
    /health could not be served while the fake is blocked."""
    import asyncio
    import threading

    import httpx

    import app.api.routes_auth as routes
    import app.main as main_mod
    from app.database import get_session
    from app.services.auth import build_session_token

    monkeypatch.setattr(settings, "privy_auth_enabled", True, raising=False)
    main_mod._mutation_windows.clear()

    def _override():
        yield db

    main_mod.app.dependency_overrides[get_session] = _override

    entered = threading.Event()
    release = threading.Event()

    def _fake_exchange(session, *, address, nonce, signature, access_token, identity_token):
        entered.set()  # signal we are inside the worker thread
        assert release.wait(timeout=10), "fake exchange was never released"
        raw, us = build_session_token(address)
        session.add(us)
        session.commit()
        session.refresh(us)
        return raw, us

    monkeypatch.setattr(routes, "exchange_privy_session", _fake_exchange)

    _, headers, body = _valid_request(make_token, db)
    transport = httpx.ASGITransport(app=main_mod.app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            exchange_task = asyncio.create_task(
                client.post("/auth/privy/exchange", json=body, headers=headers)
            )
            try:
                # wait (off the loop) until the fake is blocking in the worker thread
                await asyncio.to_thread(entered.wait, 5)
                assert entered.is_set(), "exchange fake never entered the worker thread"
                # the event loop must serve /health while the exchange is blocked
                health = await asyncio.wait_for(client.get("/health"), timeout=5)
                assert health.status_code == 200 and health.json()["status"] == "ok"
                # release the worker; the exchange then completes successfully
                release.set()
                resp = await asyncio.wait_for(exchange_task, timeout=10)
                assert resp.status_code == 200 and resp.json()["token"]
            finally:
                release.set()  # never leave a blocked worker thread dangling
                if not exchange_task.done():
                    try:
                        await asyncio.wait_for(exchange_task, timeout=10)
                    except BaseException:
                        exchange_task.cancel()
    finally:
        main_mod.app.dependency_overrides.clear()
