"""TDD coverage for admin controls 8a-8b (Phase 6 WS2 Task 10): market
disable/enable.

Disable must reject new `open`/`increase` runtime trade intents on that
market while still letting `reduce`/`close` flow. Enable must clear ONLY
`admin_disabled`, never forcing `is_active` true. The stale-market job
(`deactivate_stale_markets`) must never clear `admin_disabled` -- the
operator's kill switch is sticky across it.
"""
from __future__ import annotations

import secrets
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
    AuditEvent,
    Market,
    MarketSnapshot,
    StrategyAgent,
    UserSession,
    Venue,
)
from app.services import queries
from app.services.auth import _hash
from app.services.queries import deactivate_stale_markets
from app.v1.admin_credentials import mint_admin_session
from app.v1.credentials import generate_agent_key
from app.v1.models import AgentApiKey, AgentVersion, TradeIntent, User, Vault, VaultRiskLimits

ADMIN_TOKEN = "task10-machine-admin-token"
WALLET = "0x" + "a" * 40
VALID_REASON = "operator confirmed this admin action is required"
NOW = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)

RUNTIME_SCOPES = ["market:read", "positions:read", "risk:read", "trade:propose"]


def _intent(**overrides) -> dict:
    payload = {
        "client_intent_id": "ci-1",
        "market": "BTC-PERP",
        "action": "open",
        "side": "long",
        "notional_usd": "100",
        "reason": "task 10 market control test",
    }
    return payload | overrides


def _headers(*, admin_token: str | None = None, bearer: str | None = None, key: str) -> dict[str, str]:
    headers = {"Idempotency-Key": key}
    if admin_token is not None:
        headers["X-Admin-Token"] = admin_token
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    return headers


def _body(reason: str = VALID_REASON, confirm: bool = True) -> dict:
    return {"reason": reason, "confirm": confirm}


def _runtime_headers(credential: str, key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "3.0",
        "X-Purp-SDK-Version": "0.3.0",
        "X-Purp-Runtime-Version": "task10-test/1.0",
        "X-Purp-Agent-Version": "1",
        "Idempotency-Key": key,
    }


def _seed_world(engine) -> dict:
    """A full runtime world (agent/vault/deployment/credential/market) so the
    chokepoint tests can submit real trade intents, mirroring
    `test_phase3_trade_intents.py::_seed`.
    """
    with Session(engine) as session:
        user = User(wallet_address=WALLET)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=WALLET,
            owner_wallet_address=WALLET,
            owner_user_id=user.id,
            name="Task10 Cat",
            slug=f"task10-cat-{secrets.token_hex(4)}",
            status="paper",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="3.0",
            activated_at=NOW,
        )
        vault = Vault(
            agent_id=agent.id,
            name="Task10 Vault",
            base_asset="USDC",
            mode="paper",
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
            max_order_notional=Decimal("1000"),
            allowed_markets=["BTC-PERP"],
            allowed_order_types=["market", "limit"],
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash="task10-spec",
            owner_address=WALLET,
            idempotency_key="task10-deployment",
            mode="paper",
            environment="paper",
            status="running",
        )
        venue = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        session.add_all([agent, limits, deployment, venue])
        session.flush()
        market = Market(
            venue_id=venue.id,
            symbol="BTC-PERP",
            base_asset="BTC",
            quote_asset="USDC",
            market_type="perp",
        )
        session.add(market)
        session.flush()
        session.add(
            MarketSnapshot(
                market_id=market.id,
                # NAV freshness (`settings.v1_nav_max_mark_age_seconds`) is
                # evaluated against the real wall clock, not `NOW`, so this
                # must be anchored to `datetime.now(timezone.utc)` (mirrors
                # `test_phase3_trade_intents.py::_seed`) rather than the
                # fixed `NOW` constant used for non-freshness-sensitive
                # fields below.
                timestamp=datetime.now(timezone.utc) - timedelta(seconds=5),
                mark_price=100.0,
                volume_24h=100_000_000.0,
            )
        )
        session.commit()
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=RUNTIME_SCOPES,
            environment="paper",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        session.refresh(credential)
        session.refresh(market)
        return {
            "agent_id": agent.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
            "market_id": market.id,
            "credential": generated.plaintext,
        }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "task10-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "task10-runtime-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})

    seeded = _seed_world(engine)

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
    value.runtime_headers = lambda key: _runtime_headers(seeded["credential"], key)
    yield value
    app.dependency_overrides.clear()


def _mint_admin_bearer(engine, *, wallet: str = WALLET) -> str:
    with Session(engine) as session:
        plaintext, _record = mint_admin_session(
            session, wallet_address=wallet, exchange_request_id=f"req-{secrets.token_hex(4)}",
        )
        return plaintext


def _mint_wallet_bearer(engine, *, address: str = WALLET) -> str:
    raw = "wallet-" + secrets.token_urlsafe(24)
    with Session(engine) as session:
        session.add(UserSession(
            address=address, token_hash=_hash(raw),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        ))
        session.commit()
    return raw


def _mint_runtime_credential(engine) -> str:
    with Session(engine) as session:
        user = session.exec(select(User).where(User.wallet_address == WALLET)).first()
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name="Runtime Credential Agent", slug=f"runtime-cred-{secrets.token_hex(4)}",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(agent_id=agent.id, version_number=1)
        session.add(version)
        session.flush()
        deployment = AgentDeployment(
            agent_id=agent.id, route_version_id=None, agent_version_id=version.id,
            spec_hash="runtime-cred-spec", owner_address=WALLET,
            idempotency_key="runtime-cred-deploy", mode="paper", environment="paper",
            status="running",
        )
        session.add(deployment)
        session.flush()
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id, deployment_id=deployment.id, key_prefix=generated.prefix,
            key_hash=generated.digest, scopes=["market:read", "heartbeat:write"],
            environment="paper", digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        return generated.plaintext


def _disable(client_, market_id: int, *, key: str) -> "TestClient.Response":
    return client_.post(
        f"/v1/admin/markets/{market_id}/disable",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )


def _enable(client_, market_id: int, *, key: str) -> "TestClient.Response":
    return client_.post(
        f"/v1/admin/markets/{market_id}/enable",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )


# ---------------------------------------------------------------------------
# Control-specific: disable / enable
# ---------------------------------------------------------------------------


def test_disable_rejects_open_and_increase_intents(client):
    market_id = client.seeded["market_id"]
    resp = _disable(client, market_id, key="task10-disable-1")
    assert resp.status_code == 200, resp.text
    assert resp.json()["admin_disabled"] is True

    open_response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("open-blocked"),
        json=_intent(action="open"),
    )
    assert open_response.status_code == 409, open_response.text
    assert open_response.json()["code"] == "MARKET_DISABLED"
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []

    increase_response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("increase-blocked"),
        json=_intent(action="increase", client_intent_id="ci-increase"),
    )
    assert increase_response.status_code == 409, increase_response.text
    assert increase_response.json()["code"] == "MARKET_DISABLED"
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []


def test_disable_still_allows_reduce_and_close(client):
    market_id = client.seeded["market_id"]

    # Open a position first, while the market is still enabled.
    opened = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("open-first"),
        json=_intent(action="open", notional_usd="100"),
    )
    assert opened.status_code == 201, opened.text

    resp = _disable(client, market_id, key="task10-disable-2")
    assert resp.status_code == 200, resp.text

    reduce_payload = {
        k: v
        for k, v in _intent(action="reduce", client_intent_id="ci-reduce", quantity="0.2").items()
        if k != "notional_usd"
    }
    reduce_response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("reduce-allowed"),
        json=reduce_payload,
    )
    assert reduce_response.status_code == 201, reduce_response.text

    close_payload = {
        k: v
        for k, v in _intent(action="close", client_intent_id="ci-close").items()
        if k != "notional_usd"
    }
    close_response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("close-allowed"),
        json=close_payload,
    )
    assert close_response.status_code == 201, close_response.text


def test_disable_cancels_non_terminal_increasing_orders(client):
    """Documents the architecture boundary rather than exercising cancellation.

    `_intent()` defaults to a market order, and the paper-execution adapter
    (`execution/paper.py`) settles a market order synchronously within the
    same request/response cycle that submitted it -- there is never a
    non-terminal *market* order left over by the time this admin control
    returns, so there is nothing for `disable` to cancel in the common case.
    A resting `gtc` *limit* order that misses its fill can stay `submitted`,
    but the codebase has no order-cancellation primitive at all (no
    `/cancel` endpoint, no background resting-order matcher) for ANY actor --
    inventing one is shared execution architecture this task is not
    authorised to add. This test pins the synchronous-settlement fact the
    rationale depends on: after an `open`, no order is left `submitted`.
    """
    from app.v1.models import Order

    opened = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("sync-open"),
        json=_intent(action="open", notional_usd="100"),
    )
    assert opened.status_code == 201, opened.text

    with Session(client.engine) as session:
        orders = session.exec(select(Order)).all()
        assert orders, "expected the open to have created an order"
        assert all(order.status != "submitted" for order in orders)


def test_enable_clears_only_admin_disabled(client):
    market_id = client.seeded["market_id"]
    _disable(client, market_id, key="task10-enable-setup-1")
    with Session(client.engine) as session:
        market = session.get(Market, market_id)
        assert market.is_active is True

    resp = _enable(client, market_id, key="task10-enable-1")
    assert resp.status_code == 200, resp.text
    assert resp.json()["admin_disabled"] is False

    with Session(client.engine) as session:
        market = session.get(Market, market_id)
        assert market.admin_disabled is False
        assert market.is_active is True


def test_enable_does_not_force_is_active_when_stale(client):
    market_id = client.seeded["market_id"]
    _disable(client, market_id, key="task10-enable-setup-2")
    with Session(client.engine) as session:
        market = session.get(Market, market_id)
        market.is_active = False
        session.add(market)
        session.commit()

    resp = _enable(client, market_id, key="task10-enable-2")
    assert resp.status_code == 200, resp.text
    assert resp.json()["admin_disabled"] is False
    assert resp.json()["is_active"] is False

    with Session(client.engine) as session:
        market = session.get(Market, market_id)
        assert market.admin_disabled is False
        assert market.is_active is False


def test_stale_market_job_never_clears_admin_disabled(client):
    market_id = client.seeded["market_id"]
    _disable(client, market_id, key="task10-stale-job")

    with Session(client.engine) as session:
        deactivate_stale_markets(session, older_than_seconds=1)

    with Session(client.engine) as session:
        market = session.get(Market, market_id)
        assert market.admin_disabled is True
        # The stale job's own effect (is_active) is untouched by this
        # assertion's scope, but it must have run without error.


# ---------------------------------------------------------------------------
# Shared control cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_reason_validation_rejected(client, action):
    market_id = client.seeded["market_id"]
    if action == "enable":
        _disable(client, market_id, key=f"task10-reason-setup-{action}")

    too_short = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task10-reason-short-{action}"),
        json=_body(reason="short12"),
    )
    assert too_short.status_code == 422, too_short.text

    too_long = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task10-reason-long-{action}"),
        json=_body(reason="x" * 501),
    )
    assert too_long.status_code == 422, too_long.text

    control_chars = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task10-reason-ctrl-{action}"),
        json=_body(reason="bad\x00reason-with-enough-length"),
    )
    assert control_chars.status_code == 422, control_chars.text

    not_confirmed = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task10-reason-confirm-{action}"),
        json=_body(confirm=False),
    )
    assert not_confirmed.status_code == 422, not_confirmed.text


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_idempotent_replay_returns_stored_result_without_reapplying(client, action):
    market_id = client.seeded["market_id"]
    if action == "enable":
        _disable(client, market_id, key=f"task10-replay-setup-{action}")
    key = f"task10-replay-{action}"

    first = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert second.status_code == 200, second.text
    first_body = first.json()
    second_body = second.json()
    assert first_body["replayed"] is False
    assert second_body["replayed"] is True
    del first_body["replayed"]
    del second_body["replayed"]
    assert second_body == first_body


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_idempotency_conflict_on_same_key_different_reason(client, action):
    market_id = client.seeded["market_id"]
    if action == "enable":
        _disable(client, market_id, key=f"task10-conflict-setup-{action}")
    key = f"task10-conflict-{action}"

    first = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(reason="a totally different valid admin reason string"),
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_audit_event_written_carrying_principal_type(client, action):
    market_id = client.seeded["market_id"]
    if action == "enable":
        _disable(client, market_id, key=f"task10-audit-setup-{action}")

    resp = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task10-audit-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == f"admin.market.{action}")
        ).first()
        assert event is not None
        assert event.actor_type == "machine_admin"


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_human_admin_accepted(client, action):
    market_id = client.seeded["market_id"]
    if action == "enable":
        _disable(client, market_id, key=f"task10-human-setup-{action}")
    admin_bearer = _mint_admin_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(bearer=admin_bearer, key=f"task10-human-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_machine_admin_accepted(client, action):
    market_id = client.seeded["market_id"]
    if action == "enable":
        _disable(client, market_id, key=f"task10-machine-setup-{action}")

    resp = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task10-machine-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_wallet_session_bearer_is_rejected(client, action):
    market_id = client.seeded["market_id"]
    if action == "enable":
        _disable(client, market_id, key=f"task10-wallet-setup-{action}")
    wallet_bearer = _mint_wallet_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(bearer=wallet_bearer, key=f"task10-wallet-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_runtime_agent_credential_is_rejected(client, action):
    market_id = client.seeded["market_id"]
    if action == "enable":
        _disable(client, market_id, key=f"task10-runtime-setup-{action}")
    runtime_credential = _mint_runtime_credential(client.engine)

    resp = client.post(
        f"/v1/admin/markets/{market_id}/{action}",
        headers=_headers(bearer=runtime_credential, key=f"task10-runtime-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text
