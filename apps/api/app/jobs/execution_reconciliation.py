"""Background lifecycle synchronization for submitted Hyperliquid orders."""
from __future__ import annotations

import httpx
from sqlmodel import Session, select

from ..collectors.hyperliquid import HyperliquidAdapter
from ..database import engine
from ..models import AgentTradingAccount, ExecutionIntent
from ..services.execution import sync_hyperliquid_intent, sync_lighter_intent


async def sync_open_execution_intents_once() -> dict:
    synced = failed = 0
    with Session(engine) as session:
        intents = session.exec(select(ExecutionIntent).join(AgentTradingAccount).where(
            AgentTradingAccount.venue_slug.in_(["hyperliquid", "lighter"]),
            ExecutionIntent.status.in_(["submitted", "open", "partially_filled"]),
        )).all()
        async with httpx.AsyncClient(timeout=20.0) as client:
            adapter = HyperliquidAdapter(client)
            for intent in intents:
                try:
                    account = session.get(AgentTradingAccount, intent.account_id)
                    if account.venue_slug == "hyperliquid":
                        await sync_hyperliquid_intent(session, intent, adapter)
                    else:
                        await sync_lighter_intent(session, intent)
                    synced += 1
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    print(f"[execution] sync intent={intent.id} failed: {type(exc).__name__}")
    return {"synced": synced, "failed": failed}
