"""TDD coverage for admin control 14 (Phase 6 WS2 Task 14): READ-ONLY
reconciliation diagnostics.

Owner-mandated (spec Sec 7, BINDING): this endpoint must NOT mutate
domain/accounting state -- the only writes are the framework's audit event +
idempotency record.

Binding effects:
  1. Discriminated request schema on `scope` (vault/agent/market/
     accounting-period/global); every non-global scope's target field is
     REQUIRED -- a missing target 422s and NEVER widens to a global run.
  2. `checks` is a bounded enum list; only the requested checks run.
  3. `dry_run` defaults to True and cannot be disabled in WS2.
  4. Returns structured mismatches with stable `code`s.
  5. Read-only: domain/accounting state is byte-identical before/after,
     modulo the new AuditEvent + IdempotencyRecord rows.
  6. Audit records scope, checks, mismatch count, duration, result.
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
    AgentTradingAccount,
    AuditEvent,
    Market,
    PositionReconciliation,
    StrategyAgent,
    UserSession,
    Venue,
)
from app.services.auth import _hash
from app.v1.admin_credentials import mint_admin_session
from app.v1.credentials import generate_agent_key
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    IdempotencyRecord,
    Position,
    User,
    Vault,
    VaultAccount,
    VaultRiskState,
    VaultTransaction,
)
from app.v1.money import q

ADMIN_TOKEN = "task14-machine-admin-token"
WALLET = "0x" + "a" * 40
VALID_REASON = "operator confirmed this admin action is required"
NOW = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "task14-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "task14-runtime-pepper")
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


def _seed_vault(
    engine, *, name: str, market: str = "BTC-PERP", position: bool = True,
    cash_mismatch: bool = False, share_mismatch: bool = False,
) -> dict:
    """Seeds one vault (+ agent + optional position/investor account) and
    returns the ids a test needs. `cash_mismatch`/`share_mismatch` deliberately
    corrupt the corresponding cached field so the relevant check fires.
    """
    with Session(engine) as session:
        user = _get_or_create_user(session, WALLET)
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name=name, slug=f"{name.lower().replace(' ', '-')}-{secrets.token_hex(4)}",
        )
        session.add(agent)
        session.flush()
        cash_balance = q(Decimal("1500")) if cash_mismatch else q(Decimal("1000"))
        total_shares = q(Decimal("1500")) if share_mismatch else q(Decimal("1000"))
        vault = Vault(
            agent_id=agent.id, name=f"{name} Vault", mode="restricted_live", status="active",
            capacity=q(Decimal("0")), cash_balance=cash_balance,
            total_shares=total_shares, share_price=q(Decimal("1")),
            net_asset_value=q(Decimal("1000")),
            high_water_mark=q(Decimal("1")), performance_fee_bps=0,
            deposits_enabled=True, created_at=NOW - timedelta(days=5), updated_at=NOW,
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        session.flush()

        session.add(VaultAccount(
            vault_id=vault.id, user_id=user.id, share_balance=q(Decimal("1000")),
        ))

        session.add(VaultTransaction(
            vault_id=vault.id, user_id=user.id, transaction_type="deposit",
            asset_amount=q(Decimal("1000")), share_amount=q(Decimal("1000")),
            share_price=q(Decimal("1")), status="completed",
            idempotency_key=f"deposit-{secrets.token_hex(4)}",
            metadata_={"paper": True},
        ))

        if position:
            session.add(Position(
                vault_id=vault.id, agent_id=agent.id, market=market, side="long",
                quantity=q(Decimal("10")), entry_price=q(Decimal("100")),
                mark_price=q(Decimal("100")), notional=q(Decimal("1000")),
                status="open", funding_paid=q(Decimal("0")), realized_pnl=q(Decimal("0")),
            ))
        session.commit()
        return {"vault_id": vault.id, "agent_id": agent.id, "user_id": user.id}


def _seed_market(engine, *, symbol: str = "BTC-PERP") -> int:
    with Session(engine) as session:
        venue = Venue(name="Paper Venue", slug=f"paper-{secrets.token_hex(4)}")
        session.add(venue)
        session.flush()
        market = Market(venue_id=venue.id, symbol=symbol, base_asset="BTC", quote_asset="USDC")
        session.add(market)
        session.commit()
        return market.id


def _headers(*, admin_token: str | None = None, bearer: str | None = None, key: str) -> dict[str, str]:
    headers = {"Idempotency-Key": key}
    if admin_token is not None:
        headers["X-Admin-Token"] = admin_token
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    return headers


def _body(**overrides) -> dict:
    body = {"reason": VALID_REASON, "confirm": True}
    body.update(overrides)
    return body


def _run(client_, *, key: str, **overrides):
    return client_.post(
        "/v1/admin/reconciliation/run",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(**overrides),
    )


# ---------------------------------------------------------------------------
# Control-specific
# ---------------------------------------------------------------------------


def test_missing_target_fails_validation_and_does_not_widen_to_global(client):
    resp = _run(client, key="task14-missing-target", scope="vault")
    assert resp.status_code == 422, resp.text

    with Session(client.engine) as session:
        events = session.exec(
            select(AuditEvent).where(AuditEvent.action == "admin.reconciliation.run")
        ).all()
        assert events == []


def test_global_scope_requires_explicit_request(client):
    vault_a = _seed_vault(client.engine, name="Task14 Global A")
    vault_b = _seed_vault(client.engine, name="Task14 Global B")

    scoped = _run(
        client, key="task14-scoped-1", scope="vault", vault_id=vault_a["vault_id"],
        checks=["shares"],
    )
    assert scoped.status_code == 200, scoped.text
    assert scoped.json()["vault_ids"] == [vault_a["vault_id"]]

    global_run = _run(client, key="task14-global-1", scope="global", checks=["shares"])
    assert global_run.status_code == 200, global_run.text
    assert set(global_run.json()["vault_ids"]) == {vault_a["vault_id"], vault_b["vault_id"]}


def test_returns_structured_mismatch_codes(client):
    seeded = _seed_vault(client.engine, name="Task14 Cash Mismatch", cash_mismatch=True)

    resp = _run(
        client, key="task14-mismatch-1", scope="vault", vault_id=seeded["vault_id"],
        checks=["cash"],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mismatch_count"] == 1
    assert body["mismatches"][0]["code"] == "CASH_LEDGER_MISMATCH"
    assert body["mismatches"][0]["check"] == "cash"
    assert body["mismatches"][0]["vault_id"] == seeded["vault_id"]


def test_mismatches_list_is_clean_and_flags_truncation(client):
    from app.v1.admin_routes import MAX_RECONCILIATION_MISMATCHES

    total = MAX_RECONCILIATION_MISMATCHES + 5
    for i in range(total):
        _seed_vault(client.engine, name=f"Task14 Overflow {i}", cash_mismatch=True)

    resp = _run(client, key="task14-truncate-1", scope="global", checks=["cash"])
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["mismatch_count"] == total
    assert body["mismatches_truncated"] is True
    assert len(body["mismatches"]) <= MAX_RECONCILIATION_MISMATCHES
    assert all(isinstance(m, dict) for m in body["mismatches"])
    assert all(not isinstance(m, str) for m in body["mismatches"])

    small = _seed_vault(client.engine, name="Task14 Small", cash_mismatch=True)
    small_resp = _run(
        client, key="task14-truncate-small-1", scope="vault", vault_id=small["vault_id"],
        checks=["cash"],
    )
    assert small_resp.status_code == 200, small_resp.text
    small_body = small_resp.json()
    assert small_body["mismatches_truncated"] is False
    assert small_body["mismatch_count"] == len(small_body["mismatches"]) == 1


def test_endpoint_does_not_mutate_domain_state(client):
    seeded_a = _seed_vault(client.engine, name="Task14 NoMutate A")
    seeded_b = _seed_vault(client.engine, name="Task14 NoMutate B", share_mismatch=True)
    with Session(client.engine) as session:
        session.add(AgentTradingAccount(
            name="legacy live account", venue_slug="hyperliquid", owner_address=WALLET,
            key_ref="LEGACY_KEY_REF", kill_switch=False,
            max_notional_usd=1000.0, max_daily_loss_usd=100.0,
        ))
        session.commit()

    def _snapshot(session: Session) -> dict:
        vaults = {
            v.id: v.model_dump(mode="json")
            for v in session.exec(select(Vault)).all()
        }
        positions = {
            p.id: p.model_dump(mode="json")
            for p in session.exec(select(Position)).all()
        }
        accounts = {
            a.id: a.model_dump(mode="json")
            for a in session.exec(select(VaultAccount)).all()
        }
        transactions = {
            t.id: t.model_dump(mode="json")
            for t in session.exec(select(VaultTransaction)).all()
        }
        risk_states = {
            r.vault_id: r.model_dump(mode="json")
            for r in session.exec(select(VaultRiskState)).all()
        }
        trading_accounts = {
            a.id: a.model_dump(mode="json")
            for a in session.exec(select(AgentTradingAccount)).all()
        }
        reconciliations = list(session.exec(select(PositionReconciliation)).all())
        return {
            "vaults": vaults, "positions": positions, "accounts": accounts,
            "transactions": transactions, "risk_states": risk_states,
            "trading_accounts": trading_accounts, "reconciliation_count": len(reconciliations),
        }

    with Session(client.engine) as session:
        before = _snapshot(session)
        audit_count_before = len(session.exec(select(AuditEvent)).all())
        idempotency_count_before = len(session.exec(select(IdempotencyRecord)).all())

    resp = _run(
        client, key="task14-no-mutate-1", scope="global",
        checks=[
            "cash", "positions", "orders_fills", "shares", "vault_total_shares",
            "nav", "fees", "runtime_state",
        ],
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["mismatch_count"] >= 1  # the share_mismatch vault must surface

    with Session(client.engine) as session:
        after = _snapshot(session)
        audit_count_after = len(session.exec(select(AuditEvent)).all())
        idempotency_count_after = len(session.exec(select(IdempotencyRecord)).all())

    assert after == before
    assert audit_count_after == audit_count_before + 1
    assert idempotency_count_after == idempotency_count_before + 1


def test_dry_run_cannot_be_disabled(client):
    seeded = _seed_vault(client.engine, name="Task14 DryRun")

    resp = _run(
        client, key="task14-dry-run-1", scope="vault", vault_id=seeded["vault_id"],
        dry_run=False,
    )
    assert resp.status_code == 422, resp.text


def test_only_requested_checks_run(client):
    seeded = _seed_vault(
        client.engine, name="Task14 OnlyRequested", cash_mismatch=True, share_mismatch=True,
    )

    resp = _run(
        client, key="task14-only-1", scope="vault", vault_id=seeded["vault_id"],
        checks=["cash"],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["checks_run"] == ["cash"]
    assert all(m["check"] == "cash" for m in body["mismatches"])
    assert not any(m["check"] == "vault_total_shares" for m in body["mismatches"])


def test_audit_records_scope_checks_mismatch_count_duration(client):
    seeded = _seed_vault(client.engine, name="Task14 Audit", cash_mismatch=True)

    resp = _run(
        client, key="task14-audit-1", scope="vault", vault_id=seeded["vault_id"],
        checks=["cash", "shares"],
    )
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == "admin.reconciliation.run")
        ).first()
        assert event is not None
        assert event.after["scope"] == "vault"
        assert set(event.after["checks_run"]) == {"cash", "shares"}
        assert event.after["mismatch_count"] == 1
        assert event.after["duration_ms"] is not None
        assert event.after["result"] == "mismatches_found"


# ---------------------------------------------------------------------------
# Shared control cases
# ---------------------------------------------------------------------------


def test_reason_validation_rejected(client):
    seeded = _seed_vault(client.engine, name="Task14 ReasonValidation")

    too_short = _run(
        client, key="task14-reason-short", scope="vault", vault_id=seeded["vault_id"],
        reason="short12",
    )
    assert too_short.status_code == 422, too_short.text

    too_long = _run(
        client, key="task14-reason-long", scope="vault", vault_id=seeded["vault_id"],
        reason="x" * 501,
    )
    assert too_long.status_code == 422, too_long.text

    control_chars = _run(
        client, key="task14-reason-ctrl", scope="vault", vault_id=seeded["vault_id"],
        reason="bad\x00reason-with-enough-length",
    )
    assert control_chars.status_code == 422, control_chars.text

    not_confirmed = _run(
        client, key="task14-reason-confirm", scope="vault", vault_id=seeded["vault_id"],
        confirm=False,
    )
    assert not_confirmed.status_code == 422, not_confirmed.text


def test_idempotent_replay_returns_prior_result(client):
    seeded = _seed_vault(client.engine, name="Task14 Replay", cash_mismatch=True)
    key = "task14-replay-1"

    first = _run(client, key=key, scope="vault", vault_id=seeded["vault_id"], checks=["cash"])
    assert first.status_code == 200, first.text

    with Session(client.engine) as session:
        count_after_first = len(session.exec(select(AuditEvent)).all())

    second = _run(client, key=key, scope="vault", vault_id=seeded["vault_id"], checks=["cash"])
    assert second.status_code == 200, second.text
    assert first.json()["replayed"] is False
    assert second.json()["replayed"] is True
    assert second.json()["mismatch_count"] == first.json()["mismatch_count"]

    with Session(client.engine) as session:
        count_after_second = len(session.exec(select(AuditEvent)).all())
    assert count_after_second == count_after_first


def test_idempotency_conflict_on_divergent_key(client):
    seeded = _seed_vault(client.engine, name="Task14 Conflict")
    key = "task14-conflict-1"

    first = _run(client, key=key, scope="vault", vault_id=seeded["vault_id"])
    assert first.status_code == 200, first.text

    second = _run(
        client, key=key, scope="vault", vault_id=seeded["vault_id"],
        reason="a totally different valid admin reason string",
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_audit_event_written_carrying_principal_type(client):
    seeded = _seed_vault(client.engine, name="Task14 PrincipalType")

    resp = _run(client, key="task14-principal-1", scope="vault", vault_id=seeded["vault_id"])
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == "admin.reconciliation.run")
        ).first()
        assert event is not None
        assert event.actor_type == "machine_admin"


def test_human_admin_accepted(client):
    seeded = _seed_vault(client.engine, name="Task14 Human")
    admin_bearer = _mint_admin_bearer(client.engine)

    resp = client.post(
        "/v1/admin/reconciliation/run",
        headers=_headers(bearer=admin_bearer, key="task14-human-1"),
        json=_body(scope="vault", vault_id=seeded["vault_id"]),
    )
    assert resp.status_code == 200, resp.text


def test_machine_admin_accepted(client):
    seeded = _seed_vault(client.engine, name="Task14 Machine")

    resp = _run(client, key="task14-machine-1", scope="vault", vault_id=seeded["vault_id"])
    assert resp.status_code == 200, resp.text


def test_wallet_session_bearer_is_rejected(client):
    seeded = _seed_vault(client.engine, name="Task14 Wallet")
    wallet_bearer = _mint_wallet_bearer(client.engine)

    resp = client.post(
        "/v1/admin/reconciliation/run",
        headers=_headers(bearer=wallet_bearer, key="task14-wallet-1"),
        json=_body(scope="vault", vault_id=seeded["vault_id"]),
    )
    assert resp.status_code in (401, 403), resp.text


def test_runtime_agent_credential_is_rejected(client):
    seeded = _seed_vault(client.engine, name="Task14 Runtime")
    runtime_credential = _mint_runtime_credential(client.engine)

    resp = client.post(
        "/v1/admin/reconciliation/run",
        headers=_headers(bearer=runtime_credential, key="task14-runtime-1"),
        json=_body(scope="vault", vault_id=seeded["vault_id"]),
    )
    assert resp.status_code in (401, 403), resp.text
