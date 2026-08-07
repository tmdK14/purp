"""HTTP tests for the non-submitting trade-proposal surface (Plan 7, Phase 3A).

Exercises create/idempotency/duplicate, approve/reject/cancel, list/get/preview/
history, ownership authorization, and the submission-disabled guarantees over the
real FastAPI router with authz resolved through the ownership bindings.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes_live_execution import provide_market_meta_resolver
from app.database import get_session
from app.services.auth import Principal, require_wallet_principal
from app.v1.live import routes_proposals
from app.venues.lighter.types import MarketMeta
from app.tests.trading.live._harness import Harness

_META = MarketMeta(
    market_id=2, symbol="ETH", status="active", size_decimals=3, price_decimals=2,
    min_base_amount=Decimal("0.001"), min_quote_amount=Decimal("1"),
    taker_fee=Decimal("0.0005"), maker_fee=Decimal("0.0002"),
)


def _client(h: Harness, *, as_address: str) -> TestClient:
    app = FastAPI()
    app.include_router(h.router)

    def _session_override():
        yield h.session

    def _principal_override():
        return Principal(address=as_address.lower(), scopes=frozenset({"*"}), session_id=1)

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[require_wallet_principal] = _principal_override
    app.dependency_overrides[provide_market_meta_resolver] = lambda: (lambda mid, sym: _META)
    return TestClient(app, raise_server_exceptions=True)


def _body(**over) -> dict:
    b = {
        "market_id": 2, "market": "ETH", "side": "buy", "order_type": "LIMIT",
        "time_in_force": "GOOD_TILL_TIME", "reduce_only": False,
        "quantity": "1.5", "price": "100", "rationale": "signal fired",
        "confidence": "0.8", "strategy_version_id": 1, "strategy_run_id": "run1",
        "approval_mode": "MANUAL",
    }
    b.update(over)
    return b


def _fresh():
    h = Harness(routes_proposals.router)
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", state="DRAFT", subaccount_index=7)
    return h, aid


def _create(c: TestClient, aid: int, *, key: str, body: dict | None = None):
    return c.post(
        f"/v1/live/agents/{aid}/proposals",
        json=body or _body(),
        headers={"Idempotency-Key": key},
    )


def test_create_returns_deterministic_prepared_proposal():
    h, aid = _fresh()
    c = _client(h, as_address="0xowner")
    r = _create(c, aid, key="idem-key-00000001")
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["created"] is True
    p = data["proposal"]
    assert p["state"] == "PROPOSED"
    assert p["submission_disabled"] is True
    assert p["proposal_id"].startswith("prop_")
    assert p["client_order_id"].startswith("p7-m-")
    assert p["market"] == "ETH"


def test_create_is_idempotent_on_same_key_same_payload():
    h, aid = _fresh()
    c = _client(h, as_address="0xowner")
    r1 = _create(c, aid, key="idem-key-00000002")
    r2 = _create(c, aid, key="idem-key-00000002")
    assert r1.json()["proposal"]["proposal_id"] == r2.json()["proposal"]["proposal_id"]


def test_create_same_key_different_payload_conflicts():
    h, aid = _fresh()
    c = _client(h, as_address="0xowner")
    _create(c, aid, key="idem-key-00000003")
    r = _create(c, aid, key="idem-key-00000003", body=_body(quantity="2.0"))
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_create_different_key_same_logical_proposal_is_duplicate():
    h, aid = _fresh()
    c = _client(h, as_address="0xowner")
    _create(c, aid, key="idem-key-00000004")
    r = _create(c, aid, key="idem-key-00000005")
    body = r.json()
    assert body["created"] is False
    assert body["duplicate_reason"] in ("PROPOSAL_DUPLICATE", "CLIENT_ORDER_ID_DUPLICATE")


def test_approve_reject_cancel_flow_and_history():
    h, aid = _fresh()
    c = _client(h, as_address="0xowner")
    pid = _create(c, aid, key="idem-key-00000006").json()["proposal"]["proposal_id"]

    r = c.post(f"/v1/live/agents/{aid}/proposals/{pid}/approve",
               json={}, headers={"Idempotency-Key": "idem-appr-0000001"})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "APPROVED"

    # cancel an APPROVED (prepared-but-not-submitted) proposal
    r = c.post(f"/v1/live/agents/{aid}/proposals/{pid}/cancel",
               json={}, headers={"Idempotency-Key": "idem-canc-0000001"})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "CANCELLED"

    hist = c.get(f"/v1/live/agents/{aid}/proposals/{pid}/history").json()
    states = [t["new_state"] for t in hist["items"]]
    assert states == ["PROPOSED", "APPROVED", "CANCELLED"]
    # audit sanitation: only a fingerprint, never a raw idempotency key
    for t in hist["items"]:
        assert "idem-" not in (t.get("idempotency_key_fingerprint") or "")


def test_reject_from_proposed():
    h, aid = _fresh()
    c = _client(h, as_address="0xowner")
    pid = _create(c, aid, key="idem-key-00000007").json()["proposal"]["proposal_id"]
    r = c.post(f"/v1/live/agents/{aid}/proposals/{pid}/reject",
               json={"reason": "no"}, headers={"Idempotency-Key": "idem-rej-00000001"})
    assert r.status_code == 200 and r.json()["state"] == "REJECTED"


def test_preview_shows_submission_disabled():
    h, aid = _fresh()
    c = _client(h, as_address="0xowner")
    pid = _create(c, aid, key="idem-key-00000008").json()["proposal"]["proposal_id"]
    r = c.get(f"/v1/live/agents/{aid}/proposals/{pid}/preview")
    assert r.status_code == 200
    prev = r.json()
    assert prev["submission_disabled"] is True
    assert prev["symbol"] == "ETH"


def test_list_pagination_and_exclude_expired():
    h, aid = _fresh()
    c = _client(h, as_address="0xowner")
    # two distinct proposals (different run ids)
    _create(c, aid, key="idem-key-00000009", body=_body(strategy_run_id="rA"))
    _create(c, aid, key="idem-key-00000010", body=_body(strategy_run_id="rB"))
    lst = c.get(f"/v1/live/agents/{aid}/proposals?limit=1&offset=0").json()
    assert lst["total"] == 2 and len(lst["items"]) == 1 and lst["limit"] == 1

    # an expired proposal is excluded by default, visible with include_expired
    exp = _create(c, aid, key="idem-key-00000011",
                  body=_body(strategy_run_id="rC", ttl_seconds=None,
                             expires_at="2000-01-01T00:00:00+00:00"))
    pid = exp.json()["proposal"]["proposal_id"]
    # approving an expired proposal transitions it to EXPIRED and is rejected
    r = c.post(f"/v1/live/agents/{aid}/proposals/{pid}/approve",
               json={}, headers={"Idempotency-Key": "idem-appr-0000002"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROPOSAL_EXPIRED"
    default = c.get(f"/v1/live/agents/{aid}/proposals?limit=50").json()
    assert all(i["state"] != "EXPIRED" for i in default["items"])
    withexp = c.get(f"/v1/live/agents/{aid}/proposals?limit=50&include_expired=true").json()
    assert any(i["state"] == "EXPIRED" for i in withexp["items"])


def test_get_missing_proposal_is_404():
    h, aid = _fresh()
    c = _client(h, as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/proposals/prop_does_not_exist")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "PROPOSAL_NOT_FOUND"


def test_ownership_denied_for_other_user():
    h, aid = _fresh()
    owner = _client(h, as_address="0xowner")
    pid = _create(owner, aid, key="idem-key-00000012").json()["proposal"]["proposal_id"]
    h.seed_user(address="0xstranger")
    stranger = _client(h, as_address="0xstranger")
    r = stranger.get(f"/v1/live/agents/{aid}/proposals/{pid}")
    assert r.status_code in (403, 404)
    assert r.json()["detail"]["code"] in ("AGENT_ACCESS_DENIED", "AGENT_NOT_FOUND")


def test_no_direct_state_set_route_exists():
    # There is no generic PATCH/PUT lifecycle endpoint.
    paths = {r.path for r in routes_proposals.router.routes}
    assert not any("state" in p for p in paths)
    methods = set()
    for r in routes_proposals.router.routes:
        methods |= set(getattr(r, "methods", set()) or set())
    assert "PUT" not in methods and "PATCH" not in methods
