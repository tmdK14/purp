"""TDD coverage for admin control 13 (Phase 6 WS2 Task 13): per-vault
admin-triggered NAV recalculation.

Binding effects (spec Sec 6/Sec 5):
  1. Locks/serializes work for the target vault (`target_lock` with
     `with_for_update`).
  2. Recomputes ONE authoritative NAV snapshot via the Phase 4
     `compute_nav`/`record_snapshot` path -- NAV math is never reimplemented.
  3. Refuses (stable 409 `NAV_UNAVAILABLE`, never a 500) when required marks
     are unavailable, with no partial mutation.
  4. Never mutates historical NavSnapshot/ledger rows -- only appends.
  5. Records the snapshot trigger as `admin_manual_recalculation`.
  6. Response reports previous/new NAV+share_price, the new snapshot id, and
     the framework's `request_id`/`audit_event_id`.
  7. Idempotent per (vault, idempotency key): a replay returns the prior
     run's stored result without creating a second snapshot.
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
from app.v1.models import AgentApiKey, AgentVersion, NavSnapshot, Position, User, Vault
from app.v1.money import q

ADMIN_TOKEN = "task13-machine-admin-token"
WALLET = "0x" + "a" * 40
VALID_REASON = "operator confirmed this admin action is required"
NOW = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)


def _market_row(market: str = "BTC-PERP", price: str = "110", stale: bool = False) -> dict:
    return {
        "symbol": market,
        "market_id": f"paper:{market}",
        "venue_slug": "paper",
        "price": Decimal(price),
        "age_seconds": None if stale else 0.0,
        "stale": stale,
        "timestamp": NOW,
        "orderbook_timestamp": NOW,
        "orderbook_age_seconds": 0.0,
        "best_bid": Decimal(price) - Decimal("0.5"),
        "best_ask": Decimal(price) + Decimal("0.5"),
        "spread_bps": Decimal("1"),
        "volume_24h": Decimal("10000000"),
        "funding_rate": Decimal("0.0001"),
    }


def _install_market(monkeypatch, *rows: dict) -> None:
    snapshot = queries.RowsCacheSnapshot(rows=list(rows), age_seconds=0.0, generation=1)
    monkeypatch.setattr(queries, "get_rows_snapshot", lambda session: snapshot)


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "task13-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "task13-runtime-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")

    _install_market(monkeypatch, _market_row())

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


def _seed_vault(engine, *, name: str, market: str = "BTC-PERP", position: bool = True) -> int:
    with Session(engine) as session:
        user = _get_or_create_user(session, WALLET)
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name=name, slug=f"{name.lower().replace(' ', '-')}-{secrets.token_hex(4)}",
        )
        session.add(agent)
        session.flush()
        vault = Vault(
            agent_id=agent.id, name=f"{name} Vault", mode="restricted_live", status="active",
            capacity=q(Decimal("0")), cash_balance=q(Decimal("1000")),
            total_shares=q(Decimal("1000")), share_price=q(Decimal("1")),
            net_asset_value=q(Decimal("1000")),
            high_water_mark=q(Decimal("1")), performance_fee_bps=0,
            deposits_enabled=True, created_at=NOW - timedelta(days=5), updated_at=NOW,
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        session.flush()
        if position:
            session.add(Position(
                vault_id=vault.id, agent_id=agent.id, market=market, side="long",
                quantity=q(Decimal("10")), entry_price=q(Decimal("100")),
                mark_price=q(Decimal("100")), notional=q(Decimal("1000")),
                status="open", funding_paid=q(Decimal("0")), realized_pnl=q(Decimal("0")),
            ))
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


def _recalculate(client_, vault_id: int, *, key: str, reason: str = VALID_REASON, confirm: bool = True):
    return client_.post(
        f"/v1/admin/vaults/{vault_id}/nav/recalculate",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(reason=reason, confirm=confirm),
    )


# ---------------------------------------------------------------------------
# Control-specific
# ---------------------------------------------------------------------------


def test_recalculate_creates_one_snapshot_with_admin_trigger(client):
    vault_id = _seed_vault(client.engine, name="Task13 Recalc")

    resp = _recalculate(client, vault_id, key="task13-recalc-1")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["snapshot_id"] is not None

    with Session(client.engine) as session:
        snapshots = session.exec(
            select(NavSnapshot).where(NavSnapshot.vault_id == vault_id)
        ).all()
        assert len(snapshots) == 1
        assert snapshots[0].trigger == "admin_manual_recalculation"
        assert snapshots[0].status == "complete"

        vault = session.get(Vault, vault_id)
        # BTC-PERP mark=110, entry=100, qty=10 -> +100 unrealized -> nav 1100
        assert q(vault.net_asset_value) == Decimal("1100")
        assert q(vault.share_price) == Decimal("1.1")


def test_refuses_when_marks_unavailable(client, monkeypatch):
    vault_id = _seed_vault(client.engine, name="Task13 Unavailable", market="ETH-PERP")
    _install_market(monkeypatch, _market_row(market="BTC-PERP"))  # ETH-PERP absent

    with Session(client.engine) as session:
        vault_before = session.get(Vault, vault_id)
        nav_before = q(vault_before.net_asset_value)
        price_before = q(vault_before.share_price)

    resp = _recalculate(client, vault_id, key="task13-unavailable-1")
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "NAV_UNAVAILABLE"

    with Session(client.engine) as session:
        snapshots = session.exec(
            select(NavSnapshot).where(NavSnapshot.vault_id == vault_id)
        ).all()
        assert snapshots == []

        vault_after = session.get(Vault, vault_id)
        assert q(vault_after.net_asset_value) == nav_before
        assert q(vault_after.share_price) == price_before


def test_does_not_mutate_historical_ledger_rows(client):
    vault_id = _seed_vault(client.engine, name="Task13 History")
    with Session(client.engine) as session:
        vault = session.get(Vault, vault_id)
        session.add(NavSnapshot(
            vault_id=vault_id, timestamp=NOW - timedelta(days=1), trigger="manual",
            status="complete", cash_balance=q(vault.cash_balance),
            net_assets=q(Decimal("1000")), total_shares=q(vault.total_shares),
            share_price=q(Decimal("1")), high_water_mark=q(vault.high_water_mark),
        ))
        session.commit()

    with Session(client.engine) as session:
        before_rows = {
            row.id: (row.net_assets, row.share_price, row.trigger, row.timestamp)
            for row in session.exec(
                select(NavSnapshot).where(NavSnapshot.vault_id == vault_id)
            ).all()
        }
        assert len(before_rows) == 1

    resp = _recalculate(client, vault_id, key="task13-history-1")
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        after_rows = list(
            session.exec(select(NavSnapshot).where(NavSnapshot.vault_id == vault_id)).all()
        )
        assert len(after_rows) == 2
        for row in after_rows:
            if row.id in before_rows:
                assert (
                    row.net_assets, row.share_price, row.trigger, row.timestamp
                ) == before_rows[row.id]


def test_locks_vault_during_recalculation(client, monkeypatch):
    vault_id = _seed_vault(client.engine, name="Task13 Lock")

    call_order: list[str] = []
    original_lock = admin_routes._lock_vault

    def _spy_lock(session, vid):
        call_order.append("lock")
        return original_lock(session, vid)

    original_apply = admin_routes._nav_recalculate_apply

    def _spy_apply(session, vault):
        call_order.append("apply")
        return original_apply(session, vault)

    monkeypatch.setattr(admin_routes, "_lock_vault", _spy_lock)
    monkeypatch.setattr(admin_routes, "_nav_recalculate_apply", _spy_apply)

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/nav/recalculate",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task13-lock-1"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    assert call_order == ["lock", "apply"]


def test_replay_returns_prior_run_without_new_snapshot(client):
    vault_id = _seed_vault(client.engine, name="Task13 Replay")
    key = "task13-replay-1"

    first = _recalculate(client, vault_id, key=key)
    assert first.status_code == 200, first.text

    with Session(client.engine) as session:
        count_after_first = len(session.exec(
            select(NavSnapshot).where(NavSnapshot.vault_id == vault_id)
        ).all())
    assert count_after_first == 1

    second = _recalculate(client, vault_id, key=key)
    assert second.status_code == 200, second.text

    first_body = first.json()
    second_body = second.json()
    assert first_body["replayed"] is False
    assert second_body["replayed"] is True
    assert second_body["snapshot_id"] == first_body["snapshot_id"]

    with Session(client.engine) as session:
        count_after_second = len(session.exec(
            select(NavSnapshot).where(NavSnapshot.vault_id == vault_id)
        ).all())
    assert count_after_second == 1


def test_response_returns_prev_new_snapshot_request_audit_ids(client):
    vault_id = _seed_vault(client.engine, name="Task13 Response Shape")

    resp = _recalculate(client, vault_id, key="task13-response-1")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert Decimal(body["previous"]["net_asset_value"]) == Decimal("1000")
    assert Decimal(body["previous"]["share_price"]) == Decimal("1")
    assert Decimal(body["new"]["net_asset_value"]) == Decimal("1100")
    assert Decimal(body["new"]["share_price"]) == Decimal("1.1")
    assert body["snapshot_id"] is not None
    assert body["request_id"]
    assert body["audit_event_id"] is not None


# ---------------------------------------------------------------------------
# Shared control cases
# ---------------------------------------------------------------------------


def test_reason_validation_rejected(client):
    vault_id = _seed_vault(client.engine, name="Task13 ReasonValidation")

    too_short = client.post(
        f"/v1/admin/vaults/{vault_id}/nav/recalculate",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task13-reason-short"),
        json=_body(reason="short12"),
    )
    assert too_short.status_code == 422, too_short.text

    too_long = client.post(
        f"/v1/admin/vaults/{vault_id}/nav/recalculate",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task13-reason-long"),
        json=_body(reason="x" * 501),
    )
    assert too_long.status_code == 422, too_long.text

    control_chars = client.post(
        f"/v1/admin/vaults/{vault_id}/nav/recalculate",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task13-reason-ctrl"),
        json=_body(reason="bad\x00reason-with-enough-length"),
    )
    assert control_chars.status_code == 422, control_chars.text

    not_confirmed = client.post(
        f"/v1/admin/vaults/{vault_id}/nav/recalculate",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task13-reason-confirm"),
        json=_body(confirm=False),
    )
    assert not_confirmed.status_code == 422, not_confirmed.text


def test_idempotency_conflict_on_same_key_different_reason(client):
    vault_id = _seed_vault(client.engine, name="Task13 Conflict")
    key = "task13-conflict-1"

    first = _recalculate(client, vault_id, key=key)
    assert first.status_code == 200, first.text

    second = _recalculate(
        client, vault_id, key=key, reason="a totally different valid admin reason string"
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_audit_event_written_carrying_principal_type(client):
    vault_id = _seed_vault(client.engine, name="Task13 Audit")

    resp = _recalculate(client, vault_id, key="task13-audit-1")
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == "admin.vault.nav_recalculate")
        ).first()
        assert event is not None
        assert event.actor_type == "machine_admin"


def test_human_admin_accepted(client):
    vault_id = _seed_vault(client.engine, name="Task13 Human")
    admin_bearer = _mint_admin_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/nav/recalculate",
        headers=_headers(bearer=admin_bearer, key="task13-human-1"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


def test_machine_admin_accepted(client):
    vault_id = _seed_vault(client.engine, name="Task13 Machine")

    resp = _recalculate(client, vault_id, key="task13-machine-1")
    assert resp.status_code == 200, resp.text


def test_wallet_session_bearer_is_rejected(client):
    vault_id = _seed_vault(client.engine, name="Task13 Wallet")
    wallet_bearer = _mint_wallet_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/nav/recalculate",
        headers=_headers(bearer=wallet_bearer, key="task13-wallet-1"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text


def test_runtime_agent_credential_is_rejected(client):
    vault_id = _seed_vault(client.engine, name="Task13 Runtime")
    runtime_credential = _mint_runtime_credential(client.engine)

    resp = client.post(
        f"/v1/admin/vaults/{vault_id}/nav/recalculate",
        headers=_headers(bearer=runtime_credential, key="task13-runtime-1"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text
