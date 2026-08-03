"""Tests for the Plan 6A Privy -> Purp session exchange + route.

Covers success/idempotency/association, token failures, hardened nonce +
signature policy, the environment-scoped binding conflict state machine (409),
disabled-identity rejection, cross-environment isolation, rollback -> 503, audit,
session minting, secret hygiene, and the route contract (flag 404, header/body
validation, status mapping, legacy /auth/verify, OpenAPI, rate limit).

Token fixtures (privy_keys/make_token) come from conftest. The nonce+signature
use plan-6a's hardened `issue_nonce` + EIP-191 signing.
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
from app.database import get_session
from app.main import app
from app.models import AuditEvent, AuthNonce, PrivyAuthIdentity, UserSession
from app.services import auth as auth_svc
from app.services import privy_exchange as px
from app.services.privy_exchange import PrivyExchangeError, exchange_privy_session

APP_ID = "app-123"


@pytest.fixture(autouse=True)
def _cfg(privy_keys, monkeypatch):
    _, public_pem = privy_keys
    monkeypatch.setattr(settings, "privy_app_id", APP_ID, raising=False)
    monkeypatch.setattr(settings, "privy_verification_key", SecretStr(public_pem), raising=False)
    monkeypatch.setattr(settings, "privy_identity_max_age_seconds", 300, raising=False)


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _issue_and_sign(db, wallet):
    nonce, record = auth_svc.issue_nonce(db, wallet.address)
    signature = Account.sign_message(encode_defunct(text=record.message), wallet.key).signature.hex()
    return nonce, signature


def _tokens(make_token, wallet, did="did:privy:abc", linked_address=None, identity_sid=None):
    la = json.dumps([
        {"type": "wallet", "chain_type": "ethereum", "address": linked_address or wallet.address},
    ])
    access = make_token(sub=did)                                   # has sid, no linked_accounts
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


def _binding(db, did, env=None):
    env = env or settings.environment
    return db.exec(
        select(PrivyAuthIdentity).where(
            PrivyAuthIdentity.environment == env, PrivyAuthIdentity.privy_user_id == did
        )
    ).first()


def _audit_actions(db):
    return [e.action for e in db.exec(select(AuditEvent)).all()]


# --------------------------------------------------------------------------- #
# success + association
# --------------------------------------------------------------------------- #
def test_first_login_binds_and_mints(make_token, db):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    a, i = _tokens(make_token, w, did="did:privy:abc")
    token, sess = _call(db, w, n, s, a, i)
    assert len(token) > 40
    assert sess.address == w.address.lower()
    b = _binding(db, "did:privy:abc")
    assert b is not None and b.primary_wallet_address == w.address.lower()
    assert b.environment == settings.environment
    assert _nonce_used(db, n) is True
    assert "auth.privy.login" in _audit_actions(db)


def test_second_login_same_wallet_idempotent_and_mints(make_token, db):
    w = Account.create()
    n1, s1 = _issue_and_sign(db, w)
    a1, i1 = _tokens(make_token, w, did="did:privy:abc")
    _call(db, w, n1, s1, a1, i1)
    first = _binding(db, "did:privy:abc")
    first_created = first.created_at
    n2, s2 = _issue_and_sign(db, w)
    a2, i2 = _tokens(make_token, w, did="did:privy:abc")
    token2, _ = _call(db, w, n2, s2, a2, i2)
    assert len(token2) > 40
    rows = db.exec(select(PrivyAuthIdentity)).all()
    assert len(rows) == 1                       # still exactly one binding
    assert rows[0].created_at == first_created  # not recreated
    assert rows[0].last_verified_at >= first_created


def test_identity_without_sid_is_accepted(make_token, db):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    a, i = _tokens(make_token, w, identity_sid=None)  # identity token carries no sid
    token, _ = _call(db, w, n, s, a, i)
    assert len(token) > 40


# --------------------------------------------------------------------------- #
# token failures -> 401, nonce untouched
# --------------------------------------------------------------------------- #
def test_address_not_linked_401_nonce_untouched(make_token, db):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    a, i = _tokens(make_token, w, linked_address="0x" + "b" * 40)  # links a DIFFERENT wallet
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n, s, a, i)
    assert ei.value.status_code == 401
    assert _nonce_used(db, n) is False


def test_bad_access_token_401_nonce_untouched(make_token, db):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    _, i = _tokens(make_token, w)
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n, s, "garbage.token", i)
    assert ei.value.status_code == 401
    assert _nonce_used(db, n) is False


def test_sub_mismatch_401(make_token, db):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    access = make_token(sub="did:privy:one")
    la = json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": w.address}])
    identity = make_token(sub="did:privy:two", sid=None, extra={"linked_accounts": la})
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n, s, access, identity)
    assert ei.value.status_code == 401
    assert _nonce_used(db, n) is False


def test_sid_mismatch_401(make_token, db):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    access = make_token(sub="did:privy:abc", sid="sid-A")
    la = json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": w.address}])
    identity = make_token(sub="did:privy:abc", sid="sid-B", extra={"linked_accounts": la})
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n, s, access, identity)
    assert ei.value.status_code == 401
    assert _nonce_used(db, n) is False


def test_malformed_address_is_invalid_request(make_token, db):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    a, i = _tokens(make_token, w)
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n, s, a, i, address="not-an-address")
    assert ei.value.status_code == 400


# --------------------------------------------------------------------------- #
# nonce + signature policy
# --------------------------------------------------------------------------- #
def test_invalid_signature_401_nonce_untouched(make_token, db):
    w, other = Account.create(), Account.create()
    nonce, record = auth_svc.issue_nonce(db, w.address)
    bad_sig = Account.sign_message(encode_defunct(text=record.message), other.key).signature.hex()
    a, i = _tokens(make_token, w)
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, nonce, bad_sig, a, i)
    assert ei.value.status_code == 401
    assert _nonce_used(db, nonce) is False


def test_nonce_reused_after_success_401(make_token, db):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    a, i = _tokens(make_token, w)
    _call(db, w, n, s, a, i)
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n, s, a, i)             # replay same nonce
    assert ei.value.status_code == 401


def test_unknown_nonce_401(make_token, db):
    w = Account.create()
    _, s = _issue_and_sign(db, w)
    a, i = _tokens(make_token, w)
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, "never-issued-nonce", s, a, i)
    assert ei.value.status_code == 401


# --------------------------------------------------------------------------- #
# binding conflict state machine (409), environment-scoped
# --------------------------------------------------------------------------- #
def test_same_did_different_wallet_409_consumes_nonce(make_token, db):
    w1, w2 = Account.create(), Account.create()
    n1, s1 = _issue_and_sign(db, w1)
    a1, i1 = _tokens(make_token, w1, did="did:privy:same")
    _call(db, w1, n1, s1, a1, i1)                      # bind same -> w1
    n2, s2 = _issue_and_sign(db, w2)
    a2, i2 = _tokens(make_token, w2, did="did:privy:same")
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w2, n2, s2, a2, i2)
    assert ei.value.status_code == 409
    assert _nonce_used(db, n2) is True                # consumed even on conflict
    ev = db.exec(select(AuditEvent).where(AuditEvent.action == "auth.privy.primary_mismatch")).first()
    assert json.loads(ev.metadata_json)["reason"] == "did_bound_other_wallet"


def test_different_did_same_wallet_409_consumes_nonce(make_token, db):
    w = Account.create()
    n1, s1 = _issue_and_sign(db, w)
    a1, i1 = _tokens(make_token, w, did="did:privy:one")
    _call(db, w, n1, s1, a1, i1)                       # bind w -> one
    n2, s2 = _issue_and_sign(db, w)
    a2, i2 = _tokens(make_token, w, did="did:privy:two")
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n2, s2, a2, i2)
    assert ei.value.status_code == 409
    assert _nonce_used(db, n2) is True
    ev = db.exec(select(AuditEvent).where(AuditEvent.action == "auth.privy.primary_mismatch")).first()
    assert json.loads(ev.metadata_json)["reason"] == "wallet_bound_elsewhere"


def test_both_409_public_response_identical(make_token, db):
    # did_bound_other_wallet
    w1, w2 = Account.create(), Account.create()
    n1, s1 = _issue_and_sign(db, w1)
    a1, i1 = _tokens(make_token, w1, did="did:privy:A")
    _call(db, w1, n1, s1, a1, i1)
    n2, s2 = _issue_and_sign(db, w2)
    a2, i2 = _tokens(make_token, w2, did="did:privy:A")
    with pytest.raises(PrivyExchangeError) as e1:
        _call(db, w2, n2, s2, a2, i2)
    # wallet_bound_elsewhere
    w3 = Account.create()
    n3, s3 = _issue_and_sign(db, w3)
    a3, i3 = _tokens(make_token, w3, did="did:privy:B")
    _call(db, w3, n3, s3, a3, i3)
    n4, s4 = _issue_and_sign(db, w3)
    a4, i4 = _tokens(make_token, w3, did="did:privy:C")
    with pytest.raises(PrivyExchangeError) as e2:
        _call(db, w3, n4, s4, a4, i4)
    assert (e1.value.status_code, e1.value.code, e1.value.message) == \
           (e2.value.status_code, e2.value.code, e2.value.message)


def test_conflict_audit_metadata_has_no_sensitive_identifiers(make_token, db):
    w1, w2 = Account.create(), Account.create()
    n1, s1 = _issue_and_sign(db, w1)
    a1, i1 = _tokens(make_token, w1, did="did:privy:secretdid")
    _call(db, w1, n1, s1, a1, i1)
    n2, s2 = _issue_and_sign(db, w2)
    a2, i2 = _tokens(make_token, w2, did="did:privy:secretdid")
    with pytest.raises(PrivyExchangeError):
        _call(db, w2, n2, s2, a2, i2)
    ev = db.exec(select(AuditEvent).where(AuditEvent.action == "auth.privy.primary_mismatch")).first()
    meta = json.loads(ev.metadata_json)
    assert set(meta.keys()) == {"reason", "environment"}
    assert "did:privy:secretdid" not in ev.metadata_json


def test_nonce_reused_after_conflict_401(make_token, db):
    w1, w2 = Account.create(), Account.create()
    n1, s1 = _issue_and_sign(db, w1)
    a1, i1 = _tokens(make_token, w1, did="did:privy:same")
    _call(db, w1, n1, s1, a1, i1)
    n2, s2 = _issue_and_sign(db, w2)
    a2, i2 = _tokens(make_token, w2, did="did:privy:same")
    with pytest.raises(PrivyExchangeError):
        _call(db, w2, n2, s2, a2, i2)          # 409, consumes n2
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w2, n2, s2, a2, i2)          # replay consumed nonce -> 401
    assert ei.value.status_code == 401


# --------------------------------------------------------------------------- #
# Plan 6A specifics: disabled identity + cross-environment isolation
# --------------------------------------------------------------------------- #
def test_disabled_identity_rejected_401(make_token, db):
    w = Account.create()
    n1, s1 = _issue_and_sign(db, w)
    a1, i1 = _tokens(make_token, w, did="did:privy:dis")
    _call(db, w, n1, s1, a1, i1)               # create binding
    b = _binding(db, "did:privy:dis")
    b.disabled_at = auth_svc._now()            # disable it
    db.add(b)
    db.commit()
    n2, s2 = _issue_and_sign(db, w)
    a2, i2 = _tokens(make_token, w, did="did:privy:dis")
    before_sessions = len(db.exec(select(UserSession)).all())
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n2, s2, a2, i2)
    assert ei.value.status_code == 401
    assert _nonce_used(db, n2) is True                              # crypto valid -> consumed
    assert len(db.exec(select(UserSession)).all()) == before_sessions  # no session minted
    assert "auth.privy.disabled" in _audit_actions(db)


def test_cross_environment_isolation(make_token, db, monkeypatch):
    w = Account.create()
    # bind in the default environment
    n1, s1 = _issue_and_sign(db, w)
    a1, i1 = _tokens(make_token, w, did="did:privy:one")
    _call(db, w, n1, s1, a1, i1)
    dev_env = settings.environment
    # switch environment: same wallet, DIFFERENT did must NOT conflict (isolated).
    monkeypatch.setattr(settings, "environment", "production", raising=False)
    n2, s2 = _issue_and_sign(db, w)
    a2, i2 = _tokens(make_token, w, did="did:privy:two")
    token, _ = _call(db, w, n2, s2, a2, i2)
    assert len(token) > 40
    prod_row = _binding(db, "did:privy:two", env="production")
    assert prod_row is not None and prod_row.primary_wallet_address == w.address.lower()
    # original environment binding is untouched
    dev_row = _binding(db, "did:privy:one", env=dev_env)
    assert dev_row is not None and dev_row.primary_wallet_address == w.address.lower()
    assert len(db.exec(select(PrivyAuthIdentity)).all()) == 2


# --------------------------------------------------------------------------- #
# rollback + secret hygiene
# --------------------------------------------------------------------------- #
def test_unexpected_db_failure_503_nonce_untouched(make_token, db, monkeypatch):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    a, i = _tokens(make_token, w)

    def _boom(*args, **kwargs):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(px, "_insert_binding_non_poisoning", _boom)
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n, s, a, i)
    assert ei.value.status_code == 503
    assert _nonce_used(db, n) is False          # rolled back -> nonce unused/retryable


def test_error_leaks_no_secrets(make_token, db):
    w = Account.create()
    n, s = _issue_and_sign(db, w)
    a, i = _tokens(make_token, w, did="did:privy:secret")
    # force a 401 (wrong linked address) and confirm nothing sensitive is on the exc
    a2, i2 = _tokens(make_token, w, did="did:privy:secret", linked_address="0x" + "b" * 40)
    with pytest.raises(PrivyExchangeError) as ei:
        _call(db, w, n, s, a2, i2)
    blob = f"{ei.value.status_code}{ei.value.code}{ei.value.message}{ei.value.reason}"
    assert "did:privy:secret" not in blob
    assert s not in blob and a2 not in blob and i2 not in blob


# --------------------------------------------------------------------------- #
# route contract
# --------------------------------------------------------------------------- #
@pytest.fixture()
def client(monkeypatch):
    from app import main as app_main

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "privy_auth_enabled", True, raising=False)
    # neutralise the in-process mutation limiter for normal route tests
    monkeypatch.setattr(settings, "mutation_rate_limit_per_minute", 100000, raising=False)
    app_main._mutation_windows.clear()

    def override():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = override
    from fastapi.testclient import TestClient

    c = TestClient(app, raise_server_exceptions=False)
    c.engine = engine
    yield c
    app.dependency_overrides.clear()


def _valid_request(client, make_token, did="did:privy:route"):
    w = Account.create()
    with Session(client.engine) as s:
        nonce, record = auth_svc.issue_nonce(s, w.address)
        sig = Account.sign_message(encode_defunct(text=record.message), w.key).signature.hex()
    access, identity = _tokens(make_token, w, did=did)
    headers = {"Authorization": f"Bearer {access}", "privy-id-token": identity}
    body = {"address": w.address, "nonce": nonce, "signature": sig}
    return headers, body, w


def test_route_flag_off_returns_404(client, make_token, monkeypatch):
    monkeypatch.setattr(settings, "privy_auth_enabled", False, raising=False)
    headers, body, _ = _valid_request(client, make_token)
    r = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert r.status_code == 404


def test_route_happy_path_200_and_me_works(client, make_token):
    headers, body, w = _valid_request(client, make_token)
    r = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    assert r.json()["address"] == w.address.lower()
    # no Privy material leaks into the response
    assert "id_token" not in r.text and "linked_accounts" not in r.text
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200 and me.json()["address"] == w.address.lower()


def test_route_missing_authorization_401(client, make_token):
    _, body, _ = _valid_request(client, make_token)
    r = client.post("/auth/privy/exchange", json=body, headers={"privy-id-token": "x"})
    assert r.status_code == 401 and r.json()["error"] == "AUTHENTICATION_FAILED"


def test_route_malformed_authorization_401(client, make_token):
    headers, body, _ = _valid_request(client, make_token)
    headers["Authorization"] = "Token abc"
    r = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert r.status_code == 401


def test_route_empty_bearer_401(client, make_token):
    headers, body, _ = _valid_request(client, make_token)
    headers["Authorization"] = "Bearer "
    r = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert r.status_code == 401


def test_route_missing_privy_id_token_401(client, make_token):
    headers, body, _ = _valid_request(client, make_token)
    del headers["privy-id-token"]
    r = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert r.status_code == 401


def test_route_malformed_json_400_never_422(client, make_token):
    headers, _, _ = _valid_request(client, make_token)
    r = client.post("/auth/privy/exchange", content="{not json", headers=headers)
    assert r.status_code == 400 and r.json()["error"] == "INVALID_REQUEST"


def test_route_missing_body_fields_400_never_422(client, make_token):
    headers, _, _ = _valid_request(client, make_token)
    r = client.post("/auth/privy/exchange", json={"address": "0x0"}, headers=headers)
    assert r.status_code == 400


def test_route_wrong_type_body_400_never_422(client, make_token):
    headers, _, _ = _valid_request(client, make_token)
    r = client.post("/auth/privy/exchange", json=["a", "b"], headers=headers)
    assert r.status_code == 400


def test_route_409_hides_internal_reason(client, make_token):
    # bind did:X -> w1, then did:X with w2 via the route -> 409, no internal reason
    h1, b1, _ = _valid_request(client, make_token, did="did:privy:R")
    assert client.post("/auth/privy/exchange", json=b1, headers=h1).status_code == 200
    w2 = Account.create()
    with Session(client.engine) as s:
        nonce, record = auth_svc.issue_nonce(s, w2.address)
        sig = Account.sign_message(encode_defunct(text=record.message), w2.key).signature.hex()
    access, identity = _tokens(make_token, w2, did="did:privy:R")
    r = client.post(
        "/auth/privy/exchange",
        json={"address": w2.address, "nonce": nonce, "signature": sig},
        headers={"Authorization": f"Bearer {access}", "privy-id-token": identity},
    )
    assert r.status_code == 409 and r.json()["error"] == "PRIMARY_WALLET_MISMATCH"
    assert "reason" not in r.text and "did_bound" not in r.text


def test_route_503_mapping(client, make_token, monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(px, "_insert_binding_non_poisoning", _boom)
    headers, body, _ = _valid_request(client, make_token)
    r = client.post("/auth/privy/exchange", json=body, headers=headers)
    assert r.status_code == 503 and r.json()["error"] == "AUTH_SERVICE_UNAVAILABLE"


def test_route_all_401_failures_byte_identical(client, make_token):
    # missing id token
    h1, body, _ = _valid_request(client, make_token)
    r_missing = client.post("/auth/privy/exchange", json=body, headers={"Authorization": h1["Authorization"]})
    # bad access token -> service 401
    h2, body2, _ = _valid_request(client, make_token)
    h2["Authorization"] = "Bearer garbage.token"
    r_bad = client.post("/auth/privy/exchange", json=body2, headers=h2)
    assert r_missing.status_code == r_bad.status_code == 401
    assert r_missing.json() == r_bad.json()


def test_legacy_verify_still_works(client):
    w = Account.create()
    with Session(client.engine) as s:
        nonce, record = auth_svc.issue_nonce(s, w.address)
        sig = Account.sign_message(encode_defunct(text=record.message), w.key).signature.hex()
    r = client.post("/auth/verify", json={"address": w.address, "nonce": nonce, "signature": sig})
    assert r.status_code == 200 and r.json()["address"] == w.address.lower()


def test_openapi_has_route_and_both_headers(client):
    spec = client.get("/openapi.json").json()
    op = spec["paths"]["/auth/privy/exchange"]["post"]
    names = {p["name"] for p in op.get("parameters", [])}
    assert "authorization" in names and "privy-id-token" in names
    assert op["requestBody"]["required"] is True


def test_route_rate_limited_429(client, make_token, monkeypatch):
    from app import main as app_main

    app_main._mutation_windows.clear()
    monkeypatch.setattr(settings, "mutation_rate_limit_per_minute", 3, raising=False)
    saw_429 = False
    for _ in range(8):
        headers, body, _ = _valid_request(client, make_token)
        r = client.post("/auth/privy/exchange", json=body, headers=headers)
        if r.status_code == 429:
            saw_429 = True
            break
    app_main._mutation_windows.clear()
    assert saw_429, "expected the global mutation limiter to return 429"
