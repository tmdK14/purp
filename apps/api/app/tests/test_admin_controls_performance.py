"""TDD coverage for admin controls 12a-12b (Phase 6 WS2 Task 12): mark/clear
an agent's "performance under review" status.

Binding effects (owner decision -- VISIBLE BUT UNRANKED, not removed):
  1. Public labeling: the public agent-detail projection AND the explore card
     projection must expose an `under_review` boolean + timestamp, but the
     private incident `reason` must NEVER appear on any public surface --
     only on the audit event.
  2. Discoverability preserved: a marked agent is NEVER removed from the
     marketplace. It appears in `/v1/explore/agents`' separate, unranked
     `under_review` list (not the ranked `items` keyset), and remains
     reachable by name/ticker search and by `/v1/public/agents/{id}`.
  3. No rank: a marked agent never carries a rank/position value and is
     excluded from the ranked keyset sequence and any leaderboard/featured/
     top-performer calculation, while `VaultMarketplaceMetrics` keeps being
     computed/upserted for it (no historical row is deleted). `/v1/explore/
     stats`'s four aggregates are marketplace-wide CENSUS totals (not a
     ranking), so a marked agent's real AUM/investors/trades still count
     there -- the review mark never disables deposits.
  4. History preserved: no deletion/recomputation of historical performance
     records. Deposits availability is unaffected by this control.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.main as main_module
from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, AuditEvent, StrategyAgent, UserSession
from app.services.auth import _hash
from app.v1 import admin_routes
from app.v1.admin_credentials import mint_admin_session
from app.v1.credentials import generate_agent_key
from app.v1.models import AgentApiKey, AgentVersion, NavSnapshot, User, Vault, VaultMarketplaceMetrics
from app.v1.money import q
from app.v1.vaults.marketplace_metrics import refresh_marketplace_metrics

ADMIN_TOKEN = "task12-machine-admin-token"
WALLET = "0x" + "a" * 40
VALID_REASON = "operator confirmed this admin action is required"
PRIVATE_REASON = "confidential incident: suspected wash trading pattern detected"
NOW = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "task12-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "task12-runtime-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    # This file's expanded discoverability/badge/rank coverage issues more
    # admin-mutation POSTs (mostly to the same "/v1/admin/agents/1/..." path,
    # since every test's SQLite engine is fresh and its first agent is always
    # id 1) than `main.mutation_rate_limit`'s process-global, cross-test
    # `_mutation_windows` state was budgeted for -- the same pattern used by
    # `test_admin_login.py`'s `client` fixture. Raise the limit and clear any
    # window left over from an earlier test in the same session.
    monkeypatch.setattr(settings, "mutation_rate_limit_per_minute", 1000)
    main_module._mutation_windows.clear()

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


def _seed_published_agent(
    engine, *, owner_address: str, name: str
) -> tuple[int, int]:
    """A published/public agent with a vault, priced by two NAV snapshots so
    it is eligible for `refresh_marketplace_metrics`/`explore_agents`.
    Returns (agent_id, vault_id).
    """
    with Session(engine) as session:
        user = _get_or_create_user(session, owner_address)
        agent = StrategyAgent(
            owner_address=owner_address, owner_wallet_address=owner_address, owner_user_id=user.id,
            name=name, slug=f"{name.lower().replace(' ', '-')}-{secrets.token_hex(4)}",
            status="restricted_live", visibility="public", published_at=NOW - timedelta(days=30),
            created_at=NOW - timedelta(days=30),
        )
        session.add(agent)
        session.flush()
        vault = Vault(
            agent_id=agent.id, name=f"{name} Vault", mode="restricted_live", status="active",
            capacity=q(Decimal("0")), cash_balance=q(Decimal("1000")),
            total_shares=q(Decimal("1000")), share_price=q(Decimal("1")),
            high_water_mark=q(Decimal("1")), performance_fee_bps=0,
            deposits_enabled=True, created_at=NOW - timedelta(days=20), updated_at=NOW,
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        session.flush()
        session.add(NavSnapshot(
            vault_id=vault.id, timestamp=NOW - timedelta(days=8), trigger="manual",
            status="complete", cash_balance=q(vault.cash_balance),
            net_assets=q(Decimal("1000")), total_shares=q(vault.total_shares),
            share_price=q(Decimal("1")), high_water_mark=q(vault.high_water_mark),
        ))
        session.add(NavSnapshot(
            vault_id=vault.id, timestamp=NOW, trigger="manual",
            status="complete", cash_balance=q(vault.cash_balance),
            net_assets=q(Decimal("1100")), total_shares=q(vault.total_shares),
            share_price=q(Decimal("1.1")), high_water_mark=q(vault.high_water_mark),
        ))
        session.commit()
        return agent.id, vault.id


def _headers(*, admin_token: str | None = None, bearer: str | None = None, key: str) -> dict[str, str]:
    headers = {"Idempotency-Key": key}
    if admin_token is not None:
        headers["X-Admin-Token"] = admin_token
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    return headers


def _body(reason: str = VALID_REASON, confirm: bool = True) -> dict:
    return {"reason": reason, "confirm": confirm}


def _mark(client_, agent_id: int, *, key: str, reason: str = VALID_REASON):
    return client_.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/mark",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(reason=reason),
    )


def _clear(client_, agent_id: int, *, key: str, reason: str = VALID_REASON):
    return client_.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/clear",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(reason=reason),
    )


# ---------------------------------------------------------------------------
# Control-specific: mark / clear
# ---------------------------------------------------------------------------


def test_mark_sets_timestamp_and_public_status(client):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name="Task12 Reviewed")

    resp = _mark(client, agent_id, key="task12-mark-1")
    assert resp.status_code == 200, resp.text
    assert resp.json()["performance_under_review"] is True
    since = resp.json()["performance_under_review_since"]
    assert since is not None

    with Session(client.engine) as session:
        agent = session.get(StrategyAgent, agent_id)
        assert agent.performance_under_review_at is not None

    public_resp = client.get(f"/v1/public/agents/{agent_id}")
    assert public_resp.status_code == 200, public_resp.text
    public_body = public_resp.json()
    assert public_body["performance_under_review"] is True
    assert public_body["performance_under_review_since"] is not None


def test_public_response_excludes_private_reason(client):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name="Task12 Private")

    resp = _mark(client, agent_id, key="task12-privacy-1", reason=PRIVATE_REASON)
    assert resp.status_code == 200, resp.text
    assert PRIVATE_REASON not in resp.text

    public_resp = client.get(f"/v1/public/agents/{agent_id}")
    assert public_resp.status_code == 200, public_resp.text
    assert PRIVATE_REASON not in public_resp.text

    explore_resp = client.get("/v1/explore/agents")
    assert explore_resp.status_code == 200, explore_resp.text
    assert PRIVATE_REASON not in explore_resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == "admin.agent.performance_under_review.mark")
        ).first()
        assert event is not None
        assert event.after.get("reason") == PRIVATE_REASON


def test_private_review_reason_never_in_public_responses(client):
    """The reason string lives ONLY on the audit event -- never on the card,
    detail, explore (ranked or under_review section), or search response."""
    agent_id, _vault_id = _seed_published_agent(
        client.engine, owner_address=WALLET, name="Task12 Reason Leak Check"
    )

    with Session(client.engine) as session:
        refresh_marketplace_metrics(session, now=NOW)
        session.commit()

    mark_resp = _mark(client, agent_id, key="task12-reason-leak-mark-1", reason=PRIVATE_REASON)
    assert mark_resp.status_code == 200, mark_resp.text
    assert PRIVATE_REASON not in mark_resp.text

    detail_resp = client.get(f"/v1/public/agents/{agent_id}")
    assert detail_resp.status_code == 200, detail_resp.text
    assert PRIVATE_REASON not in detail_resp.text

    explore_resp = client.get("/v1/explore/agents", params={"limit": 50})
    assert explore_resp.status_code == 200, explore_resp.text
    assert PRIVATE_REASON not in explore_resp.text
    assert agent_id in [item["agent_id"] for item in explore_resp.json()["under_review"]]

    search_resp = client.get(
        "/v1/explore/agents", params={"limit": 50, "q": "Task12 Reason Leak Check"}
    )
    assert search_resp.status_code == 200, search_resp.text
    assert PRIVATE_REASON not in search_resp.text
    assert agent_id in [item["agent_id"] for item in search_resp.json()["under_review"]]

    stats_resp = client.get("/v1/explore/stats")
    assert stats_resp.status_code == 200, stats_resp.text
    assert PRIVATE_REASON not in stats_resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == "admin.agent.performance_under_review.mark")
        ).first()
        assert event is not None
        assert event.after.get("reason") == PRIVATE_REASON


def test_marked_agent_excluded_from_ranking(client):
    marked_id, _marked_vault = _seed_published_agent(
        client.engine, owner_address=WALLET, name="Task12 Marked"
    )
    other_owner = "0x" + "b" * 40
    unmarked_id, _unmarked_vault = _seed_published_agent(
        client.engine, owner_address=other_owner, name="Task12 Unmarked"
    )

    with Session(client.engine) as session:
        refresh_marketplace_metrics(session, now=NOW)
        session.commit()

    resp = _mark(client, marked_id, key="task12-rank-mark-1")
    assert resp.status_code == 200, resp.text

    explore_resp = client.get("/v1/explore/agents", params={"limit": 50})
    assert explore_resp.status_code == 200, explore_resp.text
    body = explore_resp.json()
    ranked_ids = [item["agent_id"] for item in body["items"]]
    under_review_ids = [item["agent_id"] for item in body["under_review"]]
    assert marked_id not in ranked_ids
    assert unmarked_id in ranked_ids
    assert marked_id in under_review_ids


def test_marked_agent_remains_discoverable(client):
    """Owner decision: VISIBLE BUT UNRANKED, never removed from the marketplace."""
    marked_id, _marked_vault = _seed_published_agent(
        client.engine, owner_address=WALLET, name="Task12 Discoverable Agent"
    )

    with Session(client.engine) as session:
        refresh_marketplace_metrics(session, now=NOW)
        session.commit()

    assert _mark(client, marked_id, key="task12-discoverable-mark-1").status_code == 200

    explore_resp = client.get("/v1/explore/agents", params={"limit": 50})
    assert explore_resp.status_code == 200, explore_resp.text
    body = explore_resp.json()
    assert marked_id in [item["agent_id"] for item in body["items"]] or marked_id in [
        item["agent_id"] for item in body["under_review"]
    ]
    assert marked_id in [item["agent_id"] for item in body["under_review"]]
    assert marked_id not in [item["agent_id"] for item in body["items"]]

    search_resp = client.get(
        "/v1/explore/agents", params={"limit": 50, "q": "Task12 Discoverable Agent"}
    )
    assert search_resp.status_code == 200, search_resp.text
    search_body = search_resp.json()
    assert marked_id in [item["agent_id"] for item in search_body["under_review"]]
    assert marked_id not in [item["agent_id"] for item in search_body["items"]]

    detail_resp = client.get(f"/v1/public/agents/{marked_id}")
    assert detail_resp.status_code == 200, detail_resp.text
    assert detail_resp.json()["agent"]["id"] == marked_id


def test_marked_agent_has_no_rank(client):
    marked_id, _marked_vault = _seed_published_agent(
        client.engine, owner_address=WALLET, name="Task12 NoRank"
    )

    with Session(client.engine) as session:
        refresh_marketplace_metrics(session, now=NOW)
        session.commit()

    assert _mark(client, marked_id, key="task12-norank-mark-1").status_code == 200

    explore_resp = client.get("/v1/explore/agents", params={"limit": 50})
    assert explore_resp.status_code == 200, explore_resp.text
    body = explore_resp.json()

    ranked_ids = [item["agent_id"] for item in body["items"]]
    assert marked_id not in ranked_ids

    under_review_cards = [item for item in body["under_review"] if item["agent_id"] == marked_id]
    assert len(under_review_cards) == 1
    card = under_review_cards[0]
    assert "rank" not in card
    assert "position" not in card
    assert card["under_review"] is True
    assert card["under_review_since"] is not None


def test_marked_agent_counts_in_marketplace_census_stats(client):
    """`/v1/explore/stats`' four aggregates are marketplace-wide CENSUS totals
    (how big the marketplace is), not a ranking -- a review mark never
    disables deposits, so a marked agent's real AUM/count must NOT drop out
    of these totals just because it was flagged."""
    marked_id, _marked_vault = _seed_published_agent(
        client.engine, owner_address=WALLET, name="Task12 Census Stats"
    )
    other_owner = "0x" + "c" * 40
    _seed_published_agent(client.engine, owner_address=other_owner, name="Task12 Counted Stats")

    with Session(client.engine) as session:
        refresh_marketplace_metrics(session, now=NOW)
        session.commit()

    stats_before = client.get("/v1/explore/stats")
    assert stats_before.status_code == 200, stats_before.text
    body_before = stats_before.json()
    count_before = body_before["agent_count"]
    aum_before = Decimal(body_before["total_paper_aum"])

    assert _mark(client, marked_id, key="task12-stats-mark-1").status_code == 200

    stats_after = client.get("/v1/explore/stats")
    assert stats_after.status_code == 200, stats_after.text
    body_after = stats_after.json()

    # Marking an agent must not shrink the marketplace-wide census: the
    # marked agent's own AUM/count are still included.
    assert body_after["agent_count"] == count_before
    assert Decimal(body_after["total_paper_aum"]) == aum_before


def test_marked_agent_absent_from_ranked_items(client):
    marked_id, _marked_vault = _seed_published_agent(
        client.engine, owner_address=WALLET, name="Task12 Excluded Rank"
    )
    other_owner = "0x" + "d" * 40
    unmarked_id, _unmarked_vault = _seed_published_agent(
        client.engine, owner_address=other_owner, name="Task12 Ranked"
    )

    with Session(client.engine) as session:
        refresh_marketplace_metrics(session, now=NOW)
        session.commit()

    assert _mark(client, marked_id, key="task12-rank-excl-mark-1").status_code == 200

    # Highest-sorted ranked pages never include the marked agent under any sort.
    for sort in ("trending", "risk_adjusted", "return_7d", "return_30d", "aum", "drawdown", "newest"):
        resp = client.get("/v1/explore/agents", params={"limit": 50, "sort": sort})
        assert resp.status_code == 200, resp.text
        ranked_ids = [item["agent_id"] for item in resp.json()["items"]]
        assert marked_id not in ranked_ids
        assert unmarked_id in ranked_ids


def test_under_review_badge_on_card_and_detail(client):
    marked_id, _marked_vault = _seed_published_agent(
        client.engine, owner_address=WALLET, name="Task12 Badge"
    )

    with Session(client.engine) as session:
        refresh_marketplace_metrics(session, now=NOW)
        session.commit()

    mark_resp = _mark(client, marked_id, key="task12-badge-mark-1")
    assert mark_resp.status_code == 200, mark_resp.text

    explore_resp = client.get("/v1/explore/agents", params={"limit": 50})
    assert explore_resp.status_code == 200, explore_resp.text
    cards = [item for item in explore_resp.json()["under_review"] if item["agent_id"] == marked_id]
    assert len(cards) == 1
    assert cards[0]["under_review"] is True
    assert cards[0]["under_review_since"] is not None

    detail_resp = client.get(f"/v1/public/agents/{marked_id}")
    assert detail_resp.status_code == 200, detail_resp.text
    detail_body = detail_resp.json()
    assert detail_body["performance_under_review"] is True
    assert detail_body["performance_under_review_since"] is not None


def test_history_preserved_after_mark(client):
    agent_id, vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name="Task12 History")

    with Session(client.engine) as session:
        refresh_marketplace_metrics(session, now=NOW)
        session.commit()
        before_row = session.exec(
            select(VaultMarketplaceMetrics).where(VaultMarketplaceMetrics.vault_id == vault_id)
        ).first()
        assert before_row is not None

    resp = _mark(client, agent_id, key="task12-history-1")
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        after_row = session.exec(
            select(VaultMarketplaceMetrics).where(VaultMarketplaceMetrics.vault_id == vault_id)
        ).first()
        assert after_row is not None
        snapshot_count = len(session.exec(
            select(NavSnapshot).where(NavSnapshot.vault_id == vault_id)
        ).all())
        assert snapshot_count == 2


def test_clear_restores_ranking_eligibility(client):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name="Task12 Restored")

    with Session(client.engine) as session:
        refresh_marketplace_metrics(session, now=NOW)
        session.commit()

    mark_resp = _mark(client, agent_id, key="task12-clear-mark-1")
    assert mark_resp.status_code == 200, mark_resp.text

    mid_resp = client.get("/v1/explore/agents", params={"limit": 50})
    mid_body = mid_resp.json()
    assert agent_id not in [item["agent_id"] for item in mid_body["items"]]
    assert agent_id in [item["agent_id"] for item in mid_body["under_review"]]

    clear_resp = _clear(client, agent_id, key="task12-clear-1")
    assert clear_resp.status_code == 200, clear_resp.text
    assert clear_resp.json()["performance_under_review"] is False
    assert clear_resp.json()["performance_under_review_since"] is None

    with Session(client.engine) as session:
        agent = session.get(StrategyAgent, agent_id)
        assert agent.performance_under_review_at is None

    after_resp = client.get("/v1/explore/agents", params={"limit": 50})
    after_body = after_resp.json()
    assert agent_id in [item["agent_id"] for item in after_body["items"]]
    assert agent_id not in [item["agent_id"] for item in after_body["under_review"]]

    for item in after_body["items"]:
        if item["agent_id"] == agent_id:
            assert item["under_review"] is False
            assert item["under_review_since"] is None


def test_mark_rejected_when_already_marked(client):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name="Task12 AlreadyMarked")
    assert _mark(client, agent_id, key="task12-double-mark-setup").status_code == 200

    resp = _mark(client, agent_id, key="task12-double-mark-2")
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_clear_rejected_when_not_marked(client):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name="Task12 NeverMarked")

    resp = _clear(client, agent_id, key="task12-clear-not-marked-1")
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "IDEMPOTENCY_CONFLICT"


# ---------------------------------------------------------------------------
# Shared control cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["mark", "clear"])
def test_reason_validation_rejected(client, action):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name=f"Task12 Reason {action}")
    if action == "clear":
        _mark(client, agent_id, key=f"task12-reason-setup-{action}")

    too_short = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task12-reason-short-{action}"),
        json=_body(reason="short12"),
    )
    assert too_short.status_code == 422, too_short.text

    too_long = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task12-reason-long-{action}"),
        json=_body(reason="x" * 501),
    )
    assert too_long.status_code == 422, too_long.text

    control_chars = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task12-reason-ctrl-{action}"),
        json=_body(reason="bad\x00reason-with-enough-length"),
    )
    assert control_chars.status_code == 422, control_chars.text

    not_confirmed = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task12-reason-confirm-{action}"),
        json=_body(confirm=False),
    )
    assert not_confirmed.status_code == 422, not_confirmed.text


@pytest.mark.parametrize("action", ["mark", "clear"])
def test_idempotent_replay_returns_stored_result_without_reapplying(client, action):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name=f"Task12 Replay {action}")
    if action == "clear":
        _mark(client, agent_id, key=f"task12-replay-setup-{action}")
    key = f"task12-replay-{action}"

    first = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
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


@pytest.mark.parametrize("action", ["mark", "clear"])
def test_idempotency_conflict_on_same_key_different_reason(client, action):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name=f"Task12 Conflict {action}")
    if action == "clear":
        _mark(client, agent_id, key=f"task12-conflict-setup-{action}")
    key = f"task12-conflict-{action}"

    first = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(reason="a totally different valid admin reason string"),
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("action", ["mark", "clear"])
def test_audit_event_written_carrying_principal_type(client, action):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name=f"Task12 Audit {action}")
    if action == "clear":
        _mark(client, agent_id, key=f"task12-audit-setup-{action}")

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task12-audit-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(
                AuditEvent.action == f"admin.agent.performance_under_review.{action}"
            )
        ).first()
        assert event is not None
        assert event.actor_type == "machine_admin"


@pytest.mark.parametrize("action", ["mark", "clear"])
def test_human_admin_accepted(client, action):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name=f"Task12 Human {action}")
    if action == "clear":
        _mark(client, agent_id, key=f"task12-human-setup-{action}")
    admin_bearer = _mint_admin_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(bearer=admin_bearer, key=f"task12-human-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["mark", "clear"])
def test_machine_admin_accepted(client, action):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name=f"Task12 Machine {action}")
    if action == "clear":
        _mark(client, agent_id, key=f"task12-machine-setup-{action}")

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task12-machine-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["mark", "clear"])
def test_wallet_session_bearer_is_rejected(client, action):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name=f"Task12 Wallet {action}")
    if action == "clear":
        _mark(client, agent_id, key=f"task12-wallet-setup-{action}")
    wallet_bearer = _mint_wallet_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(bearer=wallet_bearer, key=f"task12-wallet-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text


@pytest.mark.parametrize("action", ["mark", "clear"])
def test_runtime_agent_credential_is_rejected(client, action):
    agent_id, _vault_id = _seed_published_agent(client.engine, owner_address=WALLET, name=f"Task12 Runtime {action}")
    if action == "clear":
        _mark(client, agent_id, key=f"task12-runtime-setup-{action}")
    runtime_credential = _mint_runtime_credential(client.engine)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/performance/under-review/{action}",
        headers=_headers(bearer=runtime_credential, key=f"task12-runtime-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text
