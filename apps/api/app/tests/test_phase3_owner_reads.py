"""Phase 3 owner workspace reads: intents, decisions, orders, fills, positions, risk state.

These tests pin the owner-facing V1 read surface:

* every read is wallet-authenticated and owner-scoped -- a non-owner or an
  unknown agent id is a ``404``, never a ``403``, matching the existing
  ``_owned_agent`` pattern used across ``routes.py``;
* readiness-test rows never surface on any of the four list reads, even when
  (defensively, since the live orchestration never actually does this) an
  order/fill/decision is attached to a readiness-flagged intent;
* list pagination is a cursor on ``id``, not an offset, so a row inserted
  between two page fetches cannot shift already-returned rows out from under
  a caller;
* every decimal leaves the wire as a plain string;
* ``GET .../positions`` is the only read carrying a public cache header;
* ``GET .../risk-state`` reports the platform default when no state row has
  ever been written, and reports the close-only reason and manual-reset flag
  once one has.
"""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app
from app.models import AgentDeployment, StrategyAgent, UserSession
from app.services.auth import _hash
from app.v1.models import (
    AgentVersion,
    Fill,
    Order,
    Position,
    RiskDecision,
    TradeIntent,
    User,
    Vault,
    VaultRiskState,
)


OWNER = "0x" + "d" * 40
STRANGER = "0x" + "e" * 40
OWNER_TOKEN = "owner-reads-token"
STRANGER_TOKEN = "stranger-reads-token"

_LIST_ENDPOINTS = ("trade-intents", "risk-decisions", "orders", "fills")
_SEQ = itertools.count(1)


def _seed(engine) -> dict:
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        session.add_all([
            UserSession(
                address=OWNER,
                token_hash=_hash(OWNER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=now + timedelta(hours=1),
            ),
            UserSession(
                address=STRANGER,
                token_hash=_hash(STRANGER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=now + timedelta(hours=1),
            ),
        ])
        user = User(wallet_address=OWNER)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Owner Reads Cat",
            slug="owner-reads-cat",
            status="restricted_live",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(agent_id=agent.id, version_number=1, activated_at=now)
        vault = Vault(
            agent_id=agent.id,
            name="Owner Reads Vault",
            base_asset="USDC",
            mode="restricted_live",
            status="active",
            net_asset_value=Decimal("10000"),
            cash_balance=Decimal("10000"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        deployment = AgentDeployment(
            agent_id=agent.id,
            agent_version_id=version.id,
            spec_hash="owner-reads-spec",
            owner_address=OWNER,
            idempotency_key="owner-reads-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        session.add_all([agent, deployment])
        session.flush()
        session.commit()
        return {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
        }


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    seeded = _seed(engine)

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module._mutation_windows.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    yield value
    app.dependency_overrides.clear()


def owner_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {OWNER_TOKEN}"}


def stranger_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {STRANGER_TOKEN}"}


def make_intent(engine, seeded, *, is_readiness_test: bool = False, **overrides) -> TradeIntent:
    n = next(_SEQ)
    with Session(engine) as session:
        values = dict(
            agent_id=seeded["agent_id"],
            agent_version_id=seeded["version_id"],
            deployment_id=seeded["deployment_id"],
            vault_id=seeded["vault_id"],
            client_intent_id=f"ci-{n}",
            idempotency_key=f"idem-{n}",
            market="BTC-PERP",
            side="long",
            action="open",
            order_type="market",
            requested_notional=Decimal("100"),
            reason="momentum breakout on the 5m chart",
            status="approved",
            is_readiness_test=is_readiness_test,
        )
        values.update(overrides)
        row = TradeIntent(**values)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


def make_decision(engine, intent_id: int, **overrides) -> RiskDecision:
    values = dict(
        trade_intent_id=intent_id,
        decision="approved",
        reason_code="",
        human_message="",
        rules_evaluated=[
            {"rule": "rule_scope_present", "passed": True, "ms": "0.010000000000000000"},
            {"rule": "rule_close_only", "passed": True, "ms": "0.020000000000000000"},
            {"book": {"bid": "100.0", "ask": "100.1", "mark": "100.05"}},
        ],
        rejected_rule="",
        limit_value=None,
        requested_value=None,
    )
    values.update(overrides)
    with Session(engine) as session:
        row = RiskDecision(**values)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


def make_order(engine, seeded, intent_id: int, **overrides) -> Order:
    n = next(_SEQ)
    values = dict(
        trade_intent_id=intent_id,
        vault_id=seeded["vault_id"],
        agent_id=seeded["agent_id"],
        execution_mode="restricted_live",
        venue="",
        market="BTC-PERP",
        side="long",
        action="open",
        order_type="market",
        quantity=Decimal("1"),
        filled_quantity=Decimal("1"),
        remaining_quantity=Decimal("0"),
        notional=Decimal("100"),
        status="filled",
        client_order_id=f"co-{n}",
    )
    values.update(overrides)
    with Session(engine) as session:
        row = Order(**values)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


def make_fill(engine, order_id: int, **overrides) -> Fill:
    n = next(_SEQ)
    values = dict(
        order_id=order_id,
        venue_fill_id=f"vf-{n}",
        quantity=Decimal("1"),
        price=Decimal("100"),
        notional=Decimal("100"),
        fee=Decimal("0.05"),
        filled_at=datetime.now(timezone.utc),
    )
    values.update(overrides)
    with Session(engine) as session:
        row = Fill(**values)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


def make_position(engine, seeded, **overrides) -> Position:
    values = dict(
        vault_id=seeded["vault_id"],
        agent_id=seeded["agent_id"],
        market="BTC-PERP",
        side="long",
        quantity=Decimal("1"),
        entry_price=Decimal("100"),
        mark_price=Decimal("101"),
        notional=Decimal("101"),
    )
    values.update(overrides)
    with Session(engine) as session:
        row = Position(**values)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


def make_risk_state(engine, seeded, **overrides) -> VaultRiskState:
    values = dict(vault_id=seeded["vault_id"])
    values.update(overrides)
    with Session(engine) as session:
        row = VaultRiskState(**values)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


# --- owner-side reduce-only close: refusals -------------------------------


def _close_path(seeded, market: str = "BTC-PERP") -> str:
    return f"/v1/agents/{seeded['agent_id']}/positions/{market}/close"


def test_owner_close_non_owner_gets_404(client):
    # A stranger's close is a 404, never a 403 -- same ownership convention as
    # every other owner mutation. The endpoint must not even reveal the vault.
    make_position(client.engine, client.seeded)
    response = client.post(
        _close_path(client.seeded),
        headers=stranger_headers() | {"Idempotency-Key": "close-nonowner-0001"},
        json={},
    )
    assert response.status_code == 404, response.text


def test_owner_close_with_no_open_position_is_409(client):
    # An honest refusal, not a silent no-op: there is nothing to close.
    response = client.post(
        _close_path(client.seeded),
        headers=owner_headers() | {"Idempotency-Key": "close-noposition-0001"},
        json={},
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"


# --- ownership: 404, never 403 --------------------------------------------


def test_non_owner_gets_404_on_every_endpoint(client):
    agent_id = client.seeded["agent_id"]
    for path in (*(f"{name}" for name in _LIST_ENDPOINTS), "positions", "risk-state"):
        response = client.get(f"/v1/agents/{agent_id}/{path}", headers=stranger_headers())
        assert response.status_code == 404, (path, response.text)


def test_unknown_agent_gets_404_on_every_endpoint(client):
    for path in (*(f"{name}" for name in _LIST_ENDPOINTS), "positions", "risk-state"):
        response = client.get(f"/v1/agents/999999/{path}", headers=owner_headers())
        assert response.status_code == 404, (path, response.text)


def test_unauthenticated_request_is_401_not_404(client):
    agent_id = client.seeded["agent_id"]
    response = client.get(f"/v1/agents/{agent_id}/trade-intents")
    assert response.status_code == 401


# --- readiness-test exclusion ----------------------------------------------


def test_readiness_intents_are_excluded_from_every_list(client):
    seeded = client.seeded
    live = make_intent(client.engine, seeded, is_readiness_test=False)
    readiness = make_intent(client.engine, seeded, is_readiness_test=True)

    live_decision = make_decision(client.engine, live.id)
    make_decision(client.engine, readiness.id)

    live_order = make_order(client.engine, seeded, live.id)
    readiness_order = make_order(client.engine, seeded, readiness.id, client_order_id="co-readiness")

    make_fill(client.engine, live_order.id)
    make_fill(client.engine, readiness_order.id, venue_fill_id="vf-readiness")

    intents = client.get(f"/v1/agents/{seeded['agent_id']}/trade-intents", headers=owner_headers()).json()
    assert [row["id"] for row in intents["items"]] == [live.id]

    decisions = client.get(f"/v1/agents/{seeded['agent_id']}/risk-decisions", headers=owner_headers()).json()
    assert [row["trade_intent_id"] for row in decisions["items"]] == [live.id]
    assert decisions["items"][0]["id"] == live_decision.id

    orders = client.get(f"/v1/agents/{seeded['agent_id']}/orders", headers=owner_headers()).json()
    assert [row["id"] for row in orders["items"]] == [live_order.id]

    fills = client.get(f"/v1/agents/{seeded['agent_id']}/fills", headers=owner_headers()).json()
    assert [row["order_id"] for row in fills["items"]] == [live_order.id]


# --- cursor pagination is stable, unlike offset -----------------------------


def test_cursor_pagination_is_stable_under_concurrent_inserts(client):
    seeded = client.seeded
    first = make_intent(client.engine, seeded)
    second = make_intent(client.engine, seeded)
    third = make_intent(client.engine, seeded)

    page_one = client.get(
        f"/v1/agents/{seeded['agent_id']}/trade-intents?limit=2", headers=owner_headers()
    ).json()
    assert [row["id"] for row in page_one["items"]] == [first.id, second.id]
    assert page_one["next_cursor"] == second.id

    # A row lands between the two page fetches -- an offset-based page 2 would
    # now skip or duplicate a row; a cursor on id must not.
    inserted = make_intent(client.engine, seeded)

    page_two = client.get(
        f"/v1/agents/{seeded['agent_id']}/trade-intents?limit=2&cursor={page_one['next_cursor']}",
        headers=owner_headers(),
    ).json()
    returned_ids = [row["id"] for row in page_two["items"]]
    assert first.id not in returned_ids
    assert second.id not in returned_ids
    assert third.id in returned_ids
    assert inserted.id in returned_ids


# --- orders: status filter --------------------------------------------------


def test_orders_status_filter_selects_only_matching_orders(client):
    seeded = client.seeded
    pending_intent = make_intent(client.engine, seeded)
    filled_intent = make_intent(client.engine, seeded)
    pending_order = make_order(
        client.engine, seeded, pending_intent.id,
        status="pending", filled_quantity=Decimal("0"), remaining_quantity=Decimal("1"),
        client_order_id="co-pending",
    )
    filled_order = make_order(
        client.engine, seeded, filled_intent.id, status="filled", client_order_id="co-filled",
    )

    response = client.get(
        f"/v1/agents/{seeded['agent_id']}/orders?status=filled", headers=owner_headers()
    )
    assert response.status_code == 200, response.text
    ids = [row["id"] for row in response.json()["items"]]
    assert ids == [filled_order.id]
    assert pending_order.id not in ids


def test_orders_status_filter_rejects_an_unknown_status(client):
    agent_id = client.seeded["agent_id"]
    response = client.get(
        f"/v1/agents/{agent_id}/orders?status=not-a-real-status", headers=owner_headers()
    )
    assert response.status_code == 422


# --- cache headers -----------------------------------------------------------


def test_only_positions_carries_the_public_cache_header(client):
    seeded = client.seeded
    make_position(client.engine, seeded)
    agent_id = seeded["agent_id"]

    positions = client.get(f"/v1/agents/{agent_id}/positions", headers=owner_headers())
    assert positions.headers.get("cache-control") == "public, max-age=5"

    for path in (*(f"{name}" for name in _LIST_ENDPOINTS), "risk-state"):
        response = client.get(f"/v1/agents/{agent_id}/{path}", headers=owner_headers())
        assert response.status_code == 200, (path, response.text)
        assert response.headers.get("cache-control") != "public, max-age=5", path


# --- decimals as strings; risk-state default and close-only ----------------


def test_decimal_fields_are_wire_strings(client):
    seeded = client.seeded
    intent = make_intent(client.engine, seeded, requested_notional=Decimal("123.5"))
    order = make_order(client.engine, seeded, intent.id, notional=Decimal("123.5"))
    make_fill(client.engine, order.id, price=Decimal("123.5"))
    make_position(client.engine, seeded, entry_price=Decimal("123.5"))
    agent_id = seeded["agent_id"]

    intent_body = client.get(f"/v1/agents/{agent_id}/trade-intents", headers=owner_headers()).json()
    intent_row = intent_body["items"][0]
    assert isinstance(intent_row["requested_notional"], str)
    assert Decimal(intent_row["requested_notional"]) == Decimal("123.5")
    assert intent_row["stated_reason"] == "momentum breakout on the 5m chart"

    order_body = client.get(f"/v1/agents/{agent_id}/orders", headers=owner_headers()).json()
    order_row = order_body["items"][0]
    assert isinstance(order_row["notional"], str)
    assert Decimal(order_row["notional"]) == Decimal("123.5")

    fill_body = client.get(f"/v1/agents/{agent_id}/fills", headers=owner_headers()).json()
    fill_row = fill_body["items"][0]
    assert isinstance(fill_row["price"], str)
    assert Decimal(fill_row["price"]) == Decimal("123.5")

    position_body = client.get(f"/v1/agents/{agent_id}/positions", headers=owner_headers()).json()
    position_row = position_body[0]
    assert isinstance(position_row["entry_price"], str)
    assert Decimal(position_row["entry_price"]) == Decimal("123.5")


def test_risk_decision_omits_timing_and_book_snapshot_but_keeps_the_named_fields(client):
    seeded = client.seeded
    intent = make_intent(client.engine, seeded)
    make_decision(
        client.engine,
        intent.id,
        decision="rejected",
        reason_code="MAX_ORDER_NOTIONAL",
        human_message="requested notional exceeds the configured limit",
        rejected_rule="rule_max_order_notional",
        limit_value=Decimal("1000"),
        requested_value=Decimal("5000"),
    )
    body = client.get(
        f"/v1/agents/{seeded['agent_id']}/risk-decisions", headers=owner_headers()
    ).json()
    row = body["items"][0]
    assert row["rejected_rule"] == "rule_max_order_notional"
    assert Decimal(row["limit_value"]) == Decimal("1000")
    assert Decimal(row["requested_value"]) == Decimal("5000")
    assert row["rules_evaluated"] == [
        {"rule": "rule_scope_present", "passed": True},
        {"rule": "rule_close_only", "passed": True},
    ]
    for entry in row["rules_evaluated"]:
        assert "ms" not in entry
    assert "book" not in str(row["rules_evaluated"])


def test_risk_state_with_no_row_returns_the_safe_default_not_500(client):
    agent_id = client.seeded["agent_id"]
    response = client.get(f"/v1/agents/{agent_id}/risk-state", headers=owner_headers())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["close_only"] is False
    assert body["close_only_reason"] == ""
    assert body["requires_manual_reset"] is False
    assert body["close_only_since"] is None
    assert Decimal(body["day_start_nav"]) == Decimal("0")
    assert Decimal(body["peak_nav"]) == Decimal("0")


def test_risk_state_reports_close_only_reason_and_manual_reset(client):
    seeded = client.seeded
    since = datetime.now(timezone.utc).replace(microsecond=0)
    make_risk_state(
        client.engine,
        seeded,
        close_only=True,
        close_only_reason="drawdown",
        requires_manual_reset=True,
        close_only_since=since,
        day_start_nav=Decimal("10000"),
        peak_nav=Decimal("12000"),
    )
    response = client.get(
        f"/v1/agents/{seeded['agent_id']}/risk-state", headers=owner_headers()
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["close_only"] is True
    assert body["close_only_reason"] == "drawdown"
    assert body["requires_manual_reset"] is True
    assert body["close_only_since"] is not None
    assert Decimal(body["day_start_nav"]) == Decimal("10000")
    assert Decimal(body["peak_nav"]) == Decimal("12000")


def test_risk_state_on_a_vaultless_agent_is_409_not_404(client):
    """A real vault-less agent must not read as "not your agent"."""
    from app.models import StrategyAgent

    with Session(client.engine) as session:
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            name="Vaultless",
            slug="vaultless-agent",
            status="restricted_live",
        )
        session.add(agent)
        session.commit()
        session.refresh(agent)
        agent_id = agent.id

    response = client.get(
        f"/v1/agents/{agent_id}/risk-state", headers=owner_headers()
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "DEPLOYMENT_UNAVAILABLE"
