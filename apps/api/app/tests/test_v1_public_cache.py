"""Task A7: ``Cache-Control`` headers on every public marketplace GET.

Three guarantees, each with its own test:

1. Every GET route registered on ``public_router`` -- enumerated
   programmatically from ``public_router.routes``, never a hardcoded path
   list, so a future public GET without the header fails this test -- sends
   back ``Cache-Control: public, max-age=30, stale-while-revalidate=60`` and
   ``Vary: Accept-Encoding`` on a successful (200) response.
2. An authenticated, non-public route (``GET /auth/me``) never inherits the
   public ``max-age`` cache header -- proving this task's router-level
   dependency on ``public_router`` is scoped to public routes only. (The former
   ``GET /v1/portfolio`` investor read was removed with the paper-balance
   investor runtime.)
3. A public 404 (nonexistent agent id) is *not* cached -- see
   ``app/v1/public_cache.py``'s module docstring for why: the FastAPI
   dependency that sets the header runs before the endpoint raises, but the
   registered ``V1Error`` exception handler builds a fresh ``JSONResponse``
   that never inherits it.
4. The seeded ``/v1/explore/agents`` default page body stays under the 32 KB
   uncompressed payload budget.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app
from app.models import StrategyAgent, UserSession
from app.services.auth import _hash
from app.v1.models import User, Vault
from app.v1.money import q
from app.v1.public_routes import public_router

from app.tests.test_v1_public_explore import (  # noqa: F401
    client as explore_client,
    seeded_marketplace,
)


# Plan 1 archived the paper deposit path; the former ``world`` fixture imported
# from ``test_phase4_deposits`` set the removed ``paper_deposits_enabled`` flag
# and can no longer be collected. This test only needs an authenticated investor
# to read ``GET /v1/portfolio``, so it uses a self-contained fixture here.
_PORTFOLIO_INVESTOR = "0x" + "b2" * 20
_PORTFOLIO_TOKEN = "cache-portfolio-token"


def auth(extra: dict | None = None) -> dict:
    headers = {"Authorization": f"Bearer {_PORTFOLIO_TOKEN}"}
    headers.update(extra or {})
    return headers


FIXED_NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
_counter = count(1)

EXPECTED_CACHE_CONTROL = "public, max-age=30, stale-while-revalidate=60"


# --- one fully-eligible agent, enough for a 200 on every public route ------


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def client(engine):
    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


@pytest.fixture()
def eligible_agent(engine) -> dict:
    """One published/public/not-archived agent + vault + owner user.

    Every public sub-resource list (positions/trades/decisions/versions)
    returns 200 with an empty ``items`` list for an eligible agent that has
    no rows -- so this minimal fixture is enough to get a 200 (and therefore
    a cache header) out of all ten public GET routes without needing to seed
    positions, fills, decisions, or versions.
    """
    n = next(_counter)
    with Session(engine) as session:
        owner_address = "0x" + f"{n:040x}"
        user = User(wallet_address=owner_address, display_name="Cache Test Dev")
        session.add(user)
        session.flush()

        agent = StrategyAgent(
            owner_address=owner_address,
            owner_wallet_address=owner_address,
            owner_user_id=user.id,
            name=f"Cache Agent {n}",
            slug=f"cache-agent-{n}",
            ticker="CACH",
            status="restricted_live",
            visibility="public",
            published_at=FIXED_NOW - timedelta(days=10),
            created_at=FIXED_NOW - timedelta(days=10),
        )
        session.add(agent)
        session.flush()

        vault = Vault(
            agent_id=agent.id,
            name=f"{agent.name} Vault",
            mode="restricted_live",
            status="active",
            capacity=q(Decimal("0")),
            cash_balance=q(Decimal("1000")),
            total_shares=q(Decimal("1000")),
            share_price=q(Decimal("1")),
            high_water_mark=q(Decimal("1")),
            performance_fee_bps=0,
            deposits_enabled=True,
            created_at=FIXED_NOW - timedelta(days=10),
            updated_at=FIXED_NOW,
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        session.commit()

        return {"agent_id": agent.id, "vault_id": vault.id, "developer_id": user.id}


def _public_get_routes():
    """Every GET route object on ``public_router`` (not just their paths)."""
    routes = [r for r in public_router.routes if "GET" in getattr(r, "methods", set())]
    assert routes, "public_router has no GET routes -- fixture is stale"
    return routes


# --- 1. every route in public_router carries the header --------------------


@pytest.mark.parametrize("route", _public_get_routes(), ids=lambda r: r.path)
def test_every_public_route_carries_cache_control(route, client, eligible_agent):
    url = route.path.format(
        agent_id=eligible_agent["agent_id"],
        vault_id=eligible_agent["vault_id"],
        developer_id=eligible_agent["developer_id"],
    )
    response = client.get(url)
    assert response.status_code == 200, f"{url} -> {response.status_code}: {response.text}"
    assert response.headers["cache-control"] == EXPECTED_CACHE_CONTROL
    assert response.headers["vary"] == "Accept-Encoding"


def test_enumeration_covers_every_known_public_path():
    """Guards the enumeration itself against silently shrinking."""
    paths = {route.path for route in _public_get_routes()}
    assert paths == {
        "/v1/explore/agents",
        "/v1/explore/stats",
        "/v1/public/agents/{agent_id}",
        "/v1/public/agents/{agent_id}/positions",
        "/v1/public/agents/{agent_id}/trades",
        "/v1/public/agents/{agent_id}/decisions",
        "/v1/public/agents/{agent_id}/versions",
        "/v1/public/vaults/{vault_id}/performance-series",
        "/v1/developers",
        "/v1/developers/{developer_id}",
    }


# --- 2. an authenticated non-public route is never public-cached ------------


@pytest.fixture()
def portfolio_client(engine):
    """An authenticated wallet with an active session, enough to read the
    authenticated ``GET /auth/me`` route (the former ``GET /v1/portfolio``
    investor read was removed with the paper-balance investor runtime)."""
    with Session(engine) as session:
        session.add(User(wallet_address=_PORTFOLIO_INVESTOR))
        session.add(
            UserSession(
                address=_PORTFOLIO_INVESTOR,
                token_hash=_hash(_PORTFOLIO_TOKEN),
                scopes="account:read,account:trade",
                expires_at=datetime.now(timezone.utc) + timedelta(days=365),
            )
        )
        session.commit()

    def override():
        with Session(engine) as inner:
            yield inner

    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


def test_authenticated_route_is_not_public_cached(portfolio_client):
    """The public cache-control dependency is attached to ``public_router``
    only, so an authenticated non-public route (here ``GET /auth/me``) never
    inherits the public ``max-age`` cache header."""
    response = portfolio_client.get("/auth/me", headers=auth())
    assert response.status_code == 200
    assert response.headers.get("cache-control") != EXPECTED_CACHE_CONTROL


# --- 3. a public 404 is not cached ------------------------------------------


def test_public_agent_404_is_not_cached(client):
    response = client.get("/v1/public/agents/999999")
    assert response.status_code == 404
    assert "cache-control" not in {k.lower() for k in response.headers.keys()}


# --- 4. seeded default explore page stays under the 32 KB payload budget ---


def test_explore_default_page_under_32kb(explore_client, seeded_marketplace):
    response = explore_client.get("/v1/explore/agents")
    assert response.status_code == 200
    assert len(response.content) < 32 * 1024, len(response.content)
