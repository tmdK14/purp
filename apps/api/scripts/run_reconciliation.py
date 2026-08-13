"""Reconciliation runner: make local order state match venue truth.

Without this, local `VenueOrder` rows never leave their submitted state and no
`VenueFill` rows are ever written -- so the marketplace surface reported seven
"open orders" and zero fills while the venue held no orders and no position.

Read-only with respect to the venue: it fetches authoritative state and writes
the resolution locally. It never places, cancels, or modifies an order.

Run with ``--once`` for a single pass, otherwise it loops.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timezone

import httpx
from sqlmodel import Session, select

from app.config import settings
from app.database import engine
from app.signer.read_auth import build_read_auth
from app.trading.models.live_agent import LiveAgent
from app.trading.reconciliation.service import Reconciler
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.endpoint_profile import endpoint_profile
from app.venues.lighter.read_gateway import LighterReadGateway


def _log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {msg}", flush=True)


async def cycle() -> None:
    profile = endpoint_profile(settings.lighter_environment)
    read_auth = build_read_auth(settings)
    if not read_auth.is_available():
        _log("read auth unavailable (signer url/token unset) - refusing to run")
        return
    async with httpx.AsyncClient(timeout=25.0) as http:
        gateway = LighterReadGateway(
            client=LighterReadClient(base_url=profile.api_url, http=http),
            read_auth=read_auth,
        )
        reconciler = Reconciler(read_gateway=gateway)
        now = datetime.now(timezone.utc)
        with Session(engine) as session:
            agents = session.exec(
                select(LiveAgent).where(
                    LiveAgent.environment == settings.lighter_environment
                )
            ).all()
            for agent in agents:
                if agent.venue_account_index is None:
                    continue
                try:
                    result = await reconciler.reconcile_agent(session, agent, now=now)
                except Exception as exc:  # noqa: BLE001 - one agent must not stop the rest
                    _log(f"agent {agent.agent_id}: reconcile failed "
                         f"({type(exc).__name__}: {exc}); continuing")
                    continue
                session.commit()
                incidents = ", ".join(i.reason for i in result.incidents) or "none"
                _log(f"agent {agent.agent_id}: exposure_allowed="
                     f"{result.exposure_change_allowed} incidents=[{incidents}]")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=300)
    args = ap.parse_args()
    while True:
        try:
            await cycle()
        except Exception as exc:  # noqa: BLE001 - never kill the loop
            _log(f"cycle failed ({type(exc).__name__}: {exc}); continuing")
        if args.once:
            return 0
        await asyncio.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
