"""Precompute the marketplace-metrics snapshot every eligible vault publishes.

Public marketplace endpoints (later tasks) read ``VaultMarketplaceMetrics``
only -- never NAV, the price series, or investor rows directly -- so a public
list stays a cheap indexed scan no matter how expensive the underlying
computation (``compute_nav``, ``compute_performance``) is. This module is the
only writer of that table.

Eligibility (one row per eligible vault, upserted): the owning
``StrategyAgent`` has ``status != 'archived'``, ``published_at`` set,
``visibility == 'public'``, and a linked vault (``StrategyAgent.vault_id``).

Batch shape: eligible (vault, agent) pairs load in one joined query; investor
counts, latest-complete-snapshot timestamps (for trending freshness), risk
limits (for ``markets``), agent profile versions (for ``strategy_category``),
and the latest deployment per agent (for ``runtime_status``) each load in one
grouped/``IN`` query -- never a per-vault loop query. Only
``compute_nav``/``compute_performance`` run once per vault, which the
calling task explicitly allows because they read each vault's own
price/position series.

Score definitions (calculation version 1, pinned by
``test_v1_marketplace_metrics.py``):

- ``risk_adjusted_score = return_30d / max(volatility_30d, 0.005)`` when both
  exist and the vault is at least 7 days old; else NULL, which sorts last in
  any ranking that orders NULLs last.
- ``trending_score = clamp(return_7d, -0.5, 0.5) * ln(1 + aum) * freshness``,
  where ``freshness`` is 1 when the latest ``status='complete'`` NAV snapshot
  is under 2 hours old, else 0.5. NULL whenever ``return_7d`` or ``aum`` is
  unavailable -- the formula needs both, and ``aum`` must never be
  zero-substituted just to keep the score defined. Mixing return with
  adoption (AUM) and freshness is deliberate: it keeps the default
  marketplace ranking from being pure raw-return chasing.

``runtime_status`` is derived from the agent's most recently created
deployment (there is at most one active one in practice): ``running`` ->
``online``, ``degraded`` -> ``stale`` (the runtime-health job only reaches
``degraded`` once heartbeats are already lagging), everything else
(``disconnected``, ``pending``, ``starting``, ``paused``, ``stopping``,
``stopped``, ``killed``, ``failed``) -> ``offline``, and no deployment at all
-> ``none``.

``strategy_category`` is the agent's most recently created profile version's
``trading_style`` (empty string when the agent has no profile version yet).
``markets`` is the vault's ``VaultRiskLimits.allowed_markets`` (empty list
when no risk-limits row exists) -- the enforced trading set, not the agent's
aspirational goal text.

Alongside every sortable Decimal metric (``trending_score``,
``risk_adjusted_score``, ``return_7d``, ``return_30d``, ``aum``,
``max_drawdown``) this job also writes a paired ``*_rank`` int64 column via
``money.decimal_to_rank``: the metric scaled by 1e9 and saturated into
signed-64-bit range, NULL exactly when the metric is NULL. The public explore
endpoint orders and filters on these ranks in SQL instead of the
``PreciseNumeric`` columns themselves (see ``app/v1/public_routes.py``).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func
from sqlmodel import Session, select

from ...models import AgentDeployment, AgentProfileVersion, StrategyAgent
from ..money import add, decimal_to_rank, div, dln, mul, q
from ..models import NavSnapshot, Vault, VaultAccount, VaultMarketplaceMetrics, VaultRiskLimits
from .nav import compute_nav
from .returns import compute_performance


ZERO = q(Decimal(0))
ONE = q(Decimal(1))
_MIN_VOLATILITY = Decimal("0.005")
_RETURN_CLAMP = Decimal("0.5")
_RISK_ADJUSTED_MIN_AGE_SECONDS = 7 * 24 * 60 * 60
_TRENDING_FRESH_WINDOW = timedelta(hours=2)
_FULL_FRESHNESS = Decimal("1")
_STALE_FRESHNESS = Decimal("0.5")

_OFFLINE_STATUSES = frozenset(
    {"disconnected", "pending", "starting", "paused", "stopping", "stopped", "killed", "failed"}
)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _clamp(value: Decimal, lo: Decimal, hi: Decimal) -> Decimal:
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def _runtime_status(deployment: AgentDeployment | None) -> str:
    if deployment is None:
        return "none"
    if deployment.status == "running":
        return "online"
    if deployment.status == "degraded":
        return "stale"
    return "offline"


def _risk_adjusted_score(
    *, return_30d: Decimal | None, volatility_30d: Decimal | None, vault_age_seconds: int
) -> Decimal | None:
    if return_30d is None or volatility_30d is None:
        return None
    if vault_age_seconds < _RISK_ADJUSTED_MIN_AGE_SECONDS:
        return None
    denominator = volatility_30d if volatility_30d > _MIN_VOLATILITY else _MIN_VOLATILITY
    return q(div(return_30d, denominator))


def _trending_score(
    *, return_7d: Decimal | None, aum: Decimal | None, freshness: Decimal
) -> Decimal | None:
    if return_7d is None or aum is None:
        return None
    if aum < 0:
        return None
    clamped = _clamp(return_7d, -_RETURN_CLAMP, _RETURN_CLAMP)
    log_term = dln(q(add(ONE, aum))) if aum > 0 else ZERO
    return q(mul(mul(clamped, log_term), freshness))


def refresh_marketplace_metrics(session: Session, *, now: datetime) -> int:
    """Recompute and upsert one row per eligible vault. Returns the row count."""
    pairs = session.exec(
        select(Vault, StrategyAgent)
        .join(StrategyAgent, StrategyAgent.id == Vault.agent_id)
        .where(
            StrategyAgent.status != "archived",
            StrategyAgent.published_at.is_not(None),
            StrategyAgent.visibility == "public",
            StrategyAgent.vault_id.is_not(None),
        )
    ).all()
    if not pairs:
        return 0

    vault_ids = [vault.id for vault, _agent in pairs]
    agent_ids = [agent.id for _vault, agent in pairs]

    investor_counts = dict(
        session.exec(
            select(VaultAccount.vault_id, func.count(VaultAccount.id))
            .where(VaultAccount.vault_id.in_(vault_ids), VaultAccount.share_balance > 0)
            .group_by(VaultAccount.vault_id)
        ).all()
    )

    latest_complete_at = dict(
        session.exec(
            select(NavSnapshot.vault_id, func.max(NavSnapshot.timestamp))
            .where(NavSnapshot.vault_id.in_(vault_ids), NavSnapshot.status == "complete")
            .group_by(NavSnapshot.vault_id)
        ).all()
    )

    risk_limits_rows = session.exec(
        select(VaultRiskLimits).where(VaultRiskLimits.vault_id.in_(vault_ids))
    ).all()
    markets_by_vault = {row.vault_id: list(row.allowed_markets) for row in risk_limits_rows}

    deployments = session.exec(
        select(AgentDeployment).where(AgentDeployment.agent_id.in_(agent_ids))
    ).all()
    latest_deployment_by_agent: dict[int, AgentDeployment] = {}
    for deployment in deployments:
        current = latest_deployment_by_agent.get(deployment.agent_id)
        key = deployment.last_heartbeat_at or deployment.created_at
        current_key = None
        if current is not None:
            current_key = current.last_heartbeat_at or current.created_at
        if current is None or _as_utc(key) > _as_utc(current_key):
            latest_deployment_by_agent[deployment.agent_id] = deployment

    profile_version_ids = [
        agent.active_profile_version_id
        for _vault, agent in pairs
        if agent.active_profile_version_id is not None
    ]
    profiles_by_id: dict[int, AgentProfileVersion] = {}
    if profile_version_ids:
        profile_rows = session.exec(
            select(AgentProfileVersion).where(AgentProfileVersion.id.in_(profile_version_ids))
        ).all()
        profiles_by_id = {row.id: row for row in profile_rows}

    existing_rows = session.exec(
        select(VaultMarketplaceMetrics).where(VaultMarketplaceMetrics.vault_id.in_(vault_ids))
    ).all()
    existing_rows_by_vault = {row.vault_id: row for row in existing_rows}

    written = 0
    for vault, agent in pairs:
        nav_result = compute_nav(session, vault, now=now)
        performance = compute_performance(session, vault, now=now)

        nav_status = "complete" if nav_result.available else "unavailable"
        share_price = nav_result.share_price if nav_result.available else None
        aum = nav_result.net_asset_value if nav_result.available else None

        latest_ts = latest_complete_at.get(vault.id)
        if latest_ts is not None and _as_utc(now) - _as_utc(latest_ts) < _TRENDING_FRESH_WINDOW:
            freshness = _FULL_FRESHNESS
        else:
            freshness = _STALE_FRESHNESS

        risk_adjusted_score = _risk_adjusted_score(
            return_30d=performance.return_30d,
            volatility_30d=performance.volatility,
            vault_age_seconds=performance.vault_age_seconds,
        )
        trending_score = _trending_score(
            return_7d=performance.return_7d, aum=aum, freshness=freshness
        )

        profile = None
        if agent.active_profile_version_id is not None:
            profile = profiles_by_id.get(agent.active_profile_version_id)
        strategy_category = profile.trading_style if profile is not None else ""

        deployment = latest_deployment_by_agent.get(agent.id)
        deposits_open = bool(
            vault.deposits_enabled and vault.status == "active" and vault.mode == "paper"
        )

        row = existing_rows_by_vault.get(vault.id)
        if row is None:
            row = VaultMarketplaceMetrics(vault_id=vault.id)

        row.agent_id = agent.id
        row.mode = vault.mode
        row.runtime_status = _runtime_status(deployment)
        row.share_price = share_price
        row.aum = aum
        row.return_7d = performance.return_7d
        row.return_30d = performance.return_30d
        row.return_all_time = performance.return_all_time
        row.max_drawdown = performance.max_drawdown
        row.current_drawdown = performance.current_drawdown
        row.volatility_30d = performance.volatility
        row.investor_count = int(investor_counts.get(vault.id, 0))
        row.trade_count = performance.trade_count
        row.vault_age_seconds = performance.vault_age_seconds
        row.deposits_open = deposits_open
        row.strategy_category = strategy_category
        row.markets = markets_by_vault.get(vault.id, [])
        row.nav_status = nav_status
        row.risk_adjusted_score = risk_adjusted_score
        row.trending_score = trending_score
        row.computed_at = now

        row.trending_rank = decimal_to_rank(trending_score)
        row.risk_adjusted_rank = decimal_to_rank(risk_adjusted_score)
        row.return_7d_rank = decimal_to_rank(performance.return_7d)
        row.return_30d_rank = decimal_to_rank(performance.return_30d)
        row.aum_rank = decimal_to_rank(aum)
        row.drawdown_rank = decimal_to_rank(performance.max_drawdown)

        session.add(row)
        written += 1

    session.flush()
    return written
