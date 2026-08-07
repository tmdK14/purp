"""Plan 7 Phase 4 — copy-allocation preferences + preview (configuration only).

An allocation is always inactive (`active=False`) and moves no funds. The preview
projects exposure as ``equity * pct / 100`` and always reports honest execution
blockers (including ``SUBMISSION_DISABLED``). Preferences are per-user isolated.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.tests.trading.live._harness import Harness
from app.v1.live.routes_account import router

USER_A = "0xowner"
USER_B = "0xstranger"

_NOT_ACTIVE = "Allocation is configured but not active"

# SOURCE BUG (SQLite only): AllocationPreference's ``ck_allocation_pref_pct_range``
# CHECK (`allocation_pct <= 100`) compares the TEXT-affinity PreciseNumeric value
# against the integer literal 100. SQLite sorts every TEXT value above every
# integer, so the upper bound is unsatisfiable and ALL valid inserts are rejected.
# This works on production PostgreSQL (native NUMERIC) but makes the write path
# untestable on the in-memory SQLite harness. Marked xfail (not a test defect).
_SQLITE_PCT_CHECK_BUG = pytest.mark.xfail(
    reason="ck_allocation_pref_pct_range upper bound is unsatisfiable under "
    "SQLite TEXT affinity (source bug; works on PostgreSQL)",
    strict=False,
    raises=Exception,
)


def _put_body(**over):
    body = {"target_type": "AGENT", "target_id": 7, "allocation_pct": "25"}
    body.update(over)
    return body


def test_put_allocation_is_never_active_and_notes_so():
    h = Harness(router)
    h.seed_user(address=USER_A)
    c = h.client(as_address=USER_A)

    r = c.put("/v1/live/allocations", headers={"Idempotency-Key": "acct-idem-000001"}, json=_put_body())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["active"] is False
    assert body["note"] == _NOT_ACTIVE
    assert body["target_type"] == "AGENT"
    assert body["target_id"] == 7
    assert Decimal(body["allocation_pct"]) == Decimal("25")


@pytest.mark.parametrize("pct", ["-1", "100.5", "1000"])
def test_put_allocation_pct_out_of_range_rejected(pct):
    h = Harness(router)
    h.seed_user(address=USER_A)
    c = h.client(as_address=USER_A)

    r = c.put("/v1/live/allocations", headers={"Idempotency-Key": "acct-idem-000001"}, json=_put_body(allocation_pct=pct))
    assert r.status_code == 422, r.text


def test_list_allocations_returns_only_own():
    h = Harness(router)
    h.seed_user(address=USER_A)
    h.seed_user(address=USER_B)

    ca = h.client(as_address=USER_A)
    cb = h.client(as_address=USER_B)

    ca.put("/v1/live/allocations", headers={"Idempotency-Key": "acct-idem-000001"}, json=_put_body(target_id=1, allocation_pct="10"))
    cb.put("/v1/live/allocations", headers={"Idempotency-Key": "acct-idem-000001"}, json=_put_body(target_id=2, allocation_pct="20"))

    a_list = ca.get("/v1/live/allocations").json()["allocations"]
    b_list = cb.get("/v1/live/allocations").json()["allocations"]

    assert [x["target_id"] for x in a_list] == [1]
    assert [x["target_id"] for x in b_list] == [2]
    assert all(x["active"] is False for x in a_list + b_list)


def test_preview_projects_exposure_with_blockers_and_inactive():
    h = Harness(router)
    h.seed_user(address=USER_A)
    c = h.client(as_address=USER_A)

    r = c.get(
        "/v1/live/allocations/preview",
        params={
            "target_type": "AGENT", "target_id": 7,
            "allocation_pct": "10", "reference_equity_usd": "2000",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    # 2000 * 10 / 100 = 200.
    assert Decimal(body["projected_exposure_usd"]) == Decimal("200")
    assert Decimal(body["reference_equity_usd"]) == Decimal("2000")
    assert body["active"] is False
    assert "SUBMISSION_DISABLED" in body["blockers"]
    assert body["note"] == _NOT_ACTIVE


def test_preview_default_reference_equity_is_1000():
    h = Harness(router)
    h.seed_user(address=USER_A)
    c = h.client(as_address=USER_A)

    r = c.get(
        "/v1/live/allocations/preview",
        params={"target_type": "VAULT", "target_id": 3, "allocation_pct": "50"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    # default equity 1000 * 50 / 100 = 500.
    assert Decimal(body["reference_equity_usd"]) == Decimal("1000")
    assert Decimal(body["projected_exposure_usd"]) == Decimal("500")
