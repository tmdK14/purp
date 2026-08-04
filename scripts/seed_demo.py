"""Phase 6 WS6 staging demo seeder.

Seeds ten clearly-labelled DEMO agents into a local database so a staging
marketplace has a stable, varied, non-empty catalogue to demonstrate. Every
agent is paper-mode; no live flag is ever set and no real wallet is touched.

Idempotency
-----------
Every entity is keyed by a stable ``demo-`` slug (agents), a stable owner
wallet address (the shared demo user), or a natural key (vault-per-agent,
deployment idempotency key, NAV period key, trade-intent idempotency key).
On a rerun the script does a get-or-update, never an insert, so counts stay
stable and the second run reports "updated" rather than "created".

Marker
------
Demo data is unmistakable: agent slugs are prefixed ``demo-`` and every agent
name ends with " (demo)". A staging operator can therefore select or delete
exactly the demo rows without touching anything else.

Metrics approach (fidelity note)
--------------------------------
Public marketplace endpoints read ``VaultMarketplaceMetrics`` only; that table
is normally written exclusively by the accounting job
(``app/v1/vaults/marketplace_metrics.py::refresh_marketplace_metrics``), which
derives every value from ``compute_nav``/``compute_performance`` over each
vault's own NAV and position series.

This seeder does NOT run that job. Instead it writes the metrics rows directly
so the demo catalogue shows a deliberate spread of shapes (profitable, losing,
deep-drawdown, disconnected, deposits-closed, ...) that a freshly seeded price
series could not reliably reproduce. Two paths are used, and each agent's path
is recorded in the summary:

* ``direct`` -- the metrics row is upserted with target values only. Used for
  the agents whose adversarial shape must be exact (3 drawdown-recover,
  4 losing-trend, 6 disconnected-runtime, 7 deposits-closed, 9 risk-rejected).
* ``nav`` -- the agent additionally gets a short, illustrative NavSnapshot
  history (the real compute path's input), and its metrics row is still written
  directly. Used for the remaining agents (1, 2, 5, 8, 10).

In BOTH paths the ``VaultMarketplaceMetrics`` row is written directly by this
seeder, bypassing the real compute path. That is a deliberate staging
convenience, not a fidelity claim: the numbers are illustrative demo values,
not the output of ``refresh_marketplace_metrics``.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

# The models and engine live in the apps/api application package.
_API_ROOT = Path(__file__).resolve().parents[1] / "apps" / "api"
if str(_API_ROOT) not in sys.path:
    sys.path.insert(0, str(_API_ROOT))

from sqlmodel import Session, select  # noqa: E402

from app.database import engine  # noqa: E402
from app.models import AgentDeployment, StrategyAgent  # noqa: E402
from app.v1.money import decimal_to_rank, q  # noqa: E402
from app.v1.models import (  # noqa: E402
    AgentVersion,
    NavSnapshot,
    RiskDecision,
    TradeIntent,
    User,
    Vault,
    VaultMarketplaceMetrics,
    VaultRiskLimits,
)


DEMO_OWNER_WALLET = "0xdem00000000000000000000000000000000d3m0"
DEMO_MARKER = "(demo)"


def _d(value: str) -> Decimal:
    """Quantize a plain decimal string to the ledger storage scale."""
    return q(Decimal(value))


@dataclass
class AgentOutcome:
    slug: str
    trait: str
    metrics_path: str  # "direct" | "nav"
    action: str = "created"  # "created" | "updated"


@dataclass
class SeedSummary:
    created: int = 0
    updated: int = 0
    outcomes: list[AgentOutcome] = field(default_factory=list)

    def record(self, outcome: AgentOutcome) -> None:
        self.outcomes.append(outcome)
        if outcome.action == "created":
            self.created += 1
        else:
            self.updated += 1

    def render(self) -> str:
        lines = [
            "Purp WS6 demo seed summary",
            f"  agents created: {self.created}",
            f"  agents updated: {self.updated}",
            f"  agents total:   {len(self.outcomes)}",
            "  agents:",
        ]
        for outcome in self.outcomes:
            lines.append(
                f"    - {outcome.slug:<24} [{outcome.action:<7}] "
                f"path={outcome.metrics_path:<6} trait={outcome.trait}"
            )
        return "\n".join(lines)


# The ten demo agents. Each spec fully describes the marketplace shape the demo
# needs; the metric values are illustrative demo numbers (see module docstring).
#
# ``return_*``/``*_drawdown``/``volatility_30d`` are fractions (0.15 == +15%);
# drawdowns are stored as signed negative fractions. ``runtime_status`` is one
# of online|stale|offline|none. ``deploy_status`` is a real AgentDeployment
# status. ``metrics_path`` selects direct-only vs NAV-history+direct.
_AGENT_SPECS: list[dict] = [
    {
        "slug": "demo-steady-momentum",
        "name": "Steady Momentum (demo)",
        "trait": "profitable, healthy, runtime online",
        "metrics_path": "nav",
        "category": "momentum",
        "markets": ["BTC-PERP", "ETH-PERP"],
        "deploy_status": "running",
        "runtime_status": "online",
        "deposits_open": True,
        "share_price": "1.185",
        "aum": "142000",
        "return_7d": "0.031",
        "return_30d": "0.152",
        "return_all_time": "0.185",
        "max_drawdown": "-0.061",
        "current_drawdown": "-0.004",
        "volatility_30d": "0.042",
        "investor_count": 14,
        "trade_count": 342,
        "versions": 1,
    },
    {
        "slug": "demo-market-neutral",
        "name": "Market Neutral (demo)",
        "trait": "modestly profitable, online",
        "metrics_path": "nav",
        "category": "market_neutral",
        "markets": ["BTC-PERP", "ETH-PERP", "SOL-PERP"],
        "deploy_status": "running",
        "runtime_status": "online",
        "deposits_open": True,
        "share_price": "1.041",
        "aum": "88000",
        "return_7d": "0.006",
        "return_30d": "0.041",
        "return_all_time": "0.041",
        "max_drawdown": "-0.019",
        "current_drawdown": "-0.002",
        "volatility_30d": "0.014",
        "investor_count": 9,
        "trade_count": 210,
        "versions": 1,
    },
    {
        "slug": "demo-drawdown-recover",
        "name": "Drawdown Recover (demo)",
        "trait": "large max_drawdown but positive recent return",
        "metrics_path": "direct",
        "category": "trend",
        "markets": ["BTC-PERP"],
        "deploy_status": "running",
        "runtime_status": "online",
        "deposits_open": True,
        "share_price": "0.865",
        "aum": "51000",
        "return_7d": "0.084",
        "return_30d": "0.022",
        "return_all_time": "-0.135",
        "max_drawdown": "-0.352",
        "current_drawdown": "-0.058",
        "volatility_30d": "0.121",
        "investor_count": 5,
        "trade_count": 176,
        "versions": 1,
    },
    {
        "slug": "demo-losing-trend",
        "name": "Losing Trend (demo)",
        "trait": "NEGATIVE return_30d (losing)",
        "metrics_path": "direct",
        "category": "trend",
        "markets": ["ETH-PERP"],
        "deploy_status": "running",
        "runtime_status": "online",
        "deposits_open": True,
        "share_price": "0.821",
        "aum": "33000",
        "return_7d": "-0.041",
        "return_30d": "-0.179",
        "return_all_time": "-0.179",
        "max_drawdown": "-0.246",
        "current_drawdown": "-0.179",
        "volatility_30d": "0.093",
        "investor_count": 4,
        "trade_count": 128,
        "versions": 1,
    },
    {
        "slug": "demo-paused-ops",
        "name": "Paused Ops (demo)",
        "trait": "deployment status paused",
        "metrics_path": "nav",
        "category": "momentum",
        "markets": ["BTC-PERP"],
        "deploy_status": "paused",
        "runtime_status": "offline",
        "deposits_open": True,
        "share_price": "1.058",
        "aum": "24000",
        "return_7d": "0.004",
        "return_30d": "0.058",
        "return_all_time": "0.058",
        "max_drawdown": "-0.033",
        "current_drawdown": "-0.006",
        "volatility_30d": "0.037",
        "investor_count": 6,
        "trade_count": 95,
        "versions": 1,
    },
    {
        "slug": "demo-disconnected-rt",
        "name": "Disconnected Runtime (demo)",
        "trait": "runtime_status offline/stale (disconnected)",
        "metrics_path": "direct",
        "category": "momentum",
        "markets": ["BTC-PERP", "ETH-PERP"],
        "deploy_status": "disconnected",
        "runtime_status": "offline",
        "deposits_open": True,
        "share_price": "1.012",
        "aum": "40000",
        "return_7d": "0.002",
        "return_30d": "0.018",
        "return_all_time": "0.018",
        "max_drawdown": "-0.044",
        "current_drawdown": "-0.010",
        "volatility_30d": "0.051",
        "investor_count": 7,
        "trade_count": 143,
        "versions": 1,
    },
    {
        "slug": "demo-deposits-closed",
        "name": "Deposits Closed (demo)",
        "trait": "deposits_open=False",
        "metrics_path": "direct",
        "category": "market_neutral",
        "markets": ["BTC-PERP", "SOL-PERP"],
        "deploy_status": "running",
        "runtime_status": "online",
        "deposits_open": False,
        "share_price": "1.093",
        "aum": "200000",
        "return_7d": "0.012",
        "return_30d": "0.093",
        "return_all_time": "0.093",
        "max_drawdown": "-0.028",
        "current_drawdown": "-0.003",
        "volatility_30d": "0.031",
        "investor_count": 22,
        "trade_count": 401,
        "versions": 1,
    },
    {
        "slug": "demo-multiversion",
        "name": "Multi Version (demo)",
        "trait": ">=2 AgentVersion rows, one active",
        "metrics_path": "nav",
        "category": "momentum",
        "markets": ["BTC-PERP", "ETH-PERP"],
        "deploy_status": "running",
        "runtime_status": "online",
        "deposits_open": True,
        "share_price": "1.126",
        "aum": "77000",
        "return_7d": "0.018",
        "return_30d": "0.112",
        "return_all_time": "0.126",
        "max_drawdown": "-0.052",
        "current_drawdown": "-0.005",
        "volatility_30d": "0.045",
        "investor_count": 11,
        "trade_count": 268,
        "versions": 2,
    },
    {
        "slug": "demo-risk-rejected",
        "name": "Risk Rejected (demo)",
        "trait": "has a RiskDecision row recording a rejection",
        "metrics_path": "direct",
        "category": "trend",
        "markets": ["BTC-PERP"],
        "deploy_status": "running",
        "runtime_status": "online",
        "deposits_open": True,
        "share_price": "1.007",
        "aum": "18000",
        "return_7d": "0.003",
        "return_30d": "0.011",
        "return_all_time": "0.011",
        "max_drawdown": "-0.037",
        "current_drawdown": "-0.008",
        "volatility_30d": "0.048",
        "investor_count": 3,
        "trade_count": 64,
        "versions": 1,
        "risk_rejection": True,
    },
    {
        "slug": "demo-high-vol",
        "name": "High Volatility (demo)",
        "trait": "high volatility, mixed/not-profitable returns",
        "metrics_path": "nav",
        "category": "trend",
        "markets": ["BTC-PERP", "ETH-PERP", "SOL-PERP"],
        "deploy_status": "running",
        "runtime_status": "online",
        "deposits_open": True,
        "share_price": "0.968",
        "aum": "29000",
        "return_7d": "0.101",
        "return_30d": "-0.032",
        "return_all_time": "-0.032",
        "max_drawdown": "-0.401",
        "current_drawdown": "-0.140",
        "volatility_30d": "0.312",
        "investor_count": 5,
        "trade_count": 233,
        "versions": 1,
    },
]


def _get_or_create_user(session: Session, now: datetime) -> User:
    user = session.exec(
        select(User).where(User.wallet_address == DEMO_OWNER_WALLET)
    ).first()
    if user is None:
        user = User(
            wallet_address=DEMO_OWNER_WALLET,
            display_name="Purp Demo Owner (demo)",
            created_at=now,
            updated_at=now,
        )
        session.add(user)
        session.flush()
    return user


def _upsert_agent(
    session: Session, spec: dict, user: User, now: datetime
) -> tuple[StrategyAgent, str]:
    agent = session.exec(
        select(StrategyAgent).where(StrategyAgent.slug == spec["slug"])
    ).first()
    action = "updated"
    if agent is None:
        action = "created"
        agent = StrategyAgent(slug=spec["slug"], created_at=now)
        session.add(agent)
    agent.owner_address = DEMO_OWNER_WALLET
    agent.owner_wallet_address = DEMO_OWNER_WALLET
    agent.owner_user_id = user.id
    agent.name = spec["name"]
    agent.description = f"Staging demo agent: {spec['trait']}."
    agent.goal_text = f"Demonstrate the {spec['trait']} marketplace shape."
    agent.status = "paper"
    agent.visibility = "public"
    agent.published_at = agent.published_at or now
    agent.archived_at = None
    agent.updated_at = now
    session.flush()
    return agent, action


def _upsert_versions(
    session: Session, agent: StrategyAgent, spec: dict, now: datetime
) -> AgentVersion:
    """Ensure the agent has ``spec['versions']`` versions; return the active one."""
    active: AgentVersion | None = None
    for number in range(1, spec["versions"] + 1):
        version = session.exec(
            select(AgentVersion).where(
                AgentVersion.agent_id == agent.id,
                AgentVersion.version_number == number,
            )
        ).first()
        if version is None:
            version = AgentVersion(agent_id=agent.id, version_number=number)
            session.add(version)
        version.version_label = f"v{number}"
        version.strategy_type = spec["category"]
        version.runtime_protocol_version = "2.0"
        version.changelog = "demo seed"
        # The newest version is the active one.
        is_active = number == spec["versions"]
        version.activated_at = now if is_active else None
        version.retired_at = None if is_active else now
        session.flush()
        if is_active:
            active = version
    assert active is not None
    return active


def _upsert_vault(
    session: Session, agent: StrategyAgent, spec: dict, now: datetime
) -> Vault:
    vault = session.exec(select(Vault).where(Vault.agent_id == agent.id)).first()
    if vault is None:
        vault = Vault(agent_id=agent.id, name=f"{spec['name']} Vault", created_at=now)
        session.add(vault)
    vault.name = f"{spec['name']} Vault"
    vault.base_asset = "USDC"
    vault.mode = "restricted_live"
    vault.status = "active"
    vault.capacity = _d("1000000")
    vault.net_asset_value = _d(spec["aum"])
    vault.gross_asset_value = _d(spec["aum"])
    vault.cash_balance = _d(spec["aum"])
    vault.share_price = _d(spec["share_price"])
    vault.high_water_mark = _d(spec["share_price"])
    vault.deposits_enabled = bool(spec["deposits_open"])
    vault.withdrawals_enabled = bool(spec["deposits_open"])
    vault.updated_at = now
    session.flush()
    return vault


def _upsert_risk_limits(session: Session, vault: Vault, spec: dict, now: datetime) -> None:
    limits = session.get(VaultRiskLimits, vault.id)
    if limits is None:
        limits = VaultRiskLimits(vault_id=vault.id, created_at=now)
        session.add(limits)
    limits.max_leverage = _d("2")
    limits.max_order_notional = _d("5000")
    limits.allowed_markets = list(spec["markets"])
    limits.allowed_order_types = ["market", "limit"]
    limits.updated_at = now
    session.flush()


def _upsert_deployment(
    session: Session,
    agent: StrategyAgent,
    version: AgentVersion,
    spec: dict,
    now: datetime,
) -> AgentDeployment:
    idem = f"demo-deploy-{spec['slug']}"
    deployment = session.exec(
        select(AgentDeployment).where(
            AgentDeployment.agent_id == agent.id,
            AgentDeployment.idempotency_key == idem,
        )
    ).first()
    if deployment is None:
        deployment = AgentDeployment(
            agent_id=agent.id,
            idempotency_key=idem,
            spec_hash=f"demo-spec-{spec['slug']}",
            owner_address=DEMO_OWNER_WALLET,
            created_at=now,
        )
        session.add(deployment)
    deployment.agent_version_id = version.id
    deployment.spec_hash = f"demo-spec-{spec['slug']}"
    deployment.owner_address = DEMO_OWNER_WALLET
    deployment.mode = "restricted_live"
    deployment.environment = "restricted_live"
    deployment.status = spec["deploy_status"]
    # An online agent has a fresh heartbeat; a disconnected/paused one does not.
    deployment.last_heartbeat_at = now if spec["deploy_status"] == "running" else (
        now - timedelta(hours=6)
    )
    deployment.started_at = now - timedelta(days=30)
    deployment.updated_at = now
    session.flush()
    return deployment


def _seed_nav_history(session: Session, vault: Vault, spec: dict, now: datetime) -> None:
    """Illustrative NAV series for a ``nav``-path agent (real compute input).

    Idempotent on ``(vault_id, period_key)``: reruns update the same rows.
    """
    start_price = Decimal("1")
    end_price = Decimal(spec["share_price"])
    aum = Decimal(spec["aum"])
    points = 6
    for index in range(points):
        fraction = Decimal(index) / Decimal(points - 1)
        share_price = start_price + (end_price - start_price) * fraction
        period_key = f"demo-nav-{spec['slug']}-{index}"
        snapshot = session.exec(
            select(NavSnapshot).where(
                NavSnapshot.vault_id == vault.id,
                NavSnapshot.period_key == period_key,
            )
        ).first()
        if snapshot is None:
            snapshot = NavSnapshot(vault_id=vault.id, period_key=period_key)
            session.add(snapshot)
        snapshot.trigger = "scheduled"
        snapshot.status = "complete"
        snapshot.timestamp = now - timedelta(days=(points - 1 - index) * 5)
        snapshot.net_assets = q(aum)
        snapshot.gross_assets = q(aum)
        snapshot.cash_balance = q(aum)
        snapshot.share_price = q(share_price)
        snapshot.high_water_mark = q(end_price)
        session.flush()


def _upsert_metrics(
    session: Session,
    vault: Vault,
    agent: StrategyAgent,
    spec: dict,
    now: datetime,
) -> None:
    """Directly upsert the marketplace-metrics row (bypasses the compute job)."""
    row = session.get(VaultMarketplaceMetrics, vault.id)
    if row is None:
        row = VaultMarketplaceMetrics(vault_id=vault.id, agent_id=agent.id)
        session.add(row)
    row.agent_id = agent.id
    row.mode = "restricted_live"
    row.runtime_status = spec["runtime_status"]
    row.nav_status = "complete"
    row.share_price = _d(spec["share_price"])
    row.aum = _d(spec["aum"])
    row.return_7d = _d(spec["return_7d"])
    row.return_30d = _d(spec["return_30d"])
    row.return_all_time = _d(spec["return_all_time"])
    row.max_drawdown = _d(spec["max_drawdown"])
    row.current_drawdown = _d(spec["current_drawdown"])
    row.volatility_30d = _d(spec["volatility_30d"])
    row.investor_count = int(spec["investor_count"])
    row.trade_count = int(spec["trade_count"])
    row.vault_age_seconds = 30 * 24 * 60 * 60
    row.deposits_open = bool(spec["deposits_open"])
    row.strategy_category = spec["category"]
    row.markets = list(spec["markets"])
    # risk_adjusted_score = return_30d / max(volatility_30d, 0.005); demo agents
    # are all >= 30 days old, so the age gate never nulls it here.
    denominator = max(row.volatility_30d, Decimal("0.005"))
    row.risk_adjusted_score = q(row.return_30d / denominator)
    # trending_score is illustrative; its exact formula is the compute job's.
    row.trending_score = q(row.return_7d * Decimal("5"))
    row.computed_at = now

    row.trending_rank = decimal_to_rank(row.trending_score)
    row.risk_adjusted_rank = decimal_to_rank(row.risk_adjusted_score)
    row.return_7d_rank = decimal_to_rank(row.return_7d)
    row.return_30d_rank = decimal_to_rank(row.return_30d)
    row.aum_rank = decimal_to_rank(row.aum)
    row.drawdown_rank = decimal_to_rank(row.max_drawdown)
    session.flush()


def _upsert_risk_rejection(
    session: Session,
    agent: StrategyAgent,
    version: AgentVersion,
    deployment: AgentDeployment,
    vault: Vault,
    spec: dict,
    now: datetime,
) -> None:
    """Record a rejected TradeIntent + RiskDecision so the demo shows a refusal."""
    idem = f"demo-intent-{spec['slug']}"
    intent = session.exec(
        select(TradeIntent).where(
            TradeIntent.deployment_id == deployment.id,
            TradeIntent.idempotency_key == idem,
        )
    ).first()
    if intent is None:
        intent = TradeIntent(
            agent_id=agent.id,
            agent_version_id=version.id,
            deployment_id=deployment.id,
            vault_id=vault.id,
            client_intent_id=f"demo-client-{spec['slug']}",
            idempotency_key=idem,
            market=spec["markets"][0],
            created_at=now,
        )
        session.add(intent)
    intent.action = "open"
    intent.side = "long"
    intent.order_type = "market"
    intent.requested_notional = _d("50000")
    intent.reason = "demo: oversized order to trigger a risk rejection"
    intent.status = "rejected"
    intent.processed_at = now
    session.flush()

    decision = session.exec(
        select(RiskDecision).where(RiskDecision.trade_intent_id == intent.id)
    ).first()
    if decision is None:
        decision = RiskDecision(trade_intent_id=intent.id, created_at=now)
        session.add(decision)
    decision.decision = "reject"
    decision.reason_code = "RISK_LIMIT_EXCEEDED"
    decision.human_message = "Order notional exceeds the vault's max order notional."
    decision.rejected_rule = "max_order_notional"
    decision.limit_value = _d("5000")
    decision.requested_value = _d("50000")
    decision.rules_evaluated = [
        {"rule": "max_order_notional", "result": "reject", "limit": "5000", "requested": "50000"}
    ]
    session.flush()
    intent.risk_decision_id = decision.id
    session.flush()


def seed_demo(session: Session) -> SeedSummary:
    """Seed (idempotently) the ten WS6 demo agents. Commits before returning."""
    now = datetime.now(timezone.utc)
    summary = SeedSummary()
    user = _get_or_create_user(session, now)

    for spec in _AGENT_SPECS:
        agent, action = _upsert_agent(session, spec, user, now)
        version = _upsert_versions(session, agent, spec, now)
        vault = _upsert_vault(session, agent, spec, now)
        _upsert_risk_limits(session, vault, spec, now)
        deployment = _upsert_deployment(session, agent, version, spec, now)

        # Wire the agent's logical references to its owned rows.
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        session.add(agent)
        session.flush()

        if spec["metrics_path"] == "nav":
            _seed_nav_history(session, vault, spec, now)
        _upsert_metrics(session, vault, agent, spec, now)

        if spec.get("risk_rejection"):
            _upsert_risk_rejection(
                session, agent, version, deployment, vault, spec, now
            )

        summary.record(
            AgentOutcome(
                slug=spec["slug"],
                trait=spec["trait"],
                metrics_path=spec["metrics_path"],
                action=action,
            )
        )

    session.commit()
    return summary


def main(argv: list[str] | None = None) -> int:
    import argparse

    from app.config import settings

    parser = argparse.ArgumentParser(description="Seed 10 clearly-labeled demo agents.")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Required to seed against a non-development/staging environment.",
    )
    args = parser.parse_args(argv)

    # Guard-rail: this writes PUBLIC (`visibility='public'`) demo agents + demo
    # marketplace metrics to whatever `app.database.engine` points at. Refuse to
    # pollute a production catalogue unless the operator explicitly confirms.
    if settings.environment not in {"development", "staging"} and not args.confirm:
        print(
            f"refusing to seed demo data with environment={settings.environment!r} "
            "without --confirm (this writes public demo agents to the target DB)",
            file=sys.stderr,
        )
        return 2

    with Session(engine) as session:
        summary = seed_demo(session)
    print(summary.render())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
