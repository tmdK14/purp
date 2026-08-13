"""Live strategy runner for agent 6: ETH spike-fade mean reversion.

Connects the pure signal in ``app.trading.strategy.mean_reversion`` to the
execution path that has been verified end to end on mainnet: risk gate ->
durable order intent -> fenced agent lease -> isolated signer -> venue.

Posture:

* ONE market (ETH), ONE position at a time, sized at the venue minimum.
* Entry is a marketable limit; the exit is REDUCE-ONLY, so a bug in the exit
  path can only ever reduce exposure, never open new risk.
* Every cycle re-reads the venue as the source of truth for whether a position
  exists. Local state is never trusted for that.
* Any error ends the cycle without trading. The loop keeps running; it does not
  retry into an unknown state, because an unresolved order must block new
  exposure rather than race it.

Run with ``--once`` for a single cycle (used for verification), otherwise it
loops on the bar interval.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal

import httpx
from sqlmodel import Session, select

from app.config import settings
from app.database import engine
from app.trading.coordination import WorkflowPriority, acquire, release, validate
from app.trading.execution.live_submission import LiveSubmissionCoordinator
from app.trading.execution.preparation import OrderPreparationRequest
from app.trading.execution.signer_dispatch import (
    SignerAccountBinding,
    SignerDispatchClient,
)
from app.trading.models.live_agent import (
    EffectiveRiskAuthorization,
    LiveAgent,
    RiskMandateVersion,
)
from app.models import AgentDeployment, StrategyAgent
from app.v1.models import AgentVersion
from app.trading.strategy.mean_reversion import (
    MeanReversionConfig,
    compute_sigma_bps,
    evaluate_entry,
    evaluate_exit,
)
from app.venues.lighter.types import MarketMeta

AGENT_ID = 6
MARKET_ID = 0
MARKET = "ETH"
VENUE = "https://api.rh.lighter.xyz"
CFG = MeanReversionConfig()
#: Cross the touch by this much so a marketable limit actually fills.
CROSS_BPS = Decimal("10")
#: How often to prove liveness while waiting for the next evaluation.
#:
#: MUST stay below ``settings.runtime_degraded_seconds`` (45s), or the API's
#: runtime-health monitor would mark the deployment degraded between two
#: perfectly healthy 15-minute cycles and the agent would flap online/offline.
#: The beat is emitted from inside the wait loop rather than a background task
#: on purpose: it should prove the LOOP is alive and advancing, so a cycle that
#: hangs stops the heartbeat instead of a side thread cheerfully reporting
#: health while nothing is being evaluated.
HEARTBEAT_SECONDS = 20


def _log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {msg}", flush=True)


async def _get(client: httpx.AsyncClient, path: str, params: dict) -> dict:
    r = await client.get(f"{VENUE}/api/v1/{path}", params=params, timeout=25)
    r.raise_for_status()
    body = r.json()
    if body.get("code") != 200:
        raise RuntimeError(f"venue {path} returned code {body.get('code')}")
    return body


#: One hourly bar, in seconds. Used to decide whether a bar has CLOSED.
_BAR_SECONDS = 3600


async def _closes(client: httpx.AsyncClient, bars: int) -> list[Decimal]:
    """Closes of COMPLETED hourly bars, most recent last.

    The venue returns the bar currently being formed as the last element. Left
    in, it silently breaks the strategy: the rule is defined on "the last
    COMPLETED hourly bar", but ``evaluate_entry`` reads ``closes[-1]``, so it
    measured how far price had moved *so far this hour* against a sigma built
    from whole-hour returns -- two different quantities.

    The practical effect was that the strategy never fired. A spike only becomes
    a completed bar at the top of the hour, and by the next cycle a fresh,
    nearly-flat in-progress bar had already pushed it to ``closes[-2]``, so the
    move the strategy exists to fade was never the one it tested. Agent 6 ran
    for hours logging "flat | no signal" straight through a -62bps 2-sigma bar
    for exactly this reason.

    Bars are filtered by their own start timestamp rather than by dropping the
    last element: on an exact hour boundary the final bar may legitimately be
    complete, and dropping by position would discard a real one.
    """
    now = int(time.time())
    body = await _get(
        client,
        "candles",
        {
            "market_id": MARKET_ID,
            "resolution": "1h",
            "start_timestamp": now - bars * 3600 * 2,
            "end_timestamp": now,
            "count_back": bars,
            "set_timestamp_to_end": "false",
        },
    )
    out: list[Decimal] = []
    for candle in body.get("c", []):
        if candle.get("c") is None:
            continue
        start = candle.get("t")
        if start is not None:
            start_s = int(start) / 1000 if int(start) > 1_000_000_000_000 else int(start)
            if start_s + _BAR_SECONDS > now:
                continue  # still forming; not a completed bar
        out.append(Decimal(str(candle["c"])))
    return out


def _heartbeat() -> None:
    """Record that this loop is alive and advancing.

    Without this the agent's only liveness signal was whether it happened to
    place an order, so a runner that was up but never trading was
    indistinguishable from one that had died -- which is exactly the state this
    agent sat in, undetected, until someone thought to look. The marketplace
    surface reported ``runtime_status: "none"`` throughout and was, technically,
    telling the truth: no deployment was reporting anything at all.

    Writes the deployment row the API's existing runtime-health monitor already
    watches, so staleness handling comes for free: it moves running -> degraded
    after ``runtime_degraded_seconds`` and -> disconnected after
    ``runtime_disconnected_seconds``. That matters more than the beat itself --
    a heartbeat that only ever writes "running" would leave the card claiming
    Online forever after the process died, which is worse than admitting
    nothing is known.

    Never raises: a monitoring write must not be able to take down the trading
    loop it is monitoring.
    """
    try:
        with Session(engine) as session:
            deployment = session.exec(
                select(AgentDeployment)
                .where(AgentDeployment.agent_id == AGENT_ID)
                .where(AgentDeployment.archived == False)  # noqa: E712
                .order_by(AgentDeployment.id.desc())
            ).first()
            now = datetime.now(timezone.utc)
            if deployment is None:
                agent = session.get(StrategyAgent, AGENT_ID)
                # A deployment MUST reference a version
                # (ck_agent_deployment_version_reference). `current_version_id`
                # is not set on agents created through the onboarding path, so
                # resolve the version from the versions table instead of
                # trusting that pointer.
                version = session.exec(
                    select(AgentVersion)
                    .where(AgentVersion.agent_id == AGENT_ID)
                    .order_by(AgentVersion.id.desc())
                ).first()
                if version is None:
                    _log("heartbeat: no agent version to attach a deployment to; skipping")
                    return
                deployment = AgentDeployment(
                    agent_id=AGENT_ID,
                    agent_version_id=version.id,
                    spec_hash=f"strategy-runner-{MARKET.lower()}-mean-reversion",
                    owner_address=(agent.owner_address if agent is not None else ""),
                    idempotency_key="agent6-strategy-runner",
                    mode="restricted_live",
                    environment="restricted_live",
                    status="running",
                    started_at=now,
                )
            deployment.status = "running"
            deployment.last_heartbeat_at = now
            deployment.last_run_at = now
            session.add(deployment)
            session.commit()
    except Exception as exc:  # noqa: BLE001 - monitoring must never break trading
        _log(f"heartbeat failed ({type(exc).__name__}); continuing")


async def _position(client: httpx.AsyncClient) -> tuple[Decimal, Decimal]:
    """Venue-truth position for our market: ``(signed_size, avg_entry)``."""
    body = await _get(client, "account", {"by": "index", "value": settings.mainnet_account_index})
    acct = body["accounts"][0]
    for p in acct.get("positions", []):
        if int(p.get("market_id", -1)) != MARKET_ID:
            continue
        size = Decimal(str(p.get("position") or "0"))
        if size == 0:
            continue
        signed = size if int(p.get("sign", 1)) > 0 else -size
        return signed, Decimal(str(p.get("avg_entry_price") or "0"))
    return Decimal(0), Decimal(0)


async def _touch(client: httpx.AsyncClient) -> tuple[Decimal, Decimal]:
    body = await _get(client, "orderBookOrders", {"market_id": MARKET_ID, "limit": 1})
    asks, bids = body.get("asks") or [], body.get("bids") or []
    if not asks or not bids:
        raise RuntimeError("empty order book")
    return Decimal(str(bids[0]["price"])), Decimal(str(asks[0]["price"]))


async def _submit(session: Session, *, side: str, qty: Decimal, limit: Decimal,
                  reduce_only: bool, tag: str) -> str:
    """Route one order through the verified coordinator path."""
    agent = session.exec(select(LiveAgent).where(LiveAgent.agent_id == AGENT_ID)).first()
    mandate = session.get(RiskMandateVersion, agent.active_mandate_version_id)
    auth = session.exec(
        select(EffectiveRiskAuthorization).where(
            EffectiveRiskAuthorization.live_agent_id == agent.id
        )
    ).first()
    idem = f"mr-{tag}-{int(time.time())}"
    req = OrderPreparationRequest(
        live_agent_id=agent.id,
        venue_account_index=settings.mainnet_account_index,
        api_key_index=settings.mainnet_api_key_index,
        strategy_version_id=agent.active_strategy_version_id,
        mandate_version_id=mandate.id,
        effective_risk_authorization_id=auth.id,
        market=MARKET,
        market_id=MARKET_ID,
        side=side,
        reduce_only=reduce_only,
        quantity=qty,
        limit_price=limit,
        slippage_bps=mandate.normal_slippage_bps,
        expected_pre_position=Decimal(0),
        max_post_position=qty,
        max_notional=mandate.max_single_order_notional,
        order_expiry_ms=int(time.time() * 1000) + 60000,
        nonce=0,
        environment=settings.lighter_environment,
        idempotency_key=idem,
        correlation_id=f"live:{idem}",
    )
    meta = MarketMeta(
        market_id=MARKET_ID, symbol=MARKET, status="active",
        size_decimals=4, price_decimals=2,
        min_base_amount=Decimal("0.0050"), min_quote_amount=Decimal("10.000000"),
        taker_fee=Decimal(0), maker_fee=Decimal(0),
    )
    now = datetime.now(timezone.utc)
    lease = acquire(session, live_agent_id=agent.id, holder=idem,
                    priority=WorkflowPriority.NORMAL_STRATEGY, now=now)

    def token() -> int:
        validate(session, lease, datetime.now(timezone.utc))
        return lease.fencing_token

    try:
        async with httpx.AsyncClient() as hc:
            dispatch = SignerDispatchClient(
                http_client=hc,
                binding=SignerAccountBinding(
                    agent_id=agent.id,
                    lighter_account_index=settings.mainnet_account_index,
                    api_key_index=settings.mainnet_api_key_index,
                    market_id=MARKET_ID, market_symbol=MARKET,
                ),
                fencing_token_provider=token,
                settings=settings,
            )
            result = await LiveSubmissionCoordinator(settings=settings).submit(
                session, req, market_meta=meta, dispatch_client=dispatch,
                lease=lease, now=now,
            )
        return str(result.order_state)
    finally:
        try:
            release(session, lease, datetime.now(timezone.utc))
            session.commit()
        except Exception:  # noqa: BLE001 - a lost lease must not mask the outcome
            pass


async def cycle() -> None:
    async with httpx.AsyncClient() as client:
        closes = await _closes(client, CFG.lookback_bars + 8)
        signed, entry_px = await _position(client)
        bid, ask = await _touch(client)

        if signed != 0:
            side = "buy" if signed > 0 else "sell"
            mark = bid if signed > 0 else ask
            # Bars held is derived from the venue, not remembered locally: a
            # restart must not reset the clock on an open position.
            held = CFG.hold_hours if entry_px == 0 else _bars_held(closes, entry_px)
            decision = evaluate_exit(side=side, entry_price=entry_px,
                                     current_price=mark, bars_held=held, config=CFG)
            _log(f"position {signed} @ {entry_px} | {decision.reason} | "
                 f"unrealised {decision.unrealised_bps:.1f}bps")
            if decision.should_exit:
                exit_side = "sell" if signed > 0 else "buy"
                limit = (bid * (Decimal(1) - CROSS_BPS / Decimal(10000))) if signed > 0 \
                    else (ask * (Decimal(1) + CROSS_BPS / Decimal(10000)))
                with Session(engine) as s:
                    state = await _submit(s, side=exit_side, qty=abs(signed),
                                          limit=limit.quantize(Decimal("0.01")),
                                          reduce_only=True, tag="exit")
                _log(f"EXIT submitted -> {state}")
            return

        # Always log the measured quantities, not just the verdict. "no signal"
        # alone is unfalsifiable: it looks identical whether the rule is working
        # and the market is quiet, or the rule is being fed the wrong bar. This
        # runner logged that bare verdict for hours straight through a 2-sigma
        # move, and the defect was invisible until the numbers behind it were
        # recomputed by hand. Printing move/sigma/threshold makes the next such
        # bug obvious in one cycle instead of one investigation.
        sigma = compute_sigma_bps(closes, CFG)
        move = (closes[-1] / closes[-2] - Decimal(1)) * 10000 if len(closes) > 1 else Decimal(0)
        detail = (
            f"bars {len(closes)} | last-bar {move:+.1f}bps | "
            f"sigma {sigma:.1f}bps | threshold +/-{sigma * CFG.sigma_mult:.1f}bps"
        )

        signal = evaluate_entry(closes, CFG)
        if signal is None:
            _log(f"flat | {detail} | no signal")
            return
        _log(f"flat | {detail} | THRESHOLD CROSSED")
        limit = (ask * (Decimal(1) + CROSS_BPS / Decimal(10000))) if signal.side == "buy" \
            else (bid * (Decimal(1) - CROSS_BPS / Decimal(10000)))
        limit = limit.quantize(Decimal("0.01"))
        qty = (Decimal("10.5") / limit).quantize(Decimal("0.0001"))
        if qty * limit < Decimal("10"):
            qty += Decimal("0.0001")
        _log(f"SIGNAL {signal.reason} | qty {qty} @ {limit}")
        with Session(engine) as s:
            state = await _submit(s, side=signal.side, qty=qty, limit=limit,
                                  reduce_only=False, tag="entry")
        _log(f"ENTRY submitted -> {state}")


def _bars_held(closes: list[Decimal], entry_px: Decimal) -> int:
    """Approximate holding time by finding the most recent bar near entry."""
    for i, c in enumerate(reversed(closes)):
        if abs(c - entry_px) / entry_px < Decimal("0.0015"):
            return i
    return CFG.hold_hours


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=900)
    args = ap.parse_args()
    while True:
        try:
            await cycle()
        except Exception as exc:  # noqa: BLE001 - never kill the loop
            _log(f"cycle failed ({type(exc).__name__}: {exc}); continuing")
        # Beat AFTER the cycle, including after a failed one: the loop is still
        # alive and will try again, which is exactly what the signal should
        # convey. A crash-loop stops beating and is reported as disconnected.
        _heartbeat()
        if args.once:
            return 0
        # Sleep in short slices so liveness is proven continuously rather than
        # once every evaluation interval, which is far longer than the monitor's
        # staleness thresholds.
        waited = 0
        while waited < args.interval:
            slice_s = min(HEARTBEAT_SECONDS, args.interval - waited)
            await asyncio.sleep(slice_s)
            waited += slice_s
            _heartbeat()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
