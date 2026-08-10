"""HTTP tests for the runtime -> proposal bridge (Plan 7).

Exercises an external agent *runtime* (credential auth, not a wallet session)
driving the non-submitting proposal lifecycle over the real FastAPI ``app``:
create + authoritative risk + prepared preview, idempotency, cross-agent
isolation, unprovisioned / paused / scope failures, and the execution-unreachable
invariant.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.venues.lighter.market_meta_provider import (
    provide_runtime_market_meta_resolver,
)
from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, StrategyAgent, Venue
from app.trading.models.live_agent import LiveAgent
from app.trading.models.proposals import TradeProposal
from app.trading.models.risk import RiskDecision
from app.v1.credentials import generate_agent_key
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    User,
    V1AgentDecision,
    Vault,
    VaultRiskLimits,
)
from app.venues.lighter.types import MarketMeta

PROPOSE_SCOPES = ["decision:write", "logs:write", "trade:propose", "risk:read"]

_META = MarketMeta(
    market_id=1,
    symbol="BTC-PERP",
    status="active",
    size_decimals=3,
    price_decimals=2,
    min_base_amount=Decimal("0.001"),
    min_quote_amount=Decimal("1"),
    taker_fee=Decimal("0.0005"),
    maker_fee=Decimal("0.0002"),
)


def _headers(credential: str, key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "3.0",
        "X-Purp-SDK-Version": "0.3.0",
        "X-Purp-Runtime-Version": "runtime-proposals-test/1.0",
        "X-Purp-Agent-Version": "1",
        "Idempotency-Key": key,
    }


def _body(**over) -> dict:
    b = {
        "market_id": 1,
        "market": "BTC-PERP",
        "side": "buy",
        "order_type": "LIMIT",
        "time_in_force": "GOOD_TILL_TIME",
        "reduce_only": False,
        "quantity": "1.5",
        "price": "100",
        "rationale": "signal fired",
        "confidence": "0.8",
    }
    b.update(over)
    return b


@dataclass
class Seeded:
    agent_id: int
    deployment_id: int
    credential: str
    headers: object


def _seed_runtime_agent(
    session: Session,
    *,
    owner: str,
    scopes: list[str],
    with_live_agent: bool,
    subaccount: int,
    environment: str = "mainnet",
    status: str = "running",
    allowed_markets: list[str] | None = None,
) -> Seeded:
    now = datetime.now(timezone.utc)
    user = User(wallet_address=owner)
    session.add(user)
    session.flush()
    agent = StrategyAgent(
        owner_address=owner,
        owner_wallet_address=owner,
        owner_user_id=user.id,
        name=f"Agent {owner}",
        slug=f"agent-{owner}",
        status="restricted_live",
    )
    session.add(agent)
    session.flush()
    # Every production agent has a Vault + VaultRiskLimits (created atomically by
    # the aggregate). The vault allow-list is the fail-closed source of truth for
    # market eligibility; default it to the proposed market so positive tests can
    # create proposals, and pass [] / a different market to exercise deny-all.
    vault = Vault(agent_id=agent.id, name=f"vault-{owner}")
    session.add(vault)
    session.flush()
    session.add(
        VaultRiskLimits(
            vault_id=vault.id,
            allowed_markets=(["BTC-PERP"] if allowed_markets is None else allowed_markets),
        )
    )
    session.flush()
    version = AgentVersion(
        agent_id=agent.id,
        version_number=1,
        runtime_protocol_version="3.0",
        activated_at=now,
    )
    session.add(version)
    session.flush()
    agent.current_version_id = version.id
    deployment = AgentDeployment(
        agent_id=agent.id,
        route_version_id=None,
        agent_version_id=version.id,
        spec_hash=f"spec-{owner}",
        owner_address=owner,
        idempotency_key=f"deployment-{owner}",
        mode="restricted_live",
        environment="restricted_live",
        status=status,
    )
    session.add(deployment)
    session.flush()
    if with_live_agent:
        session.add(
            LiveAgent(
                agent_id=agent.id,
                environment=environment,
                state="DRAFT",
                venue_account_index=subaccount,
            )
        )
        session.flush()
    generated = generate_agent_key("paper", settings.pepper_registry)
    credential = AgentApiKey(
        agent_id=agent.id,
        deployment_id=deployment.id,
        key_prefix=generated.prefix,
        key_hash=generated.digest,
        scopes=scopes,
        environment="restricted_live",
        digest_algorithm=generated.digest_algorithm,
        pepper_version=generated.pepper_version,
        credential_schema_version=generated.credential_schema_version,
        legacy_scope_version=1,
    )
    session.add(credential)
    session.flush()
    return Seeded(
        agent_id=agent.id,
        deployment_id=deployment.id,
        credential=generated.plaintext,
        headers=lambda key, cred=generated.plaintext: _headers(cred, key),
    )


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "runtime-proposals-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 8)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")

    with Session(engine) as session:
        session.add(Venue(name="Lighter", slug="lighter", type="DEX"))
        a = _seed_runtime_agent(
            session, owner="0x" + "a" * 40, scopes=PROPOSE_SCOPES,
            with_live_agent=True, subaccount=1,
        )
        b = _seed_runtime_agent(
            session, owner="0x" + "b" * 40, scopes=PROPOSE_SCOPES,
            with_live_agent=True, subaccount=2,
        )
        # No LiveAgent -> unprovisioned.
        c = _seed_runtime_agent(
            session, owner="0x" + "c" * 40, scopes=PROPOSE_SCOPES,
            with_live_agent=False, subaccount=3,
        )
        # Paused deployment.
        d = _seed_runtime_agent(
            session, owner="0x" + "d" * 40, scopes=PROPOSE_SCOPES,
            with_live_agent=True, subaccount=4, status="paused",
        )
        # Missing trade:propose scope.
        e = _seed_runtime_agent(
            session, owner="0x" + "e" * 40, scopes=["decision:write"],
            with_live_agent=True, subaccount=5,
        )
        # Empty vault allow-list -> deny-all market eligibility.
        f = _seed_runtime_agent(
            session, owner="0x" + "f" * 40, scopes=PROPOSE_SCOPES,
            with_live_agent=True, subaccount=6, allowed_markets=[],
        )
        # Vault allow-list permits a DIFFERENT market only. Include market:read
        # so the same agent can be asked over BOTH the market-data and proposal
        # paths to prove they agree on the identical VaultRiskLimits field.
        g = _seed_runtime_agent(
            session, owner="0x" + "9" * 40, scopes=PROPOSE_SCOPES + ["market:read"],
            with_live_agent=True, subaccount=7, allowed_markets=["ETH-PERP"],
        )
        session.commit()
        seeded = {"a": a, "b": b, "c": c, "d": d, "e": e, "f": f, "g": g}

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    app.dependency_overrides[get_session] = override
    app.dependency_overrides[provide_runtime_market_meta_resolver] = lambda: (
        lambda mid, sym: _META
    )
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    yield value
    value.close()
    app.dependency_overrides.clear()


def _create(client, who: str, *, key: str, body: dict | None = None):
    s = client.seeded[who]
    return client.post(
        "/v1/runtime/proposals", headers=s.headers(key), json=body or _body()
    )


# --------------------------------------------------------------------------- #
# Create + risk + preview
# --------------------------------------------------------------------------- #
def test_create_returns_proposal_risk_and_preview(client):
    r = _create(client, "a", key="rt-proposal-0001")
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["created"] is True
    p = data["proposal"]
    assert p["state"] == "PROPOSED"
    assert p["submission_disabled"] is True
    assert p["proposal_id"].startswith("prop_")
    assert p["market"] == "BTC-PERP"
    # authoritative risk verdict present + persisted
    assert data["risk"]["decision"] in ("ALLOW", "DENY", "HALT")
    assert data["risk"]["risk_decision_id"]

    pid = p["proposal_id"]
    preview = client.get(
        f"/v1/runtime/proposals/{pid}/preview", headers=client.seeded["a"].headers("x" * 12)
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["submission_disabled"] is True

    risk = client.get(
        f"/v1/runtime/proposals/{pid}/risk", headers=client.seeded["a"].headers("y" * 12)
    )
    assert risk.status_code == 200
    assert risk.json()["proposal_id"] == pid
    assert risk.json()["risk_decision_id"] == data["risk"]["risk_decision_id"]

    listing = client.get(
        "/v1/runtime/proposals", headers=client.seeded["a"].headers("z" * 12)
    )
    assert listing.status_code == 200
    assert any(item["proposal_id"] == pid for item in listing.json()["items"])


# --------------------------------------------------------------------------- #
# Idempotency
# --------------------------------------------------------------------------- #
def test_same_key_same_payload_is_idempotent(client):
    r1 = _create(client, "a", key="rt-proposal-same-1")
    r2 = _create(client, "a", key="rt-proposal-same-1")
    assert r1.status_code == 201
    assert r1.json()["proposal"]["proposal_id"] == r2.json()["proposal"]["proposal_id"]
    with Session(client.engine) as s:
        assert len(s.exec(select(TradeProposal)).all()) == 1


def test_same_key_different_payload_conflicts(client):
    _create(client, "a", key="rt-proposal-conf-1")
    r = _create(client, "a", key="rt-proposal-conf-1", body=_body(quantity="2.0"))
    assert r.status_code == 409
    assert r.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_different_key_same_logical_proposal_is_duplicate(client):
    _create(client, "a", key="rt-proposal-dup-1")
    r = _create(client, "a", key="rt-proposal-dup-2")
    body = r.json()
    assert body["created"] is False
    assert body["duplicate_reason"] in (
        "PROPOSAL_DUPLICATE",
        "CLIENT_ORDER_ID_DUPLICATE",
    )
    with Session(client.engine) as s:
        assert len(s.exec(select(TradeProposal)).all()) == 1


# --------------------------------------------------------------------------- #
# Authorization / isolation
# --------------------------------------------------------------------------- #
def test_cross_agent_proposal_is_not_visible(client):
    pid = _create(client, "a", key="rt-proposal-iso-1").json()["proposal"]["proposal_id"]
    # Agent B cannot read agent A's proposal.
    r = client.get(
        f"/v1/runtime/proposals/{pid}", headers=client.seeded["b"].headers("iso" + "0" * 9)
    )
    assert r.status_code == 404
    assert r.json()["code"] == "PROPOSAL_NOT_FOUND"
    # And it does not appear in B's list.
    listing = client.get(
        "/v1/runtime/proposals", headers=client.seeded["b"].headers("iso" + "1" * 9)
    )
    assert all(i["proposal_id"] != pid for i in listing.json()["items"])


def test_unprovisioned_agent_cannot_create(client):
    r = _create(client, "c", key="rt-proposal-unprov-1")
    assert r.status_code == 409
    assert r.json()["code"] == "DEPLOYMENT_UNAVAILABLE"


def test_paused_deployment_cannot_create(client):
    r = _create(client, "d", key="rt-proposal-paused-1")
    assert r.status_code == 409
    assert r.json()["code"] == "DEPLOYMENT_UNAVAILABLE"


def test_missing_scope_is_denied(client):
    r = _create(client, "e", key="rt-proposal-scope-1")
    assert r.status_code == 403
    assert r.json()["code"] == "SCOPE_DENIED"


# --------------------------------------------------------------------------- #
# Decision linkage + validation + execution-unreachable
# --------------------------------------------------------------------------- #
def test_decision_link_must_belong_to_agent(client):
    # A decision owned by agent B cannot be referenced by agent A.
    dr = client.post(
        "/v1/runtime/decisions",
        headers=client.seeded["b"].headers("dec-b-0000001"),
        json={
            "decision_type": "market_assessment",
            "summary": "b decision",
            "reasoning": "because",
            "evidence": [],
            "confidence": "0.5",
        },
    )
    assert dr.status_code == 201, dr.text
    other_decision_id = dr.json()["id"]
    r = _create(
        client, "a", key="rt-proposal-declink-1",
        body=_body(decision_id=other_decision_id),
    )
    assert r.status_code == 422
    assert r.json()["code"] == "VALIDATION_ERROR"


# --------------------------------------------------------------------------- #
# Activity + reconciliation reads
# --------------------------------------------------------------------------- #
def test_activity_feed_reflects_own_decisions_proposals_and_risk(client):
    client.post(
        "/v1/runtime/decisions",
        headers=client.seeded["a"].headers("dec-a-0000001"),
        json={
            "decision_type": "market_assessment",
            "summary": "a decision",
            "reasoning": "because",
            "evidence": [],
            "confidence": "0.5",
        },
    )
    pid = _create(client, "a", key="rt-activity-1").json()["proposal"]["proposal_id"]

    r = client.get("/v1/runtime/activity", headers=client.seeded["a"].headers("act" + "0" * 9))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    kinds = {i["kind"] for i in items}
    assert "decision" in kinds
    assert "proposal" in kinds
    assert "risk" in kinds  # risk is evaluated + persisted at proposal creation
    assert any(i["reference_id"] == pid for i in items if i["kind"] == "proposal")


def test_activity_is_agent_scoped(client):
    pid = _create(client, "a", key="rt-activity-iso-1").json()["proposal"]["proposal_id"]
    r = client.get("/v1/runtime/activity", headers=client.seeded["b"].headers("act" + "1" * 9))
    assert r.status_code == 200
    assert all(i["reference_id"] != pid for i in r.json()["items"])


def test_activity_requires_risk_read_scope(client):
    r = client.get("/v1/runtime/activity", headers=client.seeded["e"].headers("act" + "2" * 9))
    assert r.status_code == 403
    assert r.json()["code"] == "SCOPE_DENIED"


def test_reconciliation_health_is_readable_and_empty_by_default(client):
    r = client.get("/v1/runtime/reconciliation", headers=client.seeded["a"].headers("rec" + "0" * 9))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["health"] is None
    assert body["orders_checked"] == 0
    assert body["mismatches_count"] == 0


def test_reconciliation_requires_provisioned_agent(client):
    r = client.get("/v1/runtime/reconciliation", headers=client.seeded["c"].headers("rec" + "1" * 9))
    assert r.status_code == 409
    assert r.json()["code"] == "DEPLOYMENT_UNAVAILABLE"


def test_no_execution_or_submit_route_exists(client):
    # The runtime proposal surface is strictly non-submitting: no approve /
    # submit / sign route is published under /v1/runtime.
    paths = [
        r.path for r in app.routes if getattr(r, "path", "").startswith("/v1/runtime")
    ]
    assert not any(
        seg in p
        for p in paths
        for seg in ("/approve", "/submit", "/sign", "/execute")
    )


# --------------------------------------------------------------------------- #
# Market eligibility: vault allow-list is the fail-closed source of truth and
# agrees with the market-data path (missing permission never grants authority).
# --------------------------------------------------------------------------- #
def _proposal_and_risk_counts(client) -> tuple[int, int]:
    with Session(client.engine) as session:
        proposals = len(session.exec(select(TradeProposal)).all())
        risks = len(session.exec(select(RiskDecision)).all())
    return proposals, risks


def test_proposal_denied_when_vault_allowlist_empty(client):
    """An empty explicit market allow-list cannot produce proposals (deny-all)."""
    before = _proposal_and_risk_counts(client)
    r = _create(client, "f", key="rt-empty-allow-1")
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "UNSUPPORTED_MARKET"
    # Failed before risk: no proposal and no risk decision were persisted.
    assert _proposal_and_risk_counts(client) == before


def test_proposal_denied_when_market_not_permitted(client):
    """A disallowed market fails closed BEFORE authoritative risk runs."""
    before = _proposal_and_risk_counts(client)
    r = _create(client, "g", key="rt-wrong-market-1")  # allows ETH-PERP, we send BTC-PERP
    assert r.status_code == 422, r.text
    assert r.json()["code"] == "UNSUPPORTED_MARKET"
    assert r.json()["details"]["market"] == "BTC-PERP"
    assert _proposal_and_risk_counts(client) == before


def test_permitted_market_reaches_authoritative_risk(client):
    """A market on the vault allow-list produces a proposal and invokes risk."""
    r = _create(client, "a", key="rt-permitted-market-1")
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["created"] is True
    assert data["proposal"]["market"] == "BTC-PERP"
    assert data["risk"]["risk_decision_id"]  # authoritative risk was invoked
    assert data["proposal"]["submission_disabled"] is True  # never submitting


def test_proposal_eligibility_matches_market_data(client):
    """Proposal and market-data agree on the identical VaultRiskLimits field.

    Same agent + same disallowed market -> both reject with UNSUPPORTED_MARKET,
    so the trade path is never more permissive than the market-data path.
    """
    md = client.get(
        "/v1/runtime/market-data?markets=BTC-PERP",
        headers=client.seeded["g"].headers("md" * 6),
    )
    assert md.status_code == 422
    assert md.json()["code"] == "UNSUPPORTED_MARKET"

    prop = _create(client, "g", key="rt-agreement-1")
    assert prop.status_code == 422
    assert prop.json()["code"] == "UNSUPPORTED_MARKET"
