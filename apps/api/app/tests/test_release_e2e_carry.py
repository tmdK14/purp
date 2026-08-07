"""Phase 6 WS7 developer-E2E "release carry": pause / resume / risk-rejection.

The Phase-5 ``scripts/verify_live_sdk.py`` already proves create, key issuance,
connect, readiness, decision, and idempotency end to end. It does **not** cover
three developer-facing surfaces the release carry depends on:

  * owner **pause** of a running agent blocking a live runtime call;
  * owner **resume** restoring it; and
  * a **risk-rejected** trade intent returning a structured, machine-readable
    rejection.

This module drives exactly those three surfaces against a local FastAPI
``TestClient`` on an in-memory SQLite database. No network, no live flag, no
temp files -- deterministic and self-contained.

Seeding mirrors ``tests/test_phase3_trade_intents.py::_seed`` (the full risk
stack: vault + risk limits + venue + market + snapshot) rather than the minimal
``tests/test_v1_forbidden_capabilities.py`` seed, because step 7 needs a real
risk context to reach a ``RISK_REJECTED`` decision instead of an
infrastructure error. The runtime credential and the ``runtime_headers`` helper
follow the forbidden-capabilities pattern; the owner wallet session follows
``tests/test_v2_lifecycle.py`` (a seeded ``UserSession`` row + Bearer token),
so pause/resume are driven through the **real HTTP endpoints** as the owner.

Status-code note (important, not a bug): the task brief anticipated a **423**
for a paused runtime call. The current implementation has no 423 anywhere; the
pause gate (``runtime_auth._assert_deployment_available`` via
``require_runtime_scope`` / ``require_unpaused_deployment``, and
``runtime_routes.require_runtime_context_principal``) raises
``V1Error(409, DEPLOYMENT_UNAVAILABLE, "Runtime authority is paused by the
owner")``. Per "read the actual code for the exact code / never fake an
assertion", this test asserts the real **409 DEPLOYMENT_UNAVAILABLE** with the
"paused" signal in the message.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import (
    AgentDeployment,
    Market,
    MarketSnapshot,
    StrategyAgent,
    UserSession,
    Venue,
)
from app.services import queries
from app.services.auth import _hash
from app.v1.credentials import CANONICAL_RUNTIME_SCOPES, generate_agent_key
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    User,
    Vault,
    VaultRiskLimits,
)


OWNER = "0x" + "e" * 40
OWNER_TOKEN = "release-e2e-carry-owner-token"
MARKET = "BTC-PERP"


def runtime_headers(credential: str, *, idempotency_key: str | None = None) -> dict[str, str]:
    """Bearer runtime credential + the four mandatory version headers.

    An ``Idempotency-Key`` is added only for write endpoints that require it
    (e.g. trade-intents); the read paths used for the pause gate do not.
    """
    headers = {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "3.0",
        "X-Purp-SDK-Version": "0.3.0",
        "X-Purp-Runtime-Version": "release-e2e-carry/1.0",
        "X-Purp-Agent-Version": "1",
    }
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def owner_headers(idempotency_key: str) -> dict[str, str]:
    """Owner wallet-session Bearer + idempotency key for owner mutations."""
    return {"Authorization": f"Bearer {OWNER_TOKEN}", "Idempotency-Key": idempotency_key}


def _intent(**overrides) -> dict:
    payload = {
        "client_intent_id": "carry-ci-1",
        "market": MARKET,
        "action": "open",
        "side": "long",
        "notional_usd": "100",
        "reason": "release carry risk-rejection probe",
    }
    return payload | overrides


def _seed(engine) -> dict:
    """Seed one owner's full agent + version + vault + risk limits + deployment
    + market data + runtime credential, plus the owner's wallet session.

    ``max_order_notional`` is set below the intent notional so step 7's live
    intent is deterministically risk-rejected (``MAX_ORDER_EXCEEDED``).
    """
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        user = User(wallet_address=OWNER)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Release Carry Cat",
            slug="release-carry-cat",
            status="restricted_live",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="3.0",
            activated_at=now,
        )
        vault = Vault(
            agent_id=agent.id,
            name="Release Carry Vault",
            base_asset="USDC",
            mode="restricted_live",
            status="active",
            net_asset_value=Decimal("100000"),
            cash_balance=Decimal("100000"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        limits = VaultRiskLimits(
            vault_id=vault.id,
            max_leverage=Decimal("10"),
            # Deliberately below the 100-notional intent so risk rejects it.
            max_order_notional=Decimal("50"),
            allowed_markets=[MARKET],
            allowed_order_types=["market", "limit"],
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash="release-carry-spec",
            owner_address=OWNER,
            idempotency_key="release-carry-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        venue = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        session.add_all([agent, limits, deployment, venue])
        session.flush()
        market = Market(
            venue_id=venue.id,
            symbol=MARKET,
            base_asset="BTC",
            quote_asset="USDC",
            market_type="perp",
        )
        session.add(market)
        session.flush()
        session.add(
            MarketSnapshot(
                market_id=market.id,
                timestamp=now - timedelta(seconds=5),
                mark_price=100.0,
                volume_24h=100_000_000.0,
            )
        )
        # Owner wallet session so pause/resume run through the real HTTP
        # endpoints authenticated as the owner (mirrors test_v2_lifecycle).
        session.add(
            UserSession(
                address=OWNER,
                token_hash=_hash(OWNER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=now + timedelta(hours=1),
            )
        )
        session.commit()

        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=sorted(CANONICAL_RUNTIME_SCOPES),
            environment="restricted_live",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        session.refresh(credential)
        return {
            "agent_id": agent.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
            "credential": generated.plaintext,
        }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "release-carry-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 21)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})

    seeded = _seed(engine)

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    yield value
    value.close()
    app.dependency_overrides.clear()


def _positions(client, credential):
    """The one pause-gated runtime read reused across steps 2/4/6.

    ``GET /v1/runtime/positions`` is guarded by ``require_runtime_scope(
    "positions:read")`` -> ``_assert_deployment_available`` (not pause-exempt),
    so it is a faithful "same runtime call" that succeeds while active and is
    blocked while paused. Heartbeat is deliberately *not* used for this: it is
    the one pause-exempt runtime write, so it would never block.
    """
    return client.get("/v1/runtime/positions", headers=runtime_headers(credential))


def test_release_carry_pause_resume_and_risk_rejection(client):
    seeded = client.seeded
    credential = seeded["credential"]
    agent_id = seeded["agent_id"]

    # 1 + 2. A live runtime call succeeds while the agent is active.
    active = _positions(client, credential)
    assert active.status_code == 200, active.text
    assert active.json() == []  # no open positions seeded

    # 3. Owner pauses the agent via the real HTTP endpoint (owner wallet auth).
    paused = client.post(
        f"/v1/agents/{agent_id}/pause", headers=owner_headers("carry-pause-1")
    )
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "paused"

    # 4. The SAME runtime call is now blocked. The brief anticipated 423; the
    # implementation raises 409 DEPLOYMENT_UNAVAILABLE with the paused signal.
    blocked = _positions(client, credential)
    assert blocked.status_code == 409, blocked.text
    body = blocked.json()
    assert body["code"] == "DEPLOYMENT_UNAVAILABLE"
    assert "paused" in body["message"].lower()

    # 5. Owner resumes via the real HTTP endpoint.
    resumed = client.post(
        f"/v1/agents/{agent_id}/resume", headers=owner_headers("carry-resume-1")
    )
    assert resumed.status_code == 200, resumed.text
    # resume returns the next lifecycle state (non-terminal, runtime-usable).
    assert resumed.json()["status"] == "starting"

    # 6. The runtime call succeeds again.
    reactivated = _positions(client, credential)
    assert reactivated.status_code == 200, reactivated.text
    assert reactivated.json() == []

    # Bring the resumed deployment to its steady ``running`` state so the intent
    # reaches the trade-intent endpoint proper rather than short-circuiting on
    # lifecycle state.
    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, seeded["deployment_id"])
        deployment.status = "running"
        session.add(deployment)
        session.commit()

    # 7. Live-trading Plan 1: forward simulation was removed and no live adapter
    # is enabled, so a risk-increasing (open) trade intent is refused with a
    # structured ``EXECUTION_DISABLED`` before the risk engine or any persistence
    # runs. (Under the pre-Plan-1 design this was a MAX_ORDER_EXCEEDED risk
    # rejection; the developer-facing surface the carry depends on is now the
    # execution-disabled refusal, which fires regardless of the risk limits.)
    refused = client.post(
        "/v1/runtime/trade-intents",
        headers=runtime_headers(credential, idempotency_key="carry-risk-reject-1"),
        json=_intent(notional_usd="100"),
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "EXECUTION_DISABLED"

    # Nothing durable is written by the refusal: no intent, no decision, no order.
    from app.v1.models import Order, RiskDecision, TradeIntent

    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []
        assert session.exec(select(RiskDecision)).all() == []
        assert session.exec(select(Order)).all() == []
