"""TDD coverage for admin controls 5a/5b (Phase 6 WS2 Task 8): vault close-only
manual SET / CLEAR, with source-aware release.

`set` records manual provenance on `VaultRiskState` (`close_only_manual_set_at`
/ `close_only_manual_actor`) and locks the vault close-only via the shared
`enter_close_only` precedence engine (`manual` reason). `clear` releases only
the manual source: if a strictly stronger reason (only `drawdown` outranks
`manual`) has already taken over `close_only_reason`, clearing manual must
leave that untouched. If `close_only_reason` is still `manual` itself, `clear`
re-derives whether a weaker reason (`disconnected`, `daily_loss`) is
independently still active -- because `enter_close_only`'s monotonic-severity
rule never let a weaker concurrent breach record its own reason while manual
was on file -- and keeps the vault close-only under that surviving reason.
Only when manual was the sole source does the vault actually leave
close-only.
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
from app.services.auth import _hash
from app.v1.admin_credentials import mint_admin_session
from app.v1.credentials import generate_agent_key
from app.v1.models import AgentApiKey, AgentVersion, User, Vault, VaultRiskLimits, VaultRiskState
from app.v1.money import q
from app.v1.risk.state import ensure_risk_state, enter_close_only

ADMIN_TOKEN = "task8-machine-admin-token"
WALLET = "0x" + "a" * 40
VALID_REASON = "operator confirmed this admin action is required"


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "task8-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "task8-runtime-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")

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
            idempotency_key="runtime-cred-deploy", mode="restricted_live", environment="restricted_live",
            status="running",
        )
        session.add(deployment)
        session.flush()
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id, deployment_id=deployment.id, key_prefix=generated.prefix,
            key_hash=generated.digest, scopes=["market:read", "heartbeat:write"],
            environment="restricted_live", digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        return generated.plaintext


def _seed_vault(engine, *, deployment_status: str = "running") -> tuple[int, int, int]:
    """Seed an agent + one deployment + vault. Returns (vault_id, agent_id, deployment_id)."""
    with Session(engine) as session:
        user = _get_or_create_user(session, WALLET)
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name="Task8 Agent", slug=f"task8-agent-{secrets.token_hex(4)}",
            status="restricted_live",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(agent_id=agent.id, version_number=1)
        session.add(version)
        session.flush()
        deployment = AgentDeployment(
            agent_id=agent.id, route_version_id=None, agent_version_id=version.id,
            spec_hash="task8-spec", owner_address=WALLET,
            idempotency_key=f"task8-deploy-{secrets.token_hex(4)}", mode="restricted_live",
            environment="restricted_live", status=deployment_status,
        )
        session.add(deployment)
        session.flush()
        vault = Vault(
            agent_id=agent.id, name="Task8 Vault", mode="restricted_live", status="active",
            deposits_enabled=True, withdrawals_enabled=True,
            minimum_deposit=q(Decimal("10")),
            maximum_deposit_per_user=q(Decimal("5000")),
            capacity=q(Decimal("100000")),
            net_asset_value=q(Decimal("1000")),
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        session.commit()
        return vault.id, agent.id, deployment.id


def _headers(*, admin_token: str | None = None, bearer: str | None = None, key: str) -> dict[str, str]:
    headers = {"Idempotency-Key": key}
    if admin_token is not None:
        headers["X-Admin-Token"] = admin_token
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    return headers


def _body(reason: str = VALID_REASON, confirm: bool = True) -> dict:
    return {"reason": reason, "confirm": confirm}


def _set_manual(client, vault_id: int, *, key: str):
    return client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/set",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )


def _clear_manual(client, vault_id: int, *, key: str):
    return client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/clear",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )


def _get_state(engine, vault_id: int) -> VaultRiskState:
    with Session(engine) as session:
        return session.get(VaultRiskState, vault_id)


# ---------------------------------------------------------------------------
# Control-specific: manual close-only set / source-aware clear
# ---------------------------------------------------------------------------


def test_set_manual_close_only(client):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)

    resp = _set_manual(client, vault_id, key="task8-set-1")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["close_only"] is True
    assert body["close_only_reason"] == "manual"
    assert body["requires_manual_reset"] is True
    assert body["close_only_manual_actor"] == "machine_admin"

    state = _get_state(client.engine, vault_id)
    assert state.close_only is True
    assert state.close_only_reason == "manual"
    assert state.requires_manual_reset is True
    assert state.close_only_manual_set_at is not None
    assert state.close_only_manual_actor == "machine_admin"


def test_clear_manual_does_not_clear_drawdown_lock(client):
    vault_id, agent_id, deployment_id = _seed_vault(client.engine)

    set_resp = _set_manual(client, vault_id, key="task8-drawdown-set")
    assert set_resp.status_code == 200, set_resp.text

    with Session(client.engine) as session:
        vault = session.get(Vault, vault_id)
        state = ensure_risk_state(session, vault)
        enter_close_only(
            session, state, reason="drawdown", requires_manual_reset=True,
            agent_id=agent_id, deployment_id=deployment_id,
            detail={"nav": "500", "peak_nav": "1000"},
        )
        session.commit()

    clear_resp = _clear_manual(client, vault_id, key="task8-drawdown-clear")
    assert clear_resp.status_code == 200, clear_resp.text
    body = clear_resp.json()
    assert body["close_only"] is True
    assert body["close_only_reason"] == "drawdown"
    assert body["requires_manual_reset"] is True

    state = _get_state(client.engine, vault_id)
    assert state.close_only is True
    assert state.close_only_reason == "drawdown"
    assert state.requires_manual_reset is True
    assert state.close_only_manual_set_at is None
    assert state.close_only_manual_actor is None


def test_clear_manual_does_not_clear_disconnect_lock(client):
    vault_id, agent_id, deployment_id = _seed_vault(client.engine, deployment_status="disconnected")

    set_resp = _set_manual(client, vault_id, key="task8-disconnect-set")
    assert set_resp.status_code == 200, set_resp.text

    clear_resp = _clear_manual(client, vault_id, key="task8-disconnect-clear")
    assert clear_resp.status_code == 200, clear_resp.text
    body = clear_resp.json()
    assert body["close_only"] is True
    assert body["close_only_reason"] == "disconnected"
    assert body["requires_manual_reset"] is False

    state = _get_state(client.engine, vault_id)
    assert state.close_only is True
    assert state.close_only_reason == "disconnected"
    assert state.close_only_manual_set_at is None
    assert state.close_only_manual_actor is None


def _seed_vault_two_deployments(
    engine, *, old_status: str, current_status: str,
) -> tuple[int, int, int, int]:
    """Seed an agent with TWO deployments (an old one and a newer/current one)
    plus a vault. Returns (vault_id, agent_id, old_deployment_id, current_deployment_id).
    """
    with Session(engine) as session:
        user = _get_or_create_user(session, WALLET)
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name="Task8 Multi-Deployment Agent",
            slug=f"task8-multi-agent-{secrets.token_hex(4)}",
            status="restricted_live",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(agent_id=agent.id, version_number=1)
        session.add(version)
        session.flush()

        old_deployment = AgentDeployment(
            agent_id=agent.id, route_version_id=None, agent_version_id=version.id,
            spec_hash="task8-old-spec", owner_address=WALLET,
            idempotency_key=f"task8-old-deploy-{secrets.token_hex(4)}", mode="restricted_live",
            environment="restricted_live", status=old_status,
        )
        session.add(old_deployment)
        session.flush()

        current_deployment = AgentDeployment(
            agent_id=agent.id, route_version_id=None, agent_version_id=version.id,
            spec_hash="task8-current-spec", owner_address=WALLET,
            idempotency_key=f"task8-current-deploy-{secrets.token_hex(4)}", mode="restricted_live",
            environment="restricted_live", status=current_status,
        )
        session.add(current_deployment)
        session.flush()

        vault = Vault(
            agent_id=agent.id, name="Task8 Multi-Deployment Vault", mode="restricted_live", status="active",
            deposits_enabled=True, withdrawals_enabled=True,
            minimum_deposit=q(Decimal("10")),
            maximum_deposit_per_user=q(Decimal("5000")),
            capacity=q(Decimal("100000")),
            net_asset_value=q(Decimal("1000")),
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        session.commit()
        assert old_deployment.id < current_deployment.id
        return vault.id, agent.id, old_deployment.id, current_deployment.id


def test_clear_manual_does_not_clear_disconnect_lock_with_multiple_deployments(client):
    """Regression: reconstructing `disconnected` on clear must check ALL of
    the agent's deployments, not just the oldest one. The agent here has an
    OLD deployment that is *not* disconnected and a CURRENT (newest)
    deployment that *is* disconnected -- an oldest-first reconstruction would
    wrongly conclude nothing is disconnected and falsely release the vault.
    """
    vault_id, agent_id, old_deployment_id, current_deployment_id = _seed_vault_two_deployments(
        client.engine, old_status="stopped", current_status="disconnected",
    )

    set_resp = _set_manual(client, vault_id, key="task8-multi-disconnect-set")
    assert set_resp.status_code == 200, set_resp.text

    clear_resp = _clear_manual(client, vault_id, key="task8-multi-disconnect-clear")
    assert clear_resp.status_code == 200, clear_resp.text
    body = clear_resp.json()
    assert body["close_only"] is True
    assert body["close_only_reason"] == "disconnected"
    assert body["requires_manual_reset"] is False

    state = _get_state(client.engine, vault_id)
    assert state.close_only is True
    assert state.close_only_reason == "disconnected"
    assert state.requires_manual_reset is False
    assert state.close_only_manual_set_at is None
    assert state.close_only_manual_actor is None


def test_set_manual_close_only_rejects_agent_with_no_deployment(client):
    """Precondition: a vault whose agent has zero deployments must not reach
    `enter_close_only` with a fabricated `deployment_id=0` -- that is not a
    valid foreign key and would 500 on Postgres. It must be rejected with a
    clean 4xx instead.
    """
    with Session(client.engine) as session:
        user = _get_or_create_user(session, WALLET)
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name="Task8 No-Deployment Agent",
            slug=f"task8-no-deploy-agent-{secrets.token_hex(4)}",
            status="restricted_live",
        )
        session.add(agent)
        session.flush()
        vault = Vault(
            agent_id=agent.id, name="Task8 No-Deployment Vault", mode="restricted_live", status="active",
            deposits_enabled=True, withdrawals_enabled=True,
            minimum_deposit=q(Decimal("10")),
            maximum_deposit_per_user=q(Decimal("5000")),
            capacity=q(Decimal("100000")),
            net_asset_value=q(Decimal("1000")),
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        session.commit()
        vault_id = vault.id

    resp = _set_manual(client, vault_id, key="task8-no-deployment-set")
    assert resp.status_code < 500, resp.text
    assert 400 <= resp.status_code < 500, resp.text


def test_clear_manual_does_not_clear_daily_loss_lock(client):
    vault_id, agent_id, deployment_id = _seed_vault(client.engine)

    with Session(client.engine) as session:
        vault = session.get(Vault, vault_id)
        session.add(VaultRiskLimits(vault_id=vault_id, max_daily_loss_pct=Decimal("0.10")))
        state = ensure_risk_state(session, vault)
        state.day_start_nav = q(Decimal("1000"))
        session.add(state)
        vault.net_asset_value = q(Decimal("850"))  # 15% down, breaches the 10% cap
        session.add(vault)
        session.commit()

    set_resp = _set_manual(client, vault_id, key="task8-dailyloss-set")
    assert set_resp.status_code == 200, set_resp.text

    clear_resp = _clear_manual(client, vault_id, key="task8-dailyloss-clear")
    assert clear_resp.status_code == 200, clear_resp.text
    body = clear_resp.json()
    assert body["close_only"] is True
    assert body["close_only_reason"] == "daily_loss"
    assert body["requires_manual_reset"] is False

    state = _get_state(client.engine, vault_id)
    assert state.close_only is True
    assert state.close_only_reason == "daily_loss"
    assert state.close_only_manual_set_at is None


def test_clear_manual_when_only_source_releases_close_only(client):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)

    set_resp = _set_manual(client, vault_id, key="task8-sole-set")
    assert set_resp.status_code == 200, set_resp.text

    clear_resp = _clear_manual(client, vault_id, key="task8-sole-clear")
    assert clear_resp.status_code == 200, clear_resp.text
    body = clear_resp.json()
    assert body["close_only"] is False
    assert body["close_only_reason"] == ""
    assert body["requires_manual_reset"] is False

    state = _get_state(client.engine, vault_id)
    assert state.close_only is False
    assert state.close_only_reason == ""
    assert state.requires_manual_reset is False
    assert state.close_only_manual_set_at is None
    assert state.close_only_manual_actor is None


def test_clear_is_idempotent(client):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)
    key = "task8-clear-idempotent"

    set_resp = _set_manual(client, vault_id, key="task8-idempotent-set")
    assert set_resp.status_code == 200, set_resp.text

    first = _clear_manual(client, vault_id, key=key)
    assert first.status_code == 200, first.text
    assert first.json()["replayed"] is False

    second = _clear_manual(client, vault_id, key=key)
    assert second.status_code == 200, second.text
    assert second.json()["replayed"] is True

    first_body = first.json()
    second_body = second.json()
    del first_body["replayed"]
    del second_body["replayed"]
    assert first_body == second_body

    state = _get_state(client.engine, vault_id)
    assert state.close_only is False


# ---------------------------------------------------------------------------
# Shared control cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["set", "clear"])
def test_reason_validation_rejected(client, action):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)
    if action == "clear":
        assert _set_manual(client, vault_id, key=f"task8-reason-precondition-{action}").status_code == 200

    too_short = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task8-reason-short-{action}"),
        json=_body(reason="short12"),
    )
    assert too_short.status_code == 422, too_short.text

    too_long = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task8-reason-long-{action}"),
        json=_body(reason="x" * 501),
    )
    assert too_long.status_code == 422, too_long.text

    control_chars = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task8-reason-ctrl-{action}"),
        json=_body(reason="bad\x00reason-with-enough-length"),
    )
    assert control_chars.status_code == 422, control_chars.text

    not_confirmed = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task8-reason-confirm-{action}"),
        json=_body(confirm=False),
    )
    assert not_confirmed.status_code == 422, not_confirmed.text


@pytest.mark.parametrize("action", ["set", "clear"])
def test_idempotent_replay_returns_stored_result_without_reapplying(client, action):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)
    if action == "clear":
        assert _set_manual(client, vault_id, key=f"task8-replay-precondition-{action}").status_code == 200

    key = f"task8-replay-{action}"
    first = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    with Session(client.engine) as session:
        updated_after_first = session.get(VaultRiskState, vault_id).updated_at

    second = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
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
        updated_after_second = session.get(VaultRiskState, vault_id).updated_at
    assert updated_after_second == updated_after_first


@pytest.mark.parametrize("action", ["set", "clear"])
def test_idempotency_conflict_on_same_key_different_reason(client, action):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)
    if action == "clear":
        assert _set_manual(client, vault_id, key=f"task8-conflict-precondition-{action}").status_code == 200

    key = f"task8-conflict-{action}"
    first = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(reason="a totally different valid admin reason string"),
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("action", ["set", "clear"])
def test_audit_event_written_carrying_principal_type(client, action):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)
    if action == "clear":
        assert _set_manual(client, vault_id, key=f"task8-audit-precondition-{action}").status_code == 200

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task8-audit-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == f"admin.vault.close_only.{action}")
        ).first()
        assert event is not None
        assert event.actor_type == "machine_admin"


@pytest.mark.parametrize("action", ["set", "clear"])
def test_human_admin_accepted(client, action):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)
    admin_bearer = _mint_admin_bearer(client.engine)
    if action == "clear":
        assert _set_manual(client, vault_id, key=f"task8-human-precondition-{action}").status_code == 200

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(bearer=admin_bearer, key=f"task8-human-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["set", "clear"])
def test_machine_admin_accepted(client, action):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)
    if action == "clear":
        assert _set_manual(client, vault_id, key=f"task8-machine-precondition-{action}").status_code == 200

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task8-machine-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["set", "clear"])
def test_wallet_session_bearer_is_rejected(client, action):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)
    wallet_bearer = _mint_wallet_bearer(client.engine)
    if action == "clear":
        assert _set_manual(client, vault_id, key=f"task8-wallet-precondition-{action}").status_code == 200

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(bearer=wallet_bearer, key=f"task8-wallet-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text


@pytest.mark.parametrize("action", ["set", "clear"])
def test_runtime_agent_credential_is_rejected(client, action):
    vault_id, _agent_id, _deployment_id = _seed_vault(client.engine)
    runtime_credential = _mint_runtime_credential(client.engine)
    if action == "clear":
        assert _set_manual(client, vault_id, key=f"task8-runtime-precondition-{action}").status_code == 200

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/close-only/{action}",
        headers=_headers(bearer=runtime_credential, key=f"task8-runtime-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text
