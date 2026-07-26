"""Bounded, owner-free projections for authenticated custom runtimes."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import or_
from sqlmodel import Session, select

from ..config import settings
from ..models import AgentDeployment, StrategyAgent
from .compatibility import evaluate_compatibility
from .errors import ErrorCode, V1Error
from .feature_flags import FeatureFlag, is_feature_enabled
from .models import FeatureFlagOverride, NavSnapshot, Position, Vault, VaultRiskLimits
from .runtime_auth import RuntimePrincipal
from .schemas import (
    MAX_ALLOWED_MARKET_LENGTH,
    MAX_ALLOWED_MARKETS,
    MAX_ALLOWED_ORDER_TYPE_LENGTH,
    MAX_ALLOWED_ORDER_TYPES,
    RuntimeContextOut,
    RuntimePositionOut,
    RuntimeRiskLimitsOut,
)


MAX_RUNTIME_POSITIONS = 500


def _decimal(value: Decimal) -> str:
    return format(value, "f")


def _optional_decimal(value: Decimal | None) -> str | None:
    return None if value is None else _decimal(value)


def _position_out(position: Position) -> RuntimePositionOut:
    return RuntimePositionOut(
        market=position.market,
        side=position.side,
        quantity=_decimal(position.quantity),
        entry_price=_decimal(position.entry_price),
        mark_price=_decimal(position.mark_price),
        notional=_decimal(position.notional),
        leverage=_decimal(position.leverage),
        unrealized_pnl=_decimal(position.unrealized_pnl),
        realized_pnl=_decimal(position.realized_pnl),
        liquidation_price=_optional_decimal(position.liquidation_price),
        status=position.status,
        opened_at=position.opened_at,
        updated_at=position.updated_at,
    )


def _bounded_allowlist(
    values: list[str], *, count: int, item_length: int
) -> list[str]:
    return sorted(
        {
            value.strip()
            for value in values
            if isinstance(value, str)
            and value.strip()
            and len(value.strip()) <= item_length
        }
    )[:count]


def _risk_out(limits: VaultRiskLimits) -> RuntimeRiskLimitsOut:
    return RuntimeRiskLimitsOut(
        vault_id=limits.vault_id,
        max_leverage=_decimal(limits.max_leverage),
        max_position_notional=_decimal(limits.max_position_notional),
        max_position_pct_nav=_decimal(limits.max_position_pct_nav),
        max_total_exposure_pct_nav=_decimal(limits.max_total_exposure_pct_nav),
        max_market_exposure_pct_nav=_decimal(limits.max_market_exposure_pct_nav),
        max_daily_loss_pct=_decimal(limits.max_daily_loss_pct),
        max_drawdown_pct=_decimal(limits.max_drawdown_pct),
        max_order_notional=_decimal(limits.max_order_notional),
        max_orders_per_minute=limits.max_orders_per_minute,
        max_slippage_bps=limits.max_slippage_bps,
        minimum_liquidity=_decimal(limits.minimum_liquidity),
        allowed_markets=_bounded_allowlist(
            limits.allowed_markets,
            count=MAX_ALLOWED_MARKETS,
            item_length=MAX_ALLOWED_MARKET_LENGTH,
        ),
        allowed_order_types=_bounded_allowlist(
            limits.allowed_order_types,
            count=MAX_ALLOWED_ORDER_TYPES,
            item_length=MAX_ALLOWED_ORDER_TYPE_LENGTH,
        ),
        cooldown_seconds=limits.cooldown_seconds,
        close_only=limits.close_only,
        updated_at=limits.updated_at,
    )


def _load_context_projection(session: Session, principal: RuntimePrincipal):
    latest_nav_id = (
        select(NavSnapshot.id)
        .where(NavSnapshot.vault_id == Vault.id)
        .order_by(NavSnapshot.timestamp.desc(), NavSnapshot.id.desc())
        .limit(1)
        .correlate(Vault)
        .scalar_subquery()
    )
    statement = (
        select(StrategyAgent, AgentDeployment, Vault, VaultRiskLimits, NavSnapshot)
        .join(
            AgentDeployment,
            (AgentDeployment.agent_id == StrategyAgent.id)
            & (AgentDeployment.id == principal.deployment_id),
        )
        .join(Vault, Vault.agent_id == StrategyAgent.id)
        .join(VaultRiskLimits, VaultRiskLimits.vault_id == Vault.id)
        .outerjoin(NavSnapshot, NavSnapshot.id == latest_nav_id)
        .where(
            StrategyAgent.id == principal.agent_id,
            AgentDeployment.agent_version_id == principal.agent_version_id,
        )
    )
    projection = session.exec(statement).one_or_none()
    if projection is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Runtime vault context is unavailable",
        )
    agent, deployment, vault, limits, nav = projection
    if vault.base_asset != "USDC":
        raise V1Error(
            409,
            ErrorCode.ENVIRONMENT_DENIED,
            "Runtime vault base asset is unsupported",
        )
    return agent, deployment, vault, limits, nav


def _load_positions(
    session: Session, principal: RuntimePrincipal, vault_id: int
) -> list[Position]:
    return list(
        session.exec(
            select(Position)
            .where(
                Position.vault_id == vault_id,
                Position.agent_id == principal.agent_id,
                Position.status == "open",
            )
            .order_by(Position.market, Position.id)
            .limit(MAX_RUNTIME_POSITIONS)
        ).all()
    )


def _feature_flags(
    session: Session, *, agent_id: int, owner_user_id: int | None
) -> dict[str, bool]:
    flags = list(FeatureFlag)
    subject_filters = [
        (FeatureFlagOverride.subject_type == "agent")
        & (FeatureFlagOverride.subject_id == str(agent_id)),
        (FeatureFlagOverride.subject_type == "global")
        & (FeatureFlagOverride.subject_id == "*"),
    ]
    if owner_user_id is not None:
        subject_filters.append(
            (FeatureFlagOverride.subject_type == "user")
            & (FeatureFlagOverride.subject_id == str(owner_user_id))
        )
    overrides = session.exec(
        select(FeatureFlagOverride).where(
            FeatureFlagOverride.flag_name.in_([flag.value for flag in flags]),
            or_(*subject_filters),
        )
    ).all()
    by_subject = {
        (record.flag_name, record.subject_type, record.subject_id): record.enabled
        for record in overrides
    }
    resolved: dict[str, bool] = {}
    for flag in flags:
        candidates = [("agent", str(agent_id))]
        if owner_user_id is not None:
            candidates.append(("user", str(owner_user_id)))
        candidates.append(("global", "*"))
        value = None
        for subject_type, subject_id in candidates:
            key = (flag.value, subject_type, subject_id)
            if key in by_subject:
                value = by_subject[key]
                break
        resolved[flag.value] = (
            value
            if value is not None
            else is_feature_enabled(flag, config=settings)
        )
    return resolved


def build_runtime_context(
    session: Session, principal: RuntimePrincipal
) -> RuntimeContextOut:
    agent, deployment, vault, limits, nav = _load_context_projection(session, principal)
    positions = _load_positions(session, principal, vault.id)
    risk = _risk_out(limits)
    close_only = limits.close_only or deployment.status in {"paused", "stopping"}
    return RuntimeContextOut(
        agent_id=principal.agent_id,
        agent_name=agent.name,
        agent_version_id=principal.agent_version_id,
        agent_version_number=principal.agent_version_number,
        deployment_id=principal.deployment_id,
        deployment_mode=deployment.mode,
        deployment_status=deployment.status,
        vault_id=vault.id,
        base_asset="USDC",
        simulated_cash=_decimal(nav.cash_balance if nav is not None else vault.net_asset_value),
        nav=_decimal(nav.net_assets if nav is not None else vault.net_asset_value),
        positions=[_position_out(position) for position in positions],
        risk_limits=risk,
        allowed_markets=risk.allowed_markets,
        allowed_order_types=risk.allowed_order_types,
        compatibility=evaluate_compatibility(
            principal.protocol_version, principal.sdk_version
        ),
        feature_flags=_feature_flags(
            session, agent_id=principal.agent_id, owner_user_id=agent.owner_user_id
        ),
        close_only=close_only,
        must_stop=deployment.status == "stopping",
        server_time=datetime.now(timezone.utc),
    )


def read_runtime_positions(
    session: Session, principal: RuntimePrincipal
) -> list[RuntimePositionOut]:
    positions = session.exec(
        select(Position)
        .join(Vault, Position.vault_id == Vault.id)
        .where(
            Vault.agent_id == principal.agent_id,
            Position.agent_id == principal.agent_id,
            Position.status == "open",
        )
        .order_by(Position.market, Position.id)
        .limit(MAX_RUNTIME_POSITIONS)
    ).all()
    return [_position_out(position) for position in positions]


def read_runtime_risk_limits(
    session: Session, principal: RuntimePrincipal
) -> RuntimeRiskLimitsOut:
    limits = session.exec(
        select(VaultRiskLimits)
        .join(Vault, VaultRiskLimits.vault_id == Vault.id)
        .where(Vault.agent_id == principal.agent_id)
    ).one_or_none()
    if limits is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Runtime risk limits are unavailable",
        )
    return _risk_out(limits)
