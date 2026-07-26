"""Phase 3 performance guards: the acceptance-gate budgets, pinned.

Three budgets the plan commits to, each asserted against a measured number
rather than a hopeful one:

* the ordered risk engine evaluates in well under its **25 ms** target -- pinned
  as the p95 of ``RiskEvaluation.evaluation_ms`` over 200 in-process runs, with
  no HTTP and no database in the measurement so the number is the rule work
  itself and not the transport around it;
* the end-to-end submit path issues a **bounded** number of queries -- the
  context loader's "three round trips" is already guarded in the context suite;
  here the whole ``POST`` is measured once and pinned with headroom so a future
  N+1 regression anywhere in the path trips the ceiling;
* the owner list reads are **O(1) in the row count** -- the same endpoint over 5
  rows and over 50 rows must issue the identical number of statements, which is
  the property that a per-row lazy load would break.

The submit-path ceiling is a measured constant, not a guess: the warm approved
path issued 48 statements when this suite was written, and the ceiling is that
number plus ~30% headroom (63). The measurement is documented on the assertion
so a future reader can re-derive it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import event
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import (
    AgentDeployment,
    Market,
    MarketSnapshot,
    StrategyAgent,
    UserSession,
    Venue,
)
from app.services import queries
from app.services.auth import _hash
from app.v1.credentials import generate_agent_key
from app.v1.execution.model import BookQuote
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    Fill,
    Order,
    Position,
    RiskDecision,
    TradeIntent,
    User,
    Vault,
    VaultRiskLimits,
    VaultRiskState,
)
from app.v1.risk.engine import evaluate
from app.v1.risk.rules import IntentPlan


NOW = datetime(2026, 7, 24, 12, 0, 0, tzinfo=timezone.utc)

# The documented engine target (see the Phase 3 plan and app/v1/risk/engine.py).
EVALUATION_TARGET_MS = Decimal("25")

# The measured warm submit-path statement count when this suite was authored,
# plus ~30% headroom. Re-derive by counting statements around one approved POST.
SUBMIT_MEASURED_QUERIES = 48
SUBMIT_QUERY_CEILING = 63


# --- p95 of the in-process risk evaluation ---------------------------------


def _limits() -> VaultRiskLimits:
    return VaultRiskLimits(
        vault_id=1,
        max_leverage=Decimal("100"),
        allowed_markets=["BTC-PERP"],
        allowed_order_types=[],
    )


def _context() -> SimpleNamespace:
    """A duck-typed :class:`RiskContext`: the rules read attributes, not a class.

    Every field the 25 rules touch is present so a full evaluation runs to the
    last rule (an approval), which is the worst case for timing -- a rejection
    would short-circuit earlier and be cheaper.
    """
    return SimpleNamespace(
        principal=SimpleNamespace(scopes=frozenset({"orders:write"})),
        deployment=SimpleNamespace(status="running"),
        agent=SimpleNamespace(status="paper"),
        vault=SimpleNamespace(status="active"),
        limits=_limits(),
        state=VaultRiskState(vault_id=1, day_start_nav=Decimal("0"), peak_nav=Decimal("0")),
        nav=Decimal("10000"),
        cash_balance=Decimal("10000"),
        positions={},
        market=BookQuote(
            bid=Decimal("99.9"),
            ask=Decimal("100.1"),
            mark=Decimal("100"),
            recent_volume=Decimal("1000000"),
            synthetic=False,
        ),
        market_freshness_seconds=5,
        market_is_stale=False,
        day_start_nav=Decimal("0"),
        peak_nav=Decimal("0"),
        recent_order_count=0,
        last_intent_at=None,
        now=NOW,
    )


def _plan() -> IntentPlan:
    return IntentPlan(
        market="BTC-PERP",
        action="open",
        side="long",
        order_type="market",
        quantity=Decimal("1"),
        notional=Decimal("100"),
        limit_price=None,
        reduce_only=False,
        time_in_force="gtc",
        is_risk_increasing=True,
        now=NOW,
    )


def test_evaluation_p95_is_well_under_the_documented_target():
    context = _context()
    plan = _plan()
    samples: list[Decimal] = []
    for _ in range(200):
        evaluation = evaluate(context, plan)
        assert evaluation.approved  # the full-length path, all 25 rules
        samples.append(evaluation.evaluation_ms)

    samples.sort()
    # Nearest-rank p95 over 200 samples: the 190th value (index 189).
    p95 = samples[int(0.95 * len(samples)) - 1]
    assert p95 < EVALUATION_TARGET_MS, f"p95 {p95} ms exceeds target {EVALUATION_TARGET_MS} ms"


# --- bounded query count on the end-to-end submit path ---------------------


OWNER = "0x" + "f" * 40
OWNER_TOKEN = "phase3-perf-owner-token"
SCOPES = ["market:read", "positions:read", "risk:read", "trade:propose"]


def _runtime_headers(credential: str, key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "3.0",
        "X-Purp-SDK-Version": "0.3.0",
        "X-Purp-Runtime-Version": "phase3-perf-test/1.0",
        "X-Purp-Agent-Version": "1",
        "Idempotency-Key": key,
    }


def _owner_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {OWNER_TOKEN}"}


def _intent(**overrides) -> dict:
    payload = {
        "client_intent_id": "ci-perf-1",
        "market": "BTC-PERP",
        "action": "open",
        "side": "long",
        "notional_usd": "100",
        "reason": "phase 3 performance",
    }
    return payload | overrides


def _seed(engine) -> dict:
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        user = User(wallet_address=OWNER)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Phase 3 Perf Cat",
            slug="phase3-perf-cat",
            status="paper",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="3.0",
            activated_at=now,
        )
        vault = Vault(
            agent_id=agent.id,
            name="Phase 3 Perf Vault",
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
            spec_hash="phase3-perf-spec",
            owner_address=OWNER,
            idempotency_key="phase3-perf-deployment",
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
                timestamp=now - timedelta(seconds=5),
                mark_price=100.0,
                volume_24h=100_000_000.0,
            )
        )
        session.add(
            UserSession(
                address=OWNER,
                token_hash=_hash(OWNER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=now + timedelta(hours=1),
            )
        )
        session.commit()
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=SCOPES,
            environment="paper",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        session.refresh(credential)
        return {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
            "credential_id": credential.id,
            "credential": generated.plaintext,
        }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "phase3-perf-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 12)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})

    seeded = _seed(engine)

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
    value.close()
    app.dependency_overrides.clear()


class _Counter:
    def __init__(self) -> None:
        self.statements: list[str] = []


def _count_engine_queries(engine):
    counter = _Counter()

    def record(_conn, _cursor, statement, _params, _context, _many):
        counter.statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return counter, record


def test_end_to_end_submit_path_issues_a_bounded_query_count(client):
    # Warm the shared market cache with one submit so the measured call reflects
    # steady state rather than the one-off cache build.
    warm = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("perf-warm-key"),
        json=_intent(client_intent_id="ci-perf-warm"),
    )
    assert warm.status_code == 201, warm.text

    counter, record = _count_engine_queries(client.engine)
    try:
        measured = client.post(
            "/v1/runtime/trade-intents",
            headers=client.runtime_headers("perf-measure-key"),
            json=_intent(client_intent_id="ci-perf-measure"),
        )
    finally:
        event.remove(client.engine, "before_cursor_execute", record)
    assert measured.status_code == 201, measured.text

    total = len(counter.statements)
    # A whole approved intent -- idempotency claim, three-round-trip risk
    # context, decision, paper fill, position, events, completion -- stays under
    # the ceiling. Measured at authoring time: 48 statements (ceiling 63).
    assert total <= SUBMIT_QUERY_CEILING, (
        f"submit path issued {total} statements, ceiling {SUBMIT_QUERY_CEILING} "
        f"(measured baseline {SUBMIT_MEASURED_QUERIES})"
    )


# --- owner list reads are O(1) in the row count ----------------------------


OWNER_LISTS = ("trade-intents", "risk-decisions", "orders", "fills")


def _seed_chain(engine, seeded, n: int, *, batch_tag: str) -> None:
    """Insert ``n`` full intent -> decision -> order -> fill chains for the agent.

    Every owner list read then has ``n`` rows to page over, so the query-count
    comparison at 5 vs 50 rows is meaningful for all four endpoints at once.

    ``batch_tag`` is an explicit, deterministic discriminator so ids are unique
    across successive calls (both use ``index`` 0..n-1 for the same agent). A
    previous ``id(object())`` suffix reused freed CPython addresses and collided
    across calls, violating the ``(deployment_id, client_intent_id)`` uniqueness
    on some interpreter versions.
    """
    with Session(engine) as session:
        for index in range(n):
            tag = f"{seeded['agent_id']}-{batch_tag}-{index}"
            intent = TradeIntent(
                agent_id=seeded["agent_id"],
                agent_version_id=seeded["version_id"],
                deployment_id=seeded["deployment_id"],
                vault_id=seeded["vault_id"],
                client_intent_id=f"ci-{tag}",
                idempotency_key=f"idem-{tag}",
                market="BTC-PERP",
                side="long",
                action="open",
                order_type="market",
                requested_notional=Decimal("100"),
                status="approved",
                is_readiness_test=False,
            )
            session.add(intent)
            session.flush()
            session.add(
                RiskDecision(
                    trade_intent_id=intent.id,
                    decision="approved",
                    reason_code="",
                    human_message="",
                    rules_evaluated=[],
                    rejected_rule="",
                )
            )
            order = Order(
                trade_intent_id=intent.id,
                vault_id=seeded["vault_id"],
                agent_id=seeded["agent_id"],
                execution_mode="paper",
                market="BTC-PERP",
                side="long",
                action="open",
                order_type="market",
                quantity=Decimal("1"),
                filled_quantity=Decimal("1"),
                remaining_quantity=Decimal("0"),
                notional=Decimal("100"),
                status="filled",
                client_order_id=f"co-{tag}",
            )
            session.add(order)
            session.flush()
            session.add(
                Fill(
                    order_id=order.id,
                    venue_fill_id=f"vf-{tag}",
                    quantity=Decimal("1"),
                    price=Decimal("100"),
                    notional=Decimal("100"),
                    fee=Decimal("0.05"),
                    filled_at=datetime.now(timezone.utc),
                )
            )
        session.commit()


def _count_list_queries(client, path: str) -> int:
    counter, record = _count_engine_queries(client.engine)
    try:
        response = client.get(
            f"/v1/agents/{client.seeded['agent_id']}/{path}?limit=100",
            headers=_owner_headers(),
        )
    finally:
        event.remove(client.engine, "before_cursor_execute", record)
    assert response.status_code == 200, (path, response.text)
    return len(counter.statements)


def test_owner_list_reads_are_o1_in_the_row_count(client):
    _seed_chain(client.engine, client.seeded, 5, batch_tag="small")
    with_five = {path: _count_list_queries(client, path) for path in OWNER_LISTS}

    _seed_chain(client.engine, client.seeded, 45, batch_tag="large")  # 50 rows total
    with_fifty = {path: _count_list_queries(client, path) for path in OWNER_LISTS}

    # The read is a single statement plus fixed auth/ownership lookups; growing
    # the table tenfold must not add a single query. A per-row lazy load would.
    for path in OWNER_LISTS:
        assert with_fifty[path] == with_five[path], (
            path,
            with_five[path],
            with_fifty[path],
        )

    # Both seed batches must generate globally-unique client_intent_ids for this
    # deployment (guards the deterministic batch_tag against a regression to the
    # reuse-prone id(object()) that collided on the unique constraint).
    with Session(client.engine) as session:
        seeded_intent_ids = session.exec(
            select(TradeIntent.client_intent_id).where(
                TradeIntent.deployment_id == client.seeded["deployment_id"]
            )
        ).all()
    assert len(seeded_intent_ids) == 50
    assert len(set(seeded_intent_ids)) == len(seeded_intent_ids)
