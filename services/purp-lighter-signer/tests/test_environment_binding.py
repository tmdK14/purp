"""Environment-binding contract tests (testnet OR mainnet, fail-closed).

The isolated Lighter signer is bound to EXACTLY ONE environment via
``PURP_LIGHTER_ENVIRONMENT`` (default ``testnet``). A ``mainnet`` binding is inert
until additionally armed with ``PURP_LIGHTER_MAINNET_ENABLED=true``. These tests
prove gate (2) is now an environment BINDING check and that every fail-closed
guarantee stays intact:

  * a testnet-bound signer still rejects mainnet (403) — unchanged from today;
  * a mainnet-bound + armed signer accepts environment="mainnet" THROUGH gate 2,
    then still enforces the later fail-closed gates (503 while facts unverified);
  * a mainnet-bound + armed signer rejects a testnet request (403);
  * an UNARMED mainnet binding refuses EVERY order request (503) and never falls
    back to testnet endpoints; readiness reports the sanitized unarmed reason;
  * an INVALID binding likewise refuses everything and resolves no live profile;
  * the profile helper returns the mainnet tuple when bound + armed.

Fully offline: nothing here touches a network or a real venue. Later gates depend
only on env (facts verified / submission enabled / api key), so these tests do not
require the native signer and run in any environment.
"""
import os
import sys
import time
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

from fastapi.testclient import TestClient  # noqa: E402
import app.main as signer_main  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)
TOK = {"x-internal-token": "test-token"}
_n = [0]


def _key():
    _n[0] += 1
    return f"env-bind-{_n[0]}-{time.time_ns()}"


def _order(operation="create_order", environment="testnet", expires_in_ms=60_000,
           fencing_token=1, idempotency_key=None):
    return {
        "operation": operation, "environment": environment, "agent_id": 1,
        "lighter_account_index": 10, "api_key_index": 0, "market_id": 1, "payload": {},
        "request_id": "r1", "idempotency_key": idempotency_key or _key(),
        "fencing_token": fencing_token, "expires_at_ms": int(time.time() * 1000) + expires_in_ms,
    }


@pytest.fixture(autouse=True)
def _clean_binding_env(monkeypatch):
    """Each test starts from a bare, deterministic binding (default testnet)."""
    monkeypatch.delenv("PURP_LIGHTER_ENVIRONMENT", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_MAINNET_ENABLED", raising=False)
    # These tests exercise gate (2) only; keep the signer fail-closed downstream.
    monkeypatch.delenv("PURP_LIGHTER_VENUE_FACTS_VERIFIED", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_SUBMISSION_ENABLED", raising=False)
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_FENCED_MARKET_INDEX", raising=False)
    yield


# --------------------------------------------------------------------------- #
# Testnet binding (default): mainnet is still rejected 403 — unchanged behavior.
# --------------------------------------------------------------------------- #
def test_testnet_bound_rejects_mainnet_unchanged():
    resp = c.post("/v1/order", json=_order(environment="mainnet"), headers=TOK)
    assert resp.status_code == 403


def test_testnet_bound_accepts_testnet_through_gate2():
    # Passes gate (2) then fails closed later (facts unverified) -> 503 UNVERIFIED.
    resp = c.post("/v1/order", json=_order(environment="testnet"), headers=TOK)
    assert resp.status_code == 503
    assert "UNVERIFIED" in resp.json()["detail"]


# --------------------------------------------------------------------------- #
# Mainnet binding + armed: environment="mainnet" clears gate (2), later gates hold.
# --------------------------------------------------------------------------- #
def test_mainnet_bound_armed_accepts_mainnet_through_gate2(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_ENVIRONMENT", "mainnet")
    monkeypatch.setenv("PURP_LIGHTER_MAINNET_ENABLED", "true")
    resp = c.post("/v1/order", json=_order(environment="mainnet"), headers=TOK)
    # NOT a 403 environment rejection: gate (2) passed. Still fails closed at the
    # armed/venue-facts gate (facts unverified) -> 503 with the UNVERIFIED reason.
    assert resp.status_code == 503
    assert "UNVERIFIED" in resp.json()["detail"]


def test_mainnet_bound_armed_rejects_testnet(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_ENVIRONMENT", "mainnet")
    monkeypatch.setenv("PURP_LIGHTER_MAINNET_ENABLED", "true")
    resp = c.post("/v1/order", json=_order(environment="testnet"), headers=TOK)
    assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# Unarmed mainnet binding: refuses EVERY request (503), never a testnet fallback.
# --------------------------------------------------------------------------- #
def test_unarmed_mainnet_binding_refuses_everything(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_ENVIRONMENT", "mainnet")
    # PURP_LIGHTER_MAINNET_ENABLED deliberately unset -> binding not usable.
    for env in ("mainnet", "testnet"):
        resp = c.post("/v1/order", json=_order(environment=env), headers=TOK)
        assert resp.status_code == 503, f"env={env!r} was not refused"
        assert resp.json()["detail"] == "LIGHTER_ENVIRONMENT_BINDING_UNARMED"


def test_unarmed_mainnet_false_flag_still_refuses(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_ENVIRONMENT", "mainnet")
    monkeypatch.setenv("PURP_LIGHTER_MAINNET_ENABLED", "false")
    resp = c.post("/v1/order", json=_order(environment="mainnet"), headers=TOK)
    assert resp.status_code == 503
    assert resp.json()["detail"] == "LIGHTER_ENVIRONMENT_BINDING_UNARMED"


def test_unarmed_mainnet_readiness_reason(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_ENVIRONMENT", "mainnet")
    monkeypatch.setenv("PURP_LIGHTER_VENUE_FACTS_VERIFIED", "true")
    monkeypatch.setenv("PURP_LIGHTER_SUBMISSION_ENABLED", "true")
    # Even with facts + submission on, an unarmed mainnet binding is NOT ready.
    j = c.get("/readiness").json()
    assert j["ready"] is False
    assert j["reason"] == "LIGHTER_ENVIRONMENT_BINDING_UNARMED"


# --------------------------------------------------------------------------- #
# Invalid binding: fails closed exactly like an unarmed mainnet binding.
# --------------------------------------------------------------------------- #
def test_invalid_environment_binding_refuses(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_ENVIRONMENT", "prod")
    resp = c.post("/v1/order", json=_order(environment="prod"), headers=TOK)
    assert resp.status_code == 503
    assert resp.json()["detail"] == "LIGHTER_ENVIRONMENT_BINDING_UNARMED"
    # An invalid binding resolves NO live profile.
    signer_main._endpoint_binding.cache_clear()
    assert signer_main._environment_profile() == (None, None)
    signer_main._endpoint_binding.cache_clear()


# --------------------------------------------------------------------------- #
# Profile helper: the SINGLE source of truth returns the verified mainnet tuple
# when bound + armed. The official endpoint-profiles module is stubbed so the test
# is deterministic regardless of whether the full native SDK is installed.
# --------------------------------------------------------------------------- #
def test_profile_helper_returns_mainnet_tuple_when_bound_and_armed(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_ENVIRONMENT", "mainnet")
    monkeypatch.setenv("PURP_LIGHTER_MAINNET_ENABLED", "true")

    stub = types.ModuleType("lighter.endpoint_profiles")
    stub.ROBINHOOD_TESTNET = types.SimpleNamespace(
        api_url="https://api.rh-testnet.lighter.xyz", chain_id=300
    )
    stub.ROBINHOOD_MAINNET = types.SimpleNamespace(
        api_url="https://api.rh.lighter.xyz", chain_id=466324
    )
    monkeypatch.setitem(sys.modules, "lighter.endpoint_profiles", stub)

    signer_main._endpoint_binding.cache_clear()
    try:
        assert signer_main._environment_profile() == ("robinhood_mainnet", 466324)
        # The full binding also surfaces the verified mainnet api_url + chain id.
        name, chain_id, api_url = signer_main._endpoint_binding("mainnet")
        assert (name, chain_id, api_url) == (
            "robinhood_mainnet", 466324, "https://api.rh.lighter.xyz"
        )
    finally:
        signer_main._endpoint_binding.cache_clear()


def test_profile_helper_returns_testnet_tuple_by_default(monkeypatch):
    stub = types.ModuleType("lighter.endpoint_profiles")
    stub.ROBINHOOD_TESTNET = types.SimpleNamespace(
        api_url="https://api.rh-testnet.lighter.xyz", chain_id=300
    )
    stub.ROBINHOOD_MAINNET = types.SimpleNamespace(
        api_url="https://api.rh.lighter.xyz", chain_id=466324
    )
    monkeypatch.setitem(sys.modules, "lighter.endpoint_profiles", stub)

    signer_main._endpoint_binding.cache_clear()
    try:
        assert signer_main._environment_profile() == ("robinhood_testnet", 300)
    finally:
        signer_main._endpoint_binding.cache_clear()
