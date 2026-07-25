"""Venue position reconciliation, for every venue an agent can reach.

Reconciliation answers the only question that matters before a live order: does
the venue agree with what we think we hold? Without a recent answer, an exit
targets a position that may not exist and a risk limit is measured against a
portfolio we invented.

Two things were wrong before this module. Reconciliation existed only for
Hyperliquid and only as an operator-triggered endpoint, so it went stale on its
own; and Lighter had no path at all, which meant enabling it for live trading
would have traded with no venue comparison whatsoever. Both venues normalise to
the same position shape, so one implementation covers them — the split was never
necessary.

`agent_live` refuses to send an order when the newest reconciliation for an
account is older than `agent_live_max_reconciliation_age_seconds`, which is what
turns a missing reconciler into a refusal rather than a silent assumption.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import httpx
from sqlmodel import Session, select

from ..collectors.hyperliquid import HyperliquidAdapter
from ..collectors.lighter import LighterAdapter
from ..config import settings
from ..models import AgentTradingAccount, PositionReconciliation, utcnow
from ..v1.observability.metrics import RECONCILIATION_MISMATCH_TOTAL

SUPPORTED_VENUES = ("hyperliquid", "lighter")


class ReconciliationUnavailable(Exception):
    """The account cannot be reconciled, with a reason worth showing."""


@dataclass
class Reconciled:
    record: PositionReconciliation
    drift_status: str
    daily_loss_usd: float
    kill_switch_engaged: bool


async def fetch_account_state(account: AgentTradingAccount) -> dict:
    """Read live account value and positions from the account's venue.

    Returns the collectors' normalised shape — `account_value_usd`,
    `total_notional_usd`, and `positions` as `{coin, signed_size, notional_usd,
    …}` — which is identical across both venues and is what `detect_drift`
    consumes.
    """
    venue = (account.venue_slug or "").lower()
    if venue not in SUPPORTED_VENUES:
        raise ReconciliationUnavailable(f"{account.venue_slug} cannot be reconciled")

    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
        if venue == "hyperliquid":
            return await HyperliquidAdapter(client).fetch_wallet_state(account.owner_address)

        # Lighter identifies accounts by index rather than address. Without one
        # there is nothing to query, and guessing would reconcile against
        # somebody else's account — refuse instead.
        if account.venue_account_index is None:
            raise ReconciliationUnavailable(
                "this Lighter account has no venue_account_index, so its positions "
                "cannot be located"
            )
        return await LighterAdapter(client).fetch_wallet_state(str(account.venue_account_index))


def record_reconciliation(
    session: Session, account: AgentTradingAccount, state: dict
) -> Reconciled:
    """Persist one comparison and apply the daily-loss kill switch.

    The loss baseline is the first reconciliation of the current UTC day, matching
    how the runtime rolls its own daily limit — otherwise "daily" quietly becomes
    "since this account was created".
    """
    today = datetime.now(timezone.utc).date()
    history = session.exec(
        select(PositionReconciliation)
        .where(PositionReconciliation.account_id == account.id)
        .order_by(PositionReconciliation.timestamp.asc())
    ).all()
    baseline = next((item for item in history if item.timestamp.date() == today), None)

    account_value = float(state.get("account_value_usd") or 0.0)
    loss = max(0.0, baseline.account_value_usd - account_value) if baseline else 0.0

    breached = loss >= account.max_daily_loss_usd
    drift_status = "daily_loss_breached" if breached else "within_policy"
    if breached:
        RECONCILIATION_MISMATCH_TOTAL.inc()
    if breached and not account.kill_switch:
        # Engaged here rather than left to the caller: a breach detected by a
        # scheduled pass must stop trading even though no human is watching.
        account.kill_switch = True
        session.add(account)

    positions = state.get("positions") or []
    record = PositionReconciliation(
        account_id=account.id,
        account_value_usd=account_value,
        total_notional_usd=float(state.get("total_notional_usd") or 0.0),
        position_count=len(positions),
        drift_status=drift_status,
        details_json=json.dumps(
            {"daily_loss_usd": loss, "positions": positions}, default=str
        ),
    )
    session.add(record)
    session.flush()
    return Reconciled(
        record=record,
        drift_status=drift_status,
        daily_loss_usd=loss,
        kill_switch_engaged=breached,
    )


async def reconcile_account(session: Session, account: AgentTradingAccount) -> Reconciled:
    """Fetch and record one account's venue state."""
    state = await fetch_account_state(account)
    return record_reconciliation(session, account, state)


def accounts_needing_reconciliation(
    session: Session, *, max_age_seconds: int, limit: int = 25
) -> list[AgentTradingAccount]:
    """Active accounts whose newest comparison is missing or too old.

    Kill-switched accounts are included on purpose: they still hold positions,
    and an operator deciding whether it is safe to re-enable one needs current
    numbers rather than the stale ones from the moment it tripped.
    """
    accounts = session.exec(
        select(AgentTradingAccount).where(AgentTradingAccount.status == "active")
    ).all()

    now = utcnow()
    due: list[AgentTradingAccount] = []
    for account in accounts:
        if (account.venue_slug or "").lower() not in SUPPORTED_VENUES:
            continue
        latest = session.exec(
            select(PositionReconciliation)
            .where(PositionReconciliation.account_id == account.id)
            .order_by(PositionReconciliation.timestamp.desc())
        ).first()
        if latest is None:
            due.append(account)
            continue
        stamp = latest.timestamp
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if (now - stamp).total_seconds() >= max_age_seconds:
            due.append(account)
        if len(due) >= limit:
            break
    return due


async def reconcile_due_accounts(session: Session, *, max_age_seconds: int) -> dict:
    """Reconcile every account whose comparison has gone stale.

    Refresh happens at half the staleness limit so an account is normally
    reconciled *before* it would block a live order, rather than only after a
    trade has already been refused.

    One account failing does not stop the others: a venue outage on Lighter must
    not leave Hyperliquid accounts unreconciled too.
    """
    refresh_at = max(30, max_age_seconds // 2)
    due = accounts_needing_reconciliation(session, max_age_seconds=refresh_at)

    reconciled = 0
    failures: list[str] = []
    for account in due:
        try:
            await reconcile_account(session, account)
            reconciled += 1
        except ReconciliationUnavailable as exc:
            failures.append(f"account {account.id}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"account {account.id}: {type(exc).__name__}")
    if reconciled:
        session.commit()
    return {"due": len(due), "reconciled": reconciled, "failures": failures}
