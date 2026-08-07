"""Account/live-product read + config routes (Plan 7, Phase 4).

Non-executing, reusing existing backends:

* fees/accounting SUMMARY (aggregates the existing `FeeEvent`/`HwmState`/
  `RefundObligation` — no collection is performed; ``collection_enabled=False``);
* per-category notification PREFERENCES (config over the existing notification
  backend);
* copy-ALLOCATION preferences + preview — configuration only, always inactive
  (`active=False`), moves no funds and submits no trades.

Nothing here signs, submits, moves funds, or enables execution.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, func, select

from app.database import get_session
from app.trading.models.allocation import AllocationPreference, NotificationPreference
from app.trading.models.fees import FeeEvent, HwmState, RefundObligation
from app.v1.live.dependencies import (
    LiveAgentContext,
    idempotency_key_header,
    live_agent_context,
    require_user,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.money import qs

router = APIRouter(prefix="/v1/live", tags=["live-account"])

_CATEGORIES = ("SYSTEM", "RISK", "STRATEGY", "RECONCILIATION", "ACCOUNT_FUNDING")
_DEFAULT_REFERENCE_EQUITY = Decimal("1000")


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Fees / accounting summary (read-only; no collection)
# --------------------------------------------------------------------------- #
class FeesSummaryOut(_Out):
    environment: str
    accrued_performance_fee: str
    settled_performance_fee: str
    fee_event_count: int
    hwm_value: Optional[str]
    hwm_version: Optional[int]
    cumulative_performance: Optional[str]
    refund_owed_count: int
    collection_enabled: bool = False


@router.get("/agents/{agent_id}/fees/summary", response_model=FeesSummaryOut)
def fees_summary(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> FeesSummaryOut:
    aid = int(ctx.live_agent.id)
    s = ctx.session

    def _fee_sum(state: str) -> Decimal:
        rows = s.exec(
            select(FeeEvent.performance_fee).where(
                FeeEvent.live_agent_id == aid, FeeEvent.obligation_state == state
            )
        ).all()
        total = Decimal(0)
        for v in rows:
            total += v if isinstance(v, Decimal) else Decimal(str(v or 0))
        return total

    count = int(
        s.exec(select(func.count()).select_from(FeeEvent).where(FeeEvent.live_agent_id == aid)).one()
    )
    hwm = s.exec(
        select(HwmState).where(HwmState.live_agent_id == aid).order_by(HwmState.hwm_version.desc())  # type: ignore[attr-defined]
    ).first()
    refund_owed = int(
        s.exec(
            select(func.count()).select_from(RefundObligation).where(
                RefundObligation.live_agent_id == aid,
                RefundObligation.status == "REFUND_OWED",
            )
        ).one()
    )
    return FeesSummaryOut(
        environment=ctx.live_agent.environment,
        accrued_performance_fee=qs(_fee_sum("ACCRUED_UNPAID")),
        settled_performance_fee=qs(_fee_sum("SETTLED")),
        fee_event_count=count,
        hwm_value=qs(hwm.hwm_value) if hwm else None,
        hwm_version=hwm.hwm_version if hwm else None,
        cumulative_performance=qs(hwm.cumulative_performance) if hwm else None,
        refund_owed_count=refund_owed,
        collection_enabled=False,
    )


# --------------------------------------------------------------------------- #
# Notification preferences (config over the existing notification backend)
# --------------------------------------------------------------------------- #
class NotificationPrefOut(_Out):
    category: str
    enabled: bool


class NotificationPrefsOut(_Out):
    environment: str
    preferences: list[NotificationPrefOut]


class NotificationPrefIn(_Out):
    category: Literal["SYSTEM", "RISK", "STRATEGY", "RECONCILIATION", "ACCOUNT_FUNDING"]
    enabled: bool


@router.get("/notification-preferences", response_model=NotificationPrefsOut)
def get_notification_prefs(
    environment: str = Query(default="mainnet", pattern="^(testnet|mainnet)$"),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
) -> NotificationPrefsOut:
    stored = {
        p.category: p.enabled
        for p in session.exec(
            select(NotificationPreference).where(
                NotificationPreference.user_id == user_id,
                NotificationPreference.environment == environment,
            )
        ).all()
    }
    return NotificationPrefsOut(
        environment=environment,
        preferences=[
            NotificationPrefOut(category=c, enabled=stored.get(c, True))
            for c in _CATEGORIES
        ],
    )


@router.put("/notification-preferences", response_model=NotificationPrefsOut)
def put_notification_pref(
    body: NotificationPrefIn,
    environment: str = Query(default="mainnet", pattern="^(testnet|mainnet)$"),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
) -> NotificationPrefsOut:
    row = session.exec(
        select(NotificationPreference).where(
            NotificationPreference.user_id == user_id,
            NotificationPreference.environment == environment,
            NotificationPreference.category == body.category,
        )
    ).first()
    if row is None:
        row = NotificationPreference(
            user_id=user_id, environment=environment, category=body.category,
            enabled=body.enabled, created_at=_now(), updated_at=_now(),
        )
    else:
        row.enabled = body.enabled
        row.updated_at = _now()
    session.add(row)
    session.commit()
    return get_notification_prefs(environment=environment, user_id=user_id, session=session)


# --------------------------------------------------------------------------- #
# Copy-allocation preferences (configuration only — never active)
# --------------------------------------------------------------------------- #
_NOT_ACTIVE = "Allocation is configured but not active"


class AllocationOut(_Out):
    id: int
    environment: str
    target_type: str
    target_id: int
    allocation_pct: str
    max_notional_usd: Optional[str]
    max_leverage: Optional[str]
    active: bool
    note: str = _NOT_ACTIVE
    created_at: datetime
    updated_at: datetime


class AllocationListOut(_Out):
    environment: str
    allocations: list[AllocationOut]


class AllocationIn(_Out):
    target_type: Literal["VAULT", "AGENT"]
    target_id: int
    allocation_pct: str
    max_notional_usd: Optional[str] = None
    max_leverage: Optional[str] = None


class AllocationPreviewOut(_Out):
    environment: str
    target_type: str
    target_id: int
    allocation_pct: str
    reference_equity_usd: str
    projected_exposure_usd: str
    active: bool = False
    blockers: list[str]
    note: str = _NOT_ACTIVE


def _alloc_out(a: AllocationPreference) -> AllocationOut:
    return AllocationOut(
        id=int(a.id), environment=a.environment, target_type=a.target_type,
        target_id=a.target_id, allocation_pct=qs(a.allocation_pct),
        max_notional_usd=qs(a.max_notional_usd) if a.max_notional_usd is not None else None,
        max_leverage=qs(a.max_leverage) if a.max_leverage is not None else None,
        active=bool(a.active), created_at=a.created_at, updated_at=a.updated_at,
    )


def _parse_pct(raw: str) -> Decimal:
    try:
        v = Decimal(raw)
    except Exception:
        raise to_http_exception(
            LiveApiError(LiveErrorCode.VALIDATION_ERROR, "allocation_pct is not a decimal")
        )
    if not (Decimal(0) <= v <= Decimal(100)):
        raise to_http_exception(
            LiveApiError(LiveErrorCode.VALIDATION_ERROR, "allocation_pct must be 0..100")
        )
    return v


def _opt_dec(name: str, raw: Optional[str]) -> Optional[Decimal]:
    if raw is None:
        return None
    try:
        return Decimal(raw)
    except Exception:
        raise to_http_exception(
            LiveApiError(LiveErrorCode.VALIDATION_ERROR, f"{name} is not a decimal")
        )


@router.get("/allocations", response_model=AllocationListOut)
def list_allocations(
    environment: str = Query(default="mainnet", pattern="^(testnet|mainnet)$"),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
) -> AllocationListOut:
    rows = session.exec(
        select(AllocationPreference).where(
            AllocationPreference.user_id == user_id,
            AllocationPreference.environment == environment,
        ).order_by(AllocationPreference.id.asc())  # type: ignore[attr-defined]
    ).all()
    return AllocationListOut(
        environment=environment, allocations=[_alloc_out(a) for a in rows]
    )


@router.put("/allocations", response_model=AllocationOut)
def put_allocation(
    body: AllocationIn,
    environment: str = Query(default="mainnet", pattern="^(testnet|mainnet)$"),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
) -> AllocationOut:
    pct = _parse_pct(body.allocation_pct)
    max_notional = _opt_dec("max_notional_usd", body.max_notional_usd)
    max_leverage = _opt_dec("max_leverage", body.max_leverage)
    row = session.exec(
        select(AllocationPreference).where(
            AllocationPreference.user_id == user_id,
            AllocationPreference.environment == environment,
            AllocationPreference.target_type == body.target_type,
            AllocationPreference.target_id == body.target_id,
        )
    ).first()
    if row is None:
        row = AllocationPreference(
            user_id=user_id, environment=environment, target_type=body.target_type,
            target_id=body.target_id, allocation_pct=pct, max_notional_usd=max_notional,
            max_leverage=max_leverage, active=False, created_at=_now(), updated_at=_now(),
        )
    else:
        row.allocation_pct = pct
        row.max_notional_usd = max_notional
        row.max_leverage = max_leverage
        row.active = False  # never active in this phase
        row.updated_at = _now()
    session.add(row)
    session.commit()
    session.refresh(row)
    return _alloc_out(row)


@router.get("/allocations/preview", response_model=AllocationPreviewOut)
def allocation_preview(
    target_type: Literal["VAULT", "AGENT"] = Query(...),
    target_id: int = Query(...),
    allocation_pct: str = Query(...),
    environment: str = Query(default="mainnet", pattern="^(testnet|mainnet)$"),
    reference_equity_usd: str = Query(default="1000"),
    user_id: int = Depends(require_user),
) -> AllocationPreviewOut:
    pct = _parse_pct(allocation_pct)
    equity = _opt_dec("reference_equity_usd", reference_equity_usd) or _DEFAULT_REFERENCE_EQUITY
    projected = (equity * pct / Decimal(100)).copy_abs()
    # Execution prerequisites do not exist in this phase; the allocation can be
    # configured but never activates. These are honest, non-fabricated blockers.
    blockers = [
        "SUBMISSION_DISABLED",
        "EXECUTION_PREREQUISITES_NOT_MET",
    ]
    return AllocationPreviewOut(
        environment=environment,
        target_type=target_type,
        target_id=target_id,
        allocation_pct=qs(pct),
        reference_equity_usd=qs(equity),
        projected_exposure_usd=qs(projected),
        active=False,
        blockers=blockers,
    )
