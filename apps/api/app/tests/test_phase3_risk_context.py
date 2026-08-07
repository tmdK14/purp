"""Phase 3 batched risk context loader."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func
from sqlmodel import Session, SQLModel, select

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents
from app.config import settings
from app.models import AgentDeployment, StrategyAgent
from app.services import queries
from app.tests.conftest import count_queries
from app.v1.errors import ErrorCode, V1Error
from app.v1.execution.model import BookQuote
from app.v1.models import (
    AgentVersion,
    NavSnapshot,
    Position,
    TradeIntent,
    User,
    Vault,
    VaultRiskLimits,
    VaultRiskState,
)
from app.v1.money import q
from app.v1.risk import RiskContext, book_quote_snapshot, load_risk_context
from app.v1.runtime_auth import RuntimePrincipal
from app.v1.schemas import TradeIntentRequest


OWNER = "0x" + "7" * 40


def _principal(seeded: dict) -> RuntimePrincipal:
    return RuntimePrincipal(
        credential_id=1,
        key_prefix="pk_risk",
        agent_id=seeded["agent_id"],
        deployment_id=seeded["deployment_id"],
        environment="restricted_live",
        scopes=frozenset({"orders:write"}),
        agent_version_id=seeded["version_id"],
        agent_version_number=1,
        protocol_version="3.0",
        sdk_version="0.3.0",
        runtime_version="risk-context-test/1.0",
    )


def _fresh_cache_row() -> dict:
    now = datetime.now(timezone.utc)
    return {
        "symbol": "BTC-PERP",
        "market_id": "1",
        "venue_slug": "hyperliquid",
        "price": 61000.5,
        "volume_24h": 100.75,
        "age_seconds": 5.0,
        "stale": False,
        "timestamp": now - timedelta(seconds=5),
        "best_bid": 60999.5,
        "best_ask": 61001.5,
        "spread_bps": 0.33,
        "orderbook_timestamp": now - timedelta(seconds=4),
        "orderbook_age_seconds": 4.0,
    }


def _set_cache(monkeypatch, rows: list[dict]) -> None:
    monkeypatch.setattr(
        queries, "_cache", {"rows": rows, "built_at": time.time(), "generation": 9}
    )


@pytest.fixture()
def session(monkeypatch):
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    _set_cache(monkeypatch, [_fresh_cache_row()])

    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    with Session(engine) as open_session:
        user = User(wallet_address=OWNER)
        open_session.add(user)
        open_session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Risk Context Cat",
            slug="risk-context-cat",
            status="restricted_live",
        )
        open_session.add(agent)
        open_session.flush()
        version = AgentVersion(
            agent_id=agent.id, version_number=1, activated_at=now
        )
        vault = Vault(
            agent_id=agent.id,
            name="Risk Context Vault",
            base_asset="USDC",
            mode="restricted_live",
            status="active",
            cash_balance=Decimal("9000.25"),
            net_asset_value=Decimal("10000.75"),
        )
        open_session.add_all([version, vault])
        open_session.flush()
        limits = VaultRiskLimits(
            vault_id=vault.id,
            max_leverage=Decimal("3"),
            max_order_notional=Decimal("500"),
            max_orders_per_minute=10,
            allowed_markets=["BTC-PERP", "ETH-PERP"],
            allowed_order_types=["market", "limit"],
            cooldown_seconds=5,
        )
        nav = NavSnapshot(
            vault_id=vault.id,
            timestamp=now,
            cash_balance=Decimal("9000.25"),
            position_value=Decimal("1000.5"),
            net_assets=Decimal("10000.75"),
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            agent_version_id=version.id,
            spec_hash="risk-context-spec",
            owner_address=OWNER,
            idempotency_key="risk-context-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        open_session.add_all([limits, nav, deployment])
        open_session.commit()

        open_session.seeded = {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
        }
        yield open_session


@pytest.fixture()
def principal(session):
    return _principal(session.seeded)


@pytest.fixture()
def request_payload():
    return TradeIntentRequest(
        client_intent_id="c-risk-1",
        market="BTC-PERP",
        action="open",
        side="long",
        notional_usd=Decimal("1000"),
    )


def _add_intent(
    session: Session,
    *,
    vault_id: int,
    seconds_ago: float,
    is_readiness_test: bool = False,
) -> None:
    created = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    session.add(
        TradeIntent(
            agent_id=session.seeded["agent_id"],
            agent_version_id=session.seeded["version_id"],
            deployment_id=session.seeded["deployment_id"],
            vault_id=vault_id,
            client_intent_id=f"ci-{seconds_ago}-{vault_id}-{is_readiness_test}",
            idempotency_key=f"ik-{seconds_ago}-{vault_id}-{is_readiness_test}",
            market="BTC-PERP",
            side="long",
            created_at=created,
            is_readiness_test=is_readiness_test,
        )
    )
    session.commit()


# --- query budget ---------------------------------------------------------


def test_context_load_is_not_n_plus_one(session, principal, request_payload):
    with count_queries(session) as counter:
        load_risk_context(session, principal, request_payload)
    # Exactly three: one joined projection, one positions query, one recent-order
    # count. Market data is served from the warm shared cache and touches no
    # database. Asserting the exact number (not merely <= 3) is what stops the
    # test passing vacuously if a query is silently dropped.
    assert counter.total == 3, counter.statements


def test_market_read_touches_no_database(session, principal, request_payload):
    statements = []
    with count_queries(session) as counter:
        load_risk_context(session, principal, request_payload)
        statements = list(counter.statements)
    joined = " ".join(statements).lower()
    assert "market_snapshots" not in joined
    assert "orderbook" not in joined


# --- core entities --------------------------------------------------------


def test_loads_the_core_entities_for_the_deployment(session, principal, request_payload):
    ctx = load_risk_context(session, principal, request_payload)
    assert isinstance(ctx, RiskContext)
    assert ctx.principal is principal
    assert ctx.agent.id == session.seeded["agent_id"]
    assert ctx.deployment.id == session.seeded["deployment_id"]
    assert ctx.vault.id == session.seeded["vault_id"]
    assert ctx.limits.max_orders_per_minute == 10
    assert ctx.limits.max_order_notional == Decimal("500")


def test_nav_and_cash_come_from_the_latest_snapshot(session, principal, request_payload):
    ctx = load_risk_context(session, principal, request_payload)
    assert ctx.nav == q(Decimal("10000.75"))
    assert ctx.cash_balance == q(Decimal("9000.25"))


# --- risk state -----------------------------------------------------------


def test_missing_risk_state_is_a_transient_default_and_writes_nothing(
    session, principal, request_payload
):
    # The base fixture seeds no vault_risk_state row.
    ctx = load_risk_context(session, principal, request_payload)
    assert ctx.state.vault_id == session.seeded["vault_id"]
    assert ctx.state.close_only is False
    assert ctx.state.state_version == 0
    assert ctx.day_start_nav == q(Decimal("0"))
    assert ctx.peak_nav == q(Decimal("0"))
    assert ctx.last_intent_at is None
    # A read must not have materialized the row.
    remaining = session.exec(select(func.count()).select_from(VaultRiskState)).one()
    assert remaining == 0


def test_existing_risk_state_row_is_returned_verbatim(session, principal, request_payload):
    anchor = datetime.now(timezone.utc) - timedelta(seconds=3)
    session.add(
        VaultRiskState(
            vault_id=session.seeded["vault_id"],
            close_only=True,
            close_only_reason="drawdown",
            requires_manual_reset=True,
            day_start_nav=Decimal("500.5"),
            peak_nav=Decimal("1200.25"),
            last_intent_at=anchor,
            state_version=7,
        )
    )
    session.commit()

    ctx = load_risk_context(session, principal, request_payload)
    assert ctx.state.close_only is True
    assert ctx.state.state_version == 7
    assert ctx.state.requires_manual_reset is True
    assert ctx.day_start_nav == q(Decimal("500.5"))
    assert ctx.peak_nav == q(Decimal("1200.25"))
    assert ctx.last_intent_at is not None


# --- positions ------------------------------------------------------------


def test_positions_are_keyed_by_open_market_only(session, principal, request_payload):
    vault_id = session.seeded["vault_id"]
    agent_id = session.seeded["agent_id"]
    session.add_all(
        [
            Position(
                vault_id=vault_id, agent_id=agent_id, market="BTC-PERP", side="long",
                quantity=Decimal("0.5"), status="open",
            ),
            Position(
                vault_id=vault_id, agent_id=agent_id, market="ETH-PERP", side="short",
                quantity=Decimal("2"), status="open",
            ),
            Position(
                vault_id=vault_id, agent_id=agent_id, market="SOL-PERP", side="long",
                quantity=Decimal("3"), status="closed",
            ),
        ]
    )
    session.commit()

    ctx = load_risk_context(session, principal, request_payload)
    assert set(ctx.positions) == {"BTC-PERP", "ETH-PERP"}
    assert ctx.positions["BTC-PERP"].quantity == Decimal("0.5")
    assert ctx.positions["ETH-PERP"].side == "short"


# --- market book ----------------------------------------------------------


def test_market_is_the_authoritative_book_from_cache(session, principal, request_payload):
    ctx = load_risk_context(session, principal, request_payload)
    assert isinstance(ctx.market, BookQuote)
    assert ctx.market.bid == q(Decimal("60999.5"))
    assert ctx.market.ask == q(Decimal("61001.5"))
    assert ctx.market.mark == q(Decimal("61000.5"))
    assert ctx.market.recent_volume == q(Decimal("100.75"))
    assert ctx.market.synthetic is False
    assert ctx.market_is_stale is False
    assert isinstance(ctx.market_freshness_seconds, int)
    assert ctx.market_freshness_seconds >= 0


def test_stale_market_is_reported_not_raised(session, principal, request_payload, monkeypatch):
    stale_row = _fresh_cache_row()
    stale_row["age_seconds"] = 5000.0
    stale_row["stale"] = True
    stale_row["orderbook_age_seconds"] = 5000.0
    _set_cache(monkeypatch, [stale_row])

    ctx = load_risk_context(session, principal, request_payload)
    assert ctx.market_is_stale is True
    # No top-of-book survives staleness, so the book is synthesized from the mark
    # rather than the load raising.
    assert ctx.market.synthetic is True
    assert ctx.market.mark == q(Decimal("61000.5"))
    assert ctx.market_freshness_seconds > 120


def test_absent_market_raises_market_unavailable(
    session, principal, request_payload, monkeypatch
):
    _set_cache(monkeypatch, [])
    with pytest.raises(V1Error) as raised:
        load_risk_context(session, principal, request_payload)
    assert raised.value.code == ErrorCode.MARKET_UNAVAILABLE


# --- recent order count ---------------------------------------------------


def test_recent_order_count_is_the_trailing_window_for_the_vault(
    session, principal, request_payload
):
    vault_id = session.seeded["vault_id"]
    _add_intent(session, vault_id=vault_id, seconds_ago=10)
    _add_intent(session, vault_id=vault_id, seconds_ago=45)
    _add_intent(session, vault_id=vault_id, seconds_ago=90)   # outside the window
    _add_intent(session, vault_id=vault_id + 999, seconds_ago=5)  # a different vault

    ctx = load_risk_context(session, principal, request_payload)
    assert ctx.recent_order_count == 2


def test_readiness_intents_are_excluded_from_recent_order_count(
    session, principal, request_payload
):
    # Readiness runs place trade intents against the agent's real paper vault
    # (see runtime_telemetry.py), so a readiness run happening to fall inside
    # the trailing window must not count toward the rate-limit rule, or it
    # could spuriously rate-limit the agent's first genuine orders. The
    # codebase's own convention for this exclusion is
    # ``public_trade_intents_statement()`` in runtime_telemetry.py.
    vault_id = session.seeded["vault_id"]
    _add_intent(session, vault_id=vault_id, seconds_ago=10, is_readiness_test=True)
    _add_intent(session, vault_id=vault_id, seconds_ago=20, is_readiness_test=False)

    ctx = load_risk_context(session, principal, request_payload)
    assert ctx.recent_order_count == 1


def test_now_is_a_single_utc_clock_read(session, principal, request_payload):
    before = datetime.now(timezone.utc)
    ctx = load_risk_context(session, principal, request_payload)
    after = datetime.now(timezone.utc)
    assert ctx.now.tzinfo is not None
    assert before <= ctx.now <= after


# --- book quote reproducibility snapshot ----------------------------------


def test_book_quote_snapshot_is_json_safe_canonical_strings(
    session, principal, request_payload
):
    ctx = load_risk_context(session, principal, request_payload)
    snapshot = book_quote_snapshot(ctx.market)
    assert snapshot["mark"] == "61000.500000000000000000"
    assert snapshot["bid"] == "60999.500000000000000000"
    assert snapshot["recent_volume"] == "100.750000000000000000"
    assert snapshot["synthetic"] is False
    # It must survive a round trip through JSON so orchestration can persist it
    # in an existing JSON column without a schema change.
    assert json.loads(json.dumps(snapshot)) == snapshot
