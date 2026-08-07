"""Shared seeding for execution-gateway tests (Plan 2)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlmodel import Session

from app.models import StrategyAgent
from app.trading.models.live_agent import (
    EffectiveRiskAuthorization,
    LiveAgent,
    RiskMandateVersion,
)
from app.v1.models import AgentVersion


@dataclass(frozen=True)
class LiveAgentContext:
    live_agent_id: int
    venue_account_index: int
    strategy_version_id: int
    mandate_version_id: int
    effective_risk_authorization_id: int


def seed_live_agent(
    session: Session, *, venue_account_index: int = 11, owner: str = "0xabc"
) -> LiveAgentContext:
    sa = StrategyAgent(owner_address=owner)
    session.add(sa)
    session.commit()
    session.refresh(sa)

    agent = LiveAgent(
        agent_id=sa.id, environment="testnet", venue_account_index=venue_account_index
    )
    session.add(agent)
    session.commit()
    session.refresh(agent)

    version = AgentVersion(agent_id=sa.id, version_number=1, strategy_config={})
    mandate = RiskMandateVersion(
        live_agent_id=agent.id,
        version_number=1,
        permitted_markets=["ETH"],
        normal_slippage_bps=Decimal("10"),
        max_emergency_slippage_bps=Decimal("50"),
    )
    session.add(version)
    session.add(mandate)
    session.commit()
    session.refresh(version)
    session.refresh(mandate)

    auth = EffectiveRiskAuthorization(
        live_agent_id=agent.id,
        mandate_version_id=mandate.id,
        authorized_at=datetime.now(timezone.utc),
        idempotency_key=f"auth-{agent.id}",
    )
    session.add(auth)
    session.commit()
    session.refresh(auth)

    return LiveAgentContext(
        live_agent_id=agent.id,
        venue_account_index=venue_account_index,
        strategy_version_id=version.id,
        mandate_version_id=mandate.id,
        effective_risk_authorization_id=auth.id,
    )
