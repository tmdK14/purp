"""TDD coverage for admin controls 9-11 (Phase 6 WS2 Task 11): the paired
emergency disable/enable endpoints for the three enforced emergency flags
(`paper_trading_enabled`, `paper_deposits_enabled`, `paper_withdrawals_enabled`).

These are dedicated operator endpoints on top of the Task 7A enforcement
foundation (`emergency_flag_state` / `set_emergency_flag_disabled` in
`feature_flags.py`) -- disable must actually block the real, gated operation
end-to-end; enable must restore the environment baseline and can never
force-enable a flag the environment has disabled.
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
from app.v1.admin_credentials import mint_admin_session
from app.v1.credentials import generate_agent_key
from app.v1.feature_flags import FeatureFlag
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    FeatureFlagOverride,
    TradeIntent,
    User,
    Vault,
    VaultRiskLimits,
)
from app.v1.money import q
from app.v1.vaults import paper_balances

ADMIN_TOKEN = "task11-machine-admin-token"
WALLET = "0x" + "a" * 40
INVESTOR = "0x" + "b2" * 40
VALID_REASON = "operator confirmed this admin action is required"
NOW = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)
DEPOSIT_TOKEN = "task11-investor-token"

RUNTIME_SCOPES = ["market:read", "positions:read", "risk:read", "trade:propose"]

FLAG_SLUGS = {
    "paper_trading": "paper-trading",
    "paper_deposits": "paper-deposits",
    "paper_withdrawals": "paper-withdrawals",
}


def _intent(**overrides) -> dict:
    payload = {
        "client_intent_id": "ci-1",
        "market": "BTC-PERP",
        "action": "open",
        "side": "long",
        "notional_usd": "100",
        "reason": "task 11 flag control test",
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
        "X-Purp-Runtime-Version": "task11-test/1.0",
        "X-Purp-Agent-Version": "1",
        "Idempotency-Key": key,
    }


def _seed_world(engine) -> dict:
    """One world with everything the three real gates need: a runtime
    agent/vault/deployment/credential/market for trade intents (paper
    trading), and an investor wallet session with a fundable paper balance
    for deposits/withdrawals on the same vault.
    """
    with Session(engine) as session:
        user = User(wallet_address=WALLET)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=WALLET,
            owner_wallet_address=WALLET,
            owner_user_id=user.id,
            name="Task11 Cat",
            slug=f"task11-cat-{secrets.token_hex(4)}",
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
            name="Task11 Vault",
            base_asset="USDC",
            mode="paper",
            status="active",
            net_asset_value=Decimal("100000"),
            cash_balance=Decimal("100000"),
            deposits_enabled=True,
            withdrawals_enabled=True,
            minimum_deposit=q(Decimal("10")),
            maximum_deposit_per_user=q(Decimal("5000")),
            capacity=q(Decimal("500000")),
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
            spec_hash="task11-spec",
            owner_address=WALLET,
            idempotency_key="task11-deployment",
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
                timestamp=datetime.now(timezone.utc) - timedelta(seconds=5),
                mark_price=100.0,
                volume_24h=100_000_000.0,
            )
        )

        investor = User(wallet_address=INVESTOR)
        session.add(investor)
        session.flush()
        session.add(
            UserSession(
                address=INVESTOR,
                token_hash=_hash(DEPOSIT_TOKEN),
                scopes="account:read,account:trade",
                expires_at=NOW + timedelta(days=365),
            )
        )
        session.commit()

        paper_balances.credit(
            session, user_id=investor.id, amount=Decimal("10000"),
            entry_type="admin_grant", idempotency_key="task11-seed-grant",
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
    monkeypatch.setattr(settings, "admin_session_pepper", "task11-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "task11-runtime-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(settings, "paper_trading_enabled", True)
    monkeypatch.setattr(settings, "paper_deposits_enabled", True)
    monkeypatch.setattr(settings, "paper_withdrawals_enabled", True)
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})

    seeded = _seed_world(engine)

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app, raise_server_exceptions=False)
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


def _disable(client_, flag: str, *, key: str) -> "TestClient.Response":
    return client_.post(
        f"/v1/admin/flags/{FLAG_SLUGS[flag]}/disable",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )


def _enable(client_, flag: str, *, key: str) -> "TestClient.Response":
    return client_.post(
        f"/v1/admin/flags/{FLAG_SLUGS[flag]}/enable",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )


def _deposit(client_, *, key: str, amount: str = "1000") -> "TestClient.Response":
    return client_.post(
        f"/v1/vaults/{client_.seeded['vault_id']}/deposits",
        headers={"Authorization": f"Bearer {DEPOSIT_TOKEN}", "Idempotency-Key": key},
        json={"amount": amount},
    )


def _withdraw(client_, *, key: str, shares: str = "100") -> "TestClient.Response":
    return client_.post(
        f"/v1/vaults/{client_.seeded['vault_id']}/withdrawals",
        headers={"Authorization": f"Bearer {DEPOSIT_TOKEN}", "Idempotency-Key": key},
        json={"shares": shares},
    )


def _open_intent(client_, *, key: str, client_intent_id: str = "ci-open") -> "TestClient.Response":
    return client_.post(
        "/v1/runtime/trade-intents",
        headers=client_.runtime_headers(key),
        json=_intent(client_intent_id=client_intent_id),
    )


# ---------------------------------------------------------------------------
# Control-specific: disable / enable per flag, response shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("flag", ["paper_trading", "paper_deposits", "paper_withdrawals"])
def test_disable_narrows_effective_and_response_shows_full_state(client, flag):
    resp = _disable(client, flag, key=f"task11-disable-{flag}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["env_baseline"] is True
    assert body["global_override"] is False
    assert body["effective"] is False
    assert body["flag"] == getattr(FeatureFlag, flag.upper()).value
    assert body["action"] == "disable"


@pytest.mark.parametrize("flag", ["paper_trading", "paper_deposits", "paper_withdrawals"])
def test_enable_clears_override_and_restores_env_baseline(client, flag):
    _disable(client, flag, key=f"task11-enable-setup-{flag}")

    resp = _enable(client, flag, key=f"task11-enable-{flag}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["env_baseline"] is True
    assert body["global_override"] is None
    assert body["effective"] is True
    assert body["action"] == "enable"


# ---------------------------------------------------------------------------
# End-to-end: disable via the endpoint actually blocks the real gated
# operation. Proves the endpoint -> Task 7A enforcement chain, not just the
# state readback.
# ---------------------------------------------------------------------------


def test_disable_actually_blocks_paper_deposits(client):
    resp = _disable(client, "paper_deposits", key="task11-deposits-block")
    assert resp.status_code == 200, resp.text

    deposit_resp = _deposit(client, key="task11-deposit-blocked")
    assert deposit_resp.status_code == 409, deposit_resp.text
    assert deposit_resp.json()["code"] == "DEPOSITS_DISABLED"


def test_disable_actually_blocks_paper_withdrawals(client):
    deposited = _deposit(client, key="task11-withdraw-seed")
    assert deposited.status_code == 201, deposited.text

    resp = _disable(client, "paper_withdrawals", key="task11-withdrawals-block")
    assert resp.status_code == 200, resp.text

    withdraw_resp = _withdraw(client, key="task11-withdraw-blocked", shares="1")
    assert withdraw_resp.status_code == 409, withdraw_resp.text
    assert withdraw_resp.json()["code"] == "WITHDRAWALS_DISABLED"


def test_disable_actually_blocks_paper_trading_open_and_increase(client):
    resp = _disable(client, "paper_trading", key="task11-trading-block")
    assert resp.status_code == 200, resp.text

    open_resp = _open_intent(client, key="task11-open-blocked")
    assert open_resp.status_code == 409, open_resp.text
    assert open_resp.json()["code"] == "PAPER_TRADING_DISABLED"

    increase_resp = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("task11-increase-blocked"),
        json=_intent(action="increase", client_intent_id="ci-increase"),
    )
    assert increase_resp.status_code == 409, increase_resp.text
    assert increase_resp.json()["code"] == "PAPER_TRADING_DISABLED"

    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []


def test_enable_cannot_force_enable_env_disabled_flag(client, monkeypatch):
    monkeypatch.setattr(settings, "paper_deposits_enabled", False)

    resp = _enable(client, "paper_deposits", key="task11-force-enable")
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "IDEMPOTENCY_CONFLICT"

    deposit_resp = _deposit(client, key="task11-force-enable-deposit")
    assert deposit_resp.status_code == 409, deposit_resp.text
    assert deposit_resp.json()["code"] == "DEPOSITS_DISABLED"


# ---------------------------------------------------------------------------
# Shared control cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_reason_validation_rejected(client, action):
    if action == "enable":
        _disable(client, "paper_trading", key=f"task11-reason-setup-{action}")

    too_short = client.post(
        f"/v1/admin/flags/paper-trading/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task11-reason-short-{action}"),
        json=_body(reason="short12"),
    )
    assert too_short.status_code == 422, too_short.text

    too_long = client.post(
        f"/v1/admin/flags/paper-trading/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task11-reason-long-{action}"),
        json=_body(reason="x" * 501),
    )
    assert too_long.status_code == 422, too_long.text

    control_chars = client.post(
        f"/v1/admin/flags/paper-trading/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task11-reason-ctrl-{action}"),
        json=_body(reason="bad\x00reason-with-enough-length"),
    )
    assert control_chars.status_code == 422, control_chars.text

    not_confirmed = client.post(
        f"/v1/admin/flags/paper-trading/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task11-reason-confirm-{action}"),
        json=_body(confirm=False),
    )
    assert not_confirmed.status_code == 422, not_confirmed.text


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_human_admin_accepted(client, action):
    if action == "enable":
        _disable(client, "paper_trading", key=f"task11-human-setup-{action}")
    admin_bearer = _mint_admin_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/flags/paper-trading/{action}",
        headers=_headers(bearer=admin_bearer, key=f"task11-human-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_machine_admin_accepted(client, action):
    if action == "enable":
        _disable(client, "paper_trading", key=f"task11-machine-setup-{action}")

    resp = client.post(
        f"/v1/admin/flags/paper-trading/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task11-machine-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_wallet_session_bearer_is_rejected(client, action):
    if action == "enable":
        _disable(client, "paper_trading", key=f"task11-wallet-setup-{action}")
    wallet_bearer = _mint_wallet_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/flags/paper-trading/{action}",
        headers=_headers(bearer=wallet_bearer, key=f"task11-wallet-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text


def test_runtime_credential_cannot_alter_overrides(client):
    """Owner test #7: a runtime agent credential must be rejected on the
    dedicated flag endpoints, for either action."""
    runtime_credential = _mint_runtime_credential(client.engine)

    disable_resp = client.post(
        "/v1/admin/flags/paper-trading/disable",
        headers=_headers(bearer=runtime_credential, key="task11-runtime-disable"),
        json=_body(),
    )
    assert disable_resp.status_code in (401, 403), disable_resp.text

    _disable(client, "paper_trading", key="task11-runtime-enable-setup")
    enable_resp = client.post(
        "/v1/admin/flags/paper-trading/enable",
        headers=_headers(bearer=runtime_credential, key="task11-runtime-enable"),
        json=_body(),
    )
    assert enable_resp.status_code in (401, 403), enable_resp.text


def test_disable_command_safely_replays(client):
    """Owner test #8: same Idempotency-Key replay returns the stored result,
    no double-apply."""
    key = "task11-replay-disable"

    first = client.post(
        "/v1/admin/flags/paper-trading/disable",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        "/v1/admin/flags/paper-trading/disable",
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

    with Session(client.engine) as session:
        events = session.exec(
            select(AuditEvent).where(AuditEvent.action == "admin.flag.paper_trading.disable")
        ).all()
        assert len(events) == 1


def test_same_key_different_action_returns_idempotency_conflict(client):
    """Owner test #9: same Idempotency-Key, disable vs enable, must yield
    IDEMPOTENCY_CONFLICT -- the framework's canonical hash includes the
    action, so a same-key-different-action is never silently coalesced."""
    key = "task11-conflict-key"

    disable_resp = client.post(
        "/v1/admin/flags/paper-trading/disable",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert disable_resp.status_code == 200, disable_resp.text

    enable_resp = client.post(
        "/v1/admin/flags/paper-trading/enable",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert enable_resp.status_code == 409, enable_resp.text
    assert enable_resp.json()["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_audit_event_written_carrying_principal_type(client, action):
    if action == "enable":
        _disable(client, "paper_trading", key=f"task11-audit-setup-{action}")

    resp = client.post(
        f"/v1/admin/flags/paper-trading/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task11-audit-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == f"admin.flag.paper_trading.{action}")
        ).first()
        assert event is not None
        assert event.actor_type == "machine_admin"


def test_generic_feature_flags_endpoint_is_machine_admin_only(client):
    """Owner test #12: the generic `PUT /v1/admin/feature-flags` (Task 3)
    rejects a human-admin AdminSession bearer -- this task does not change
    that endpoint, only asserts it."""
    admin_bearer = _mint_admin_bearer(client.engine)

    resp = client.put(
        "/v1/admin/feature-flags",
        headers=_headers(bearer=admin_bearer, key="task11-generic-human"),
        json={"flag": "paper_trading_enabled", "enabled": False},
    )
    assert resp.status_code in (401, 403), resp.text

    machine_resp = client.put(
        "/v1/admin/feature-flags",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task11-generic-machine"),
        json={"flag": "paper_trading_enabled", "enabled": False},
    )
    assert machine_resp.status_code == 200, machine_resp.text


# ---------------------------------------------------------------------------
# Atomicity (WS2 controls 9-11 atomicity fix): the override mutation, its
# `feature_flag.override`/`feature_flag.override.cleared` audit event, the
# framework's own `admin.flag.*` audit event, and the idempotency completion
# must all commit as ONE transaction. `set_feature_override`/
# `_clear_global_override` used to call `session.commit()` from *inside*
# `apply()`, which would durably persist the override even if a later step
# (the framework's own audit write or idempotency completion) then failed.
# These tests crash-simulate both boundaries and assert both-or-neither.
# ---------------------------------------------------------------------------


def _global_override(session: Session, flag: FeatureFlag) -> FeatureFlagOverride | None:
    return session.exec(
        select(FeatureFlagOverride).where(
            FeatureFlagOverride.flag_name == flag.value,
            FeatureFlagOverride.subject_type == "global",
            FeatureFlagOverride.subject_id == "*",
        )
    ).first()


def test_disable_crash_after_mutation_before_audit_persists_nothing(client, monkeypatch):
    """Failure AFTER the flag-override mutation but BEFORE the framework's
    own audit write must leave NO override persisted."""
    import app.v1.admin_controls as admin_controls_module

    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated crash between apply() and audit write")

    monkeypatch.setattr(admin_controls_module, "record_audit_event", boom)

    resp = _disable(client, "paper_trading", key="task11-crash-mutation-audit")
    assert resp.status_code == 500, resp.text

    with Session(client.engine) as session:
        assert _global_override(session, FeatureFlag.PAPER_TRADING) is None, (
            "the override must not survive an aborted commit"
        )
        events = session.exec(
            select(AuditEvent).where(
                AuditEvent.action.in_(["feature_flag.override", "admin.flag.paper_trading.disable"])
            )
        ).all()
        assert events == [], "no audit event may be persisted without a matching commit"


def test_disable_crash_after_audit_before_idempotency_persists_nothing(client, monkeypatch):
    """Failure AFTER the audit write but BEFORE idempotency completion must
    leave NEITHER the mutation NOR the audit event persisted."""
    import app.v1.admin_controls as admin_controls_module

    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated crash between audit write and idempotency completion")

    monkeypatch.setattr(admin_controls_module, "complete_idempotency", boom)

    resp = _disable(client, "paper_trading", key="task11-crash-audit-idempotency")
    assert resp.status_code == 500, resp.text

    with Session(client.engine) as session:
        assert _global_override(session, FeatureFlag.PAPER_TRADING) is None, (
            "the override must not survive an aborted commit"
        )
        events = session.exec(
            select(AuditEvent).where(
                AuditEvent.action.in_(["feature_flag.override", "admin.flag.paper_trading.disable"])
            )
        ).all()
        assert events == [], "no audit event may be persisted without idempotency completion"


def test_enable_crash_after_mutation_before_audit_persists_nothing(client, monkeypatch):
    """Same both-or-neither guarantee for the enable/clear path."""
    _disable(client, "paper_trading", key="task11-crash-enable-setup")

    import app.v1.admin_controls as admin_controls_module

    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated crash between apply() and audit write")

    monkeypatch.setattr(admin_controls_module, "record_audit_event", boom)

    resp = _enable(client, "paper_trading", key="task11-crash-enable-mutation-audit")
    assert resp.status_code == 500, resp.text

    with Session(client.engine) as session:
        override = _global_override(session, FeatureFlag.PAPER_TRADING)
        assert override is not None and override.enabled is False, (
            "the earlier disable's override must remain untouched by the aborted clear"
        )
        events = session.exec(
            select(AuditEvent).where(
                AuditEvent.action.in_(
                    ["feature_flag.override.cleared", "admin.flag.paper_trading.enable"]
                )
            )
        ).all()
        assert events == [], "no clear audit event may be persisted without a matching commit"
