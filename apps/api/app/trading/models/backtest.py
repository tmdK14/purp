"""Historical backtest persistence (Plan 5).

A backtest is strictly HISTORICAL: it is computed from past market data and is
never live execution, never a prediction, and never a guarantee of future
results. Append-only fact with a mutable status/result while the job runs.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Column, JSON
from sqlmodel import Field, SQLModel

from app.v1.models import utcnow

_ENV_CHECK = "environment IN ('testnet','mainnet')"


class LiveBacktest(SQLModel, table=True):
    __tablename__ = "live_backtests"
    __table_args__ = (
        CheckConstraint(_ENV_CHECK, name="ck_backtest_environment"),
        CheckConstraint(
            "status IN ('PENDING','RUNNING','COMPLETE','FAILED')", name="ck_backtest_status"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(index=True)
    environment: str = Field(index=True)
    strategy_version_id: int
    market: str
    period_start: datetime
    period_end: datetime
    status: str = Field(default="PENDING", index=True)  # mutable
    result_json: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)
