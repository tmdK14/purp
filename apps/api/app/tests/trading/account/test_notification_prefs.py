"""Plan 7 Phase 4 — per-category notification preferences (config only).

Defaults are opt-in for all five categories; a PUT persists a single category's
enabled flag; preferences are isolated per user AND per environment; an invalid
category is rejected by request validation.
"""
from __future__ import annotations

import pytest

from app.tests.trading.live._harness import Harness
from app.v1.live.routes_account import router

USER_A = "0xowner"
USER_B = "0xstranger"

_CATEGORIES = {"SYSTEM", "RISK", "STRATEGY", "RECONCILIATION", "ACCOUNT_FUNDING"}


def test_defaults_all_categories_enabled():
    h = Harness(router)
    h.seed_user(address=USER_A)
    c = h.client(as_address=USER_A)

    body = c.get("/v1/live/notification-preferences").json()
    prefs = {p["category"]: p["enabled"] for p in body["preferences"]}
    assert set(prefs) == _CATEGORIES
    assert all(v is True for v in prefs.values())
    assert body["environment"] == "mainnet"


def test_put_disables_single_category_and_persists():
    h = Harness(router)
    h.seed_user(address=USER_A)
    c = h.client(as_address=USER_A)

    r = c.put("/v1/live/notification-preferences", headers={"Idempotency-Key": "acct-idem-000001"},
              json={"category": "RISK", "enabled": False})
    assert r.status_code == 200, r.text
    after = {p["category"]: p["enabled"] for p in r.json()["preferences"]}
    assert after["RISK"] is False
    # Every other category stays enabled.
    assert all(after[cat] is True for cat in _CATEGORIES - {"RISK"})

    # Persisted across a fresh GET.
    reread = {p["category"]: p["enabled"]
              for p in c.get("/v1/live/notification-preferences").json()["preferences"]}
    assert reread["RISK"] is False


def test_isolation_per_user():
    h = Harness(router)
    h.seed_user(address=USER_A)
    h.seed_user(address=USER_B)

    h.client(as_address=USER_A).put("/v1/live/notification-preferences", headers={"Idempotency-Key": "acct-idem-000001"},
        json={"category": "STRATEGY", "enabled": False},
    )
    b_prefs = {p["category"]: p["enabled"]
               for p in h.client(as_address=USER_B)
               .get("/v1/live/notification-preferences").json()["preferences"]}
    # User B is unaffected by user A's change.
    assert b_prefs["STRATEGY"] is True


def test_isolation_per_environment():
    h = Harness(router)
    h.seed_user(address=USER_A)
    c = h.client(as_address=USER_A)

    c.put("/v1/live/notification-preferences", headers={"Idempotency-Key": "acct-idem-000001"},
          params={"environment": "mainnet"},
          json={"category": "SYSTEM", "enabled": False})

    testnet = {p["category"]: p["enabled"]
               for p in c.get("/v1/live/notification-preferences",
                              params={"environment": "testnet"}).json()["preferences"]}
    # The testnet environment keeps its default.
    assert testnet["SYSTEM"] is True


def test_invalid_category_rejected():
    h = Harness(router)
    h.seed_user(address=USER_A)
    c = h.client(as_address=USER_A)

    r = c.put("/v1/live/notification-preferences", headers={"Idempotency-Key": "acct-idem-000001"},
              json={"category": "NOT_A_CATEGORY", "enabled": True})
    assert r.status_code == 422, r.text
