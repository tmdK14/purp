"""TDD coverage for admin controls 3-4 (Phase 6 WS2 Task 7): vault deposits close/open.

Close must block a real deposit attempt on that vault. Open must report both
the vault-local `deposits_enabled` value and the effective (both-gates)
availability, and must never make deposits look available when the global
`paper_deposits_enabled` feature flag is off.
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
from app.models import AgentDeployment, AuditEvent, StrategyAgent, UserSession
from app.services import queries
from app.services.auth import _hash
from app.v1 import admin_routes
from app.v1.admin_credentials import mint_admin_session
from app.v1.credentials import generate_agent_key
from app.v1.feature_flags import FeatureFlag, set_emergency_flag_disabled, set_feature_override
from app.v1.models import AgentApiKey, AgentVersion, IdempotencyRecord, User, Vault
from app.v1.money import q

ADMIN_TOKEN = "task7-machine-admin-token"
WALLET = "0x" + "a" * 40
INVESTOR = "0x" + "b2" * 40
VALID_REASON = "operator confirmed this admin action is required"
NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)


def _market_row(price: str = "100") -> dict:
    return {
        "symbol": "BTC-PERP",
        "market_id": "paper:BTC-PERP",
        "venue_slug": "paper",
        "price": Decimal(price),
        "age_seconds": 0.0,
        "stale": False,
        "timestamp": NOW,
        "orderbook_timestamp": NOW,
        "orderbook_age_seconds": 0.0,
        "best_bid": Decimal(price) - Decimal("0.5"),
        "best_ask": Decimal(price) + Decimal("0.5"),
        "spread_bps": Decimal("1"),
        "volume_24h": Decimal("10000000"),
        "funding_rate": Decimal("0.0001"),
    }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "task7-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "task7-runtime-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "paper_deposits_enabled", True)

    snapshot = queries.RowsCacheSnapshot(rows=[_market_row()], age_seconds=0.0, generation=1)
    monkeypatch.setattr(queries, "get_rows_snapshot", lambda session: snapshot)

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    value = TestClient(app, raise_server_exceptions=False)
    value.engine = engine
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


def _get_or_create_user(session: Session, wallet: str) -> User:
    existing = session.exec(select(User).where(User.wallet_address == wallet)).first()
    if existing is not None:
        return existing
    user = User(wallet_address=wallet)
    session.add(user)
    session.flush()
    return user


def _mint_runtime_credential(engine) -> str:
    with Session(engine) as session:
        user = _get_or_create_user(session, WALLET)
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


def _seed_vault(engine, *, deposits_enabled: bool) -> int:
    with Session(engine) as session:
        user = _get_or_create_user(session, WALLET)
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name="Task7 Agent", slug=f"task7-agent-{secrets.token_hex(4)}",
            status="paper",
        )
        session.add(agent)
        session.flush()
        vault = Vault(
            agent_id=agent.id, name="Task7 Vault", mode="paper", status="active",
            deposits_enabled=deposits_enabled, withdrawals_enabled=True,
            minimum_deposit=q(Decimal("10")),
            maximum_deposit_per_user=q(Decimal("5000")),
            capacity=q(Decimal("100000")),
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        session.commit()
        return vault.id


def _headers(*, admin_token: str | None = None, bearer: str | None = None, key: str) -> dict[str, str]:
    headers = {"Idempotency-Key": key}
    if admin_token is not None:
        headers["X-Admin-Token"] = admin_token
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    return headers


def _body(reason: str = VALID_REASON, confirm: bool = True) -> dict:
    return {"reason": reason, "confirm": confirm}


def _investor_deposit_attempt(client, vault_id: int, *, key: str):
    raw = "investor-" + secrets.token_urlsafe(24)
    with Session(client.engine) as session:
        user = _get_or_create_user(session, INVESTOR)
        session.add(UserSession(
            address=INVESTOR, token_hash=_hash(raw),
            scopes="account:read,account:trade",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        ))
        session.flush()
        from app.v1.vaults import paper_balances

        paper_balances.credit(
            session, user_id=user.id, amount=Decimal("10000"),
            entry_type="admin_grant", idempotency_key=f"seed-{key}",
        )
        session.commit()

    return client.post(
        f"/v1/vaults/{vault_id}/deposits",
        headers={"Authorization": f"Bearer {raw}", "Idempotency-Key": key},
        json={"amount": "100"},
    )


# ---------------------------------------------------------------------------
# Control-specific: deposits close / open
# ---------------------------------------------------------------------------


def test_close_then_deposit_attempt_is_rejected(client):
    vault_id = _seed_vault(client.engine, deposits_enabled=True)

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/close",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task7-close-1"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["deposits_enabled"] is False

    with Session(client.engine) as session:
        vault = session.get(Vault, vault_id)
        assert vault.deposits_enabled is False

    deposit_resp = _investor_deposit_attempt(client, vault_id, key="task7-deposit-after-close")
    assert deposit_resp.status_code == 409, deposit_resp.text
    assert deposit_resp.json()["code"] == "DEPOSITS_DISABLED"


def test_open_returns_local_and_effective_availability(client):
    vault_id = _seed_vault(client.engine, deposits_enabled=False)

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/open",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task7-open-1"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deposits_enabled"] is True
    assert body["effective_deposits_available"] is True

    with Session(client.engine) as session:
        vault = session.get(Vault, vault_id)
        assert vault.deposits_enabled is True


def test_open_does_not_override_global_deposits_disabled(client):
    vault_id = _seed_vault(client.engine, deposits_enabled=False)

    with Session(client.engine) as session:
        state = set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=True,
            actor_id="test-setup",
            idempotency_key="task7-global-off",
            config=settings,
        )
        assert state.effective is False

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/open",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task7-open-global-off"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deposits_enabled"] is True
    assert body["effective_deposits_available"] is False

    with Session(client.engine) as session:
        vault = session.get(Vault, vault_id)
        assert vault.deposits_enabled is True


def test_open_effective_availability_matches_real_deposit_gate(client):
    """Reproduction test for the High finding: the admin `open` response's
    `effective_deposits_available` must be computed with the SAME resolver
    (`emergency_flag_state`) the real deposit gate enforces, so the admin
    display can never diverge from real enforcement.

    Before this fix, `_effective_deposits_available` used
    `resolve_feature_flag` with an agent-scoped `FeatureContext`, which honors
    a PER-AGENT database override. The real gate (`_validate_deposit`) uses
    `emergency_flag_state`, which enforces ONLY the env baseline and the
    GLOBAL override -- it does not consult per-agent overrides at all. So a
    per-agent override disabling PAPER_DEPOSITS made the admin display say
    "unavailable" while a real deposit on that same vault still succeeded --
    exactly the High finding. This test disables PAPER_DEPOSITS for the
    vault's agent only (not globally), opens the vault via the admin
    control, and asserts the admin display and a real deposit attempt now
    agree (both available, matching the emergency-flag-only real gate).
    """
    vault_id = _seed_vault(client.engine, deposits_enabled=False)

    with Session(client.engine) as session:
        vault = session.get(Vault, vault_id)
        agent_id = vault.agent_id
        set_feature_override(
            session,
            flag=FeatureFlag.PAPER_DEPOSITS,
            subject_type="agent",
            subject_id=str(agent_id),
            enabled=False,
            actor_id="test-setup",
            idempotency_key="task7-repro-agent-override-off",
        )

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/open",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task7-repro-open"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deposits_enabled"] is True
    # The real gate ignores per-agent overrides, so a real deposit succeeds --
    # the admin display must agree, not report "unavailable".
    assert body["effective_deposits_available"] is True

    deposit_resp = _investor_deposit_attempt(client, vault_id, key="task7-repro-deposit")
    assert deposit_resp.status_code == 201, deposit_resp.text


def test_open_reports_unavailable_when_global_emergency_override_disabled(client):
    """Companion coverage: a GLOBAL emergency override (the one the real gate
    DOES enforce) must still make the admin display report unavailable, and a
    real deposit attempt must still be rejected.
    """
    vault_id = _seed_vault(client.engine, deposits_enabled=False)

    with Session(client.engine) as session:
        state = set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=True,
            actor_id="test-setup",
            idempotency_key="task7-global-off",
            config=settings,
        )
        assert state.effective is False

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/open",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task7-open-global-off-2"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deposits_enabled"] is True
    assert body["effective_deposits_available"] is False

    deposit_resp = _investor_deposit_attempt(client, vault_id, key="task7-global-off-deposit")
    assert deposit_resp.status_code == 409, deposit_resp.text
    assert deposit_resp.json()["code"] == "DEPOSITS_DISABLED"


def test_close_is_idempotent(client):
    vault_id = _seed_vault(client.engine, deposits_enabled=True)
    key = "task7-close-idempotent"

    first = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/close",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text
    assert first.json()["replayed"] is False

    second = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/close",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert second.status_code == 200, second.text
    assert second.json()["replayed"] is True
    first_body = first.json()
    second_body = second.json()
    del first_body["replayed"]
    del second_body["replayed"]
    assert first_body == second_body

    with Session(client.engine) as session:
        vault = session.get(Vault, vault_id)
        assert vault.deposits_enabled is False


# ---------------------------------------------------------------------------
# Shared control cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["close", "open"])
def test_reason_validation_rejected(client, action):
    vault_id = _seed_vault(client.engine, deposits_enabled=(action == "close"))

    too_short = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task7-reason-short-{action}"),
        json=_body(reason="short12"),
    )
    assert too_short.status_code == 422, too_short.text

    too_long = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task7-reason-long-{action}"),
        json=_body(reason="x" * 501),
    )
    assert too_long.status_code == 422, too_long.text

    control_chars = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task7-reason-ctrl-{action}"),
        json=_body(reason="bad\x00reason-with-enough-length"),
    )
    assert control_chars.status_code == 422, control_chars.text

    not_confirmed = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task7-reason-confirm-{action}"),
        json=_body(confirm=False),
    )
    assert not_confirmed.status_code == 422, not_confirmed.text


@pytest.mark.parametrize("action", ["close", "open"])
def test_idempotent_replay_returns_stored_result_without_reapplying(client, action):
    vault_id = _seed_vault(client.engine, deposits_enabled=(action == "close"))
    key = f"task7-replay-{action}"

    first = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    with Session(client.engine) as session:
        updated_after_first = session.get(Vault, vault_id).updated_at

    second = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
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
        updated_after_second = session.get(Vault, vault_id).updated_at
    assert updated_after_second == updated_after_first


@pytest.mark.parametrize("action", ["close", "open"])
def test_idempotency_conflict_on_same_key_different_reason(client, action):
    vault_id = _seed_vault(client.engine, deposits_enabled=(action == "close"))
    key = f"task7-conflict-{action}"

    first = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(reason="a totally different valid admin reason string"),
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("action", ["close", "open"])
def test_audit_event_written_carrying_principal_type(client, action):
    vault_id = _seed_vault(client.engine, deposits_enabled=(action == "close"))

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task7-audit-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == f"admin.vault.deposits_{action}")
        ).first()
        assert event is not None
        assert event.actor_type == "machine_admin"


@pytest.mark.parametrize("action", ["close", "open"])
def test_human_admin_accepted(client, action):
    vault_id = _seed_vault(client.engine, deposits_enabled=(action == "close"))
    admin_bearer = _mint_admin_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(bearer=admin_bearer, key=f"task7-human-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["close", "open"])
def test_machine_admin_accepted(client, action):
    vault_id = _seed_vault(client.engine, deposits_enabled=(action == "close"))

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task7-machine-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["close", "open"])
def test_wallet_session_bearer_is_rejected(client, action):
    vault_id = _seed_vault(client.engine, deposits_enabled=(action == "close"))
    wallet_bearer = _mint_wallet_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(bearer=wallet_bearer, key=f"task7-wallet-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text


@pytest.mark.parametrize("action", ["close", "open"])
def test_runtime_agent_credential_is_rejected(client, action):
    vault_id = _seed_vault(client.engine, deposits_enabled=(action == "close"))
    runtime_credential = _mint_runtime_credential(client.engine)

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/deposits/{action}",
        headers=_headers(bearer=runtime_credential, key=f"task7-runtime-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text
