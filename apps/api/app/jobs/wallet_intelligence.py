"""Scheduled wallet observations, cohort maintenance, and paper-vault marking."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
from sqlalchemy import func
from sqlmodel import Session, select

from ..collectors.hyperliquid import HyperliquidAdapter
from ..config import settings
from ..database import engine
from ..models import (
    PaperVault, StrategyListing, TrackedWallet, WalletCohort, WalletCohortMember,
    WalletFillEvent, WalletSnapshot,
)
from ..services.queries import get_rows
from ..services.vault_selection import (
    execution_cost_bps, rank_candidate_coins, route_venue,
)
from ..services.wallet_store import (
    eligible_cohort_positions, latest_scores, record_cashflows, record_observation,
    refresh_wallet_score, tick_paper_vault,
)
from ..services.wallet_episodes import record_wallet_fills


def _seed_wallets(session: Session) -> int:
    existing = {
        wallet.address for wallet in session.exec(select(TrackedWallet).where(
            TrackedWallet.venue_slug == "hyperliquid"
        )).all()
    }
    added = 0
    for address in settings.wallet_seed_list:
        if not address.startswith("0x") or len(address) != 42 or address in existing:
            continue
        session.add(TrackedWallet(venue_slug="hyperliquid", address=address))
        existing.add(address)
        added += 1
    if added:
        session.commit()
    return added


def maintain_default_cohort(session: Session) -> WalletCohort:
    cohort = session.exec(select(WalletCohort).where(
        WalletCohort.slug == settings.wallet_default_cohort_slug
    )).first()
    if cohort is None:
        cohort = WalletCohort(
            slug=settings.wallet_default_cohort_slug,
            name="Hyperliquid Top Balanced",
            description="Forward-observed wallets meeting Purp skill and history thresholds.",
            min_skill_score=50.0,
            min_observations=settings.wallet_min_observations,
            min_trade_episodes=settings.wallet_min_trade_episodes,
            min_active_days=settings.wallet_min_active_days,
        )
        session.add(cohort)
        session.commit()
        session.refresh(cohort)
    else:
        # Configuration changes are model-version changes, not reasons to leave
        # a persistent cohort on stale qualification gates.
        cohort.min_trade_episodes = settings.wallet_min_trade_episodes
        cohort.min_active_days = settings.wallet_min_active_days
        session.add(cohort)
        session.commit()

    scores = latest_scores(session)
    members = {
        member.wallet_id: member for member in session.exec(select(WalletCohortMember).where(
            WalletCohortMember.cohort_id == cohort.id
        )).all()
    }
    wallets = session.exec(select(TrackedWallet).where(
        TrackedWallet.venue_slug == "hyperliquid", TrackedWallet.is_active == True,  # noqa: E712
    )).all()
    changed = False
    active_ids = {wallet.id for wallet in wallets}
    # Discovery deactivates wallets that leave the live roster but preserves their
    # observations. Remove those wallets' votes immediately instead of waiting for
    # a score change that will never arrive while collection is paused for them.
    for wallet_id, member in members.items():
        if wallet_id not in active_ids and member.enabled:
            member.enabled = False
            session.add(member)
            changed = True
    for wallet in wallets:
        score = scores.get(wallet.id)
        qualified = bool(
            score and score.eligible and score.observations >= cohort.min_observations
            and score.skill_score >= cohort.min_skill_score
        )
        member = members.get(wallet.id)
        if member is None and qualified:
            session.add(WalletCohortMember(cohort_id=cohort.id, wallet_id=wallet.id))
            changed = True
        elif member is not None and member.enabled != qualified:
            member.enabled = qualified
            session.add(member)
            changed = True
    if changed:
        session.commit()
    return cohort


def sync_vault_universe(
    session: Session, cohort: WalletCohort, rows: list[dict],
) -> tuple[list[PaperVault], list[dict]]:
    """Fill empty vault slots with the best-covered coins, up to the cap.

    Vaults are only ever added. A vault's NAV is forward-recorded from the day it
    was listed, so retiring one whose coverage dipped would destroy a real track
    record and let the surviving set flatter itself by survivorship. A vault that
    loses its cohort simply marks flat until the wallets come back.
    """
    existing = list(session.exec(select(PaperVault)).all())
    held = {vault.coin for vault in existing}
    open_slots = settings.vault_max_count - len(existing)
    ranked = rank_candidate_coins(session, cohort, rows)
    listed = {listing.paper_vault_id for listing in session.exec(select(StrategyListing)).all()}

    created = []
    for candidate in ranked:
        if open_slots <= 0:
            break
        coin = candidate["coin"]
        if coin in held:
            continue
        vault = PaperVault(
            slug=f"{coin.lower()}-smart-money",
            name=f"{coin} Smart Money",
            coin=coin,
            cohort_id=cohort.id,
        )
        session.add(vault)
        session.commit()
        session.refresh(vault)
        created.append(vault)
        held.add(coin)
        open_slots -= 1

    for vault in existing + created:
        if vault.id in listed:
            continue
        session.add(StrategyListing(
            slug=vault.slug,
            name=vault.name,
            description=(
                f"Skill-weighted {vault.coin} positioning from forward-observed "
                "Hyperliquid wallets, routed to the venue with the best modeled execution."
            ),
            paper_vault_id=vault.id,
            status="paper",
            risk_tier="balanced",
            performance_fee_bps=1000,
            execution_fee_bps=2,
            featured=True,
        ))
    session.commit()
    return existing + created, ranked


async def collect_wallet_intelligence_once() -> dict:
    started = datetime.now(timezone.utc)
    with Session(engine) as session:
        # Dynamic discovery owns the active roster. Static seeds are retained only
        # as an explicit fallback for offline/self-hosted deployments.
        seeded = 0 if settings.wallet_discovery_enabled else _seed_wallets(session)
        wallets = session.exec(select(TrackedWallet).where(
            TrackedWallet.venue_slug == "hyperliquid", TrackedWallet.is_active == True,  # noqa: E712
        )).all()

    observed = 0
    errors = []
    cashflows = 0
    fills_recorded = 0
    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
        adapter = HyperliquidAdapter(client)
        observed_prices = await adapter.fetch_all_mids()
        for wallet_index, wallet in enumerate(wallets):
            try:
                with Session(engine) as session:
                    latest = session.exec(select(WalletSnapshot).where(
                        WalletSnapshot.wallet_id == wallet.id
                    ).order_by(WalletSnapshot.timestamp.desc())).first()
                    latest_fill = session.exec(select(WalletFillEvent).where(
                        WalletFillEvent.wallet_id == wallet.id
                    ).order_by(WalletFillEvent.source_event_at.desc())).first()
                    latest_source_by_coin = {
                        coin: ts for coin, ts in session.exec(
                            select(WalletFillEvent.coin, func.max(WalletFillEvent.source_event_at))
                            .where(WalletFillEvent.wallet_id == wallet.id)
                            .group_by(WalletFillEvent.coin)
                        ).all()
                    }
                # Begin cash-flow accounting at first observation; earlier deposits
                # are part of the forward starting equity, not trading return.
                start_ms = int((latest.timestamp if latest else started).timestamp() * 1000) + 1
                fill_start_ms = int(
                    (latest_fill.source_event_at if latest_fill else (latest.timestamp if latest else started)).timestamp()
                    * 1000
                ) + 1
                flows = await adapter.fetch_wallet_cashflows(wallet.address, start_ms)
                fills = await adapter.fetch_wallet_fills(wallet.address, fill_start_ms)
                state = await adapter.fetch_wallet_state(wallet.address)
                if state["account_value_usd"] <= 0:
                    continue
                for fill in fills:
                    latest_source_by_coin[fill["coin"]] = max(
                        latest_source_by_coin.get(fill["coin"], fill["source_event_at"]),
                        fill["source_event_at"],
                    )
                for position in state["positions"]:
                    if position["coin"] in latest_source_by_coin:
                        position["source_event_at"] = latest_source_by_coin[position["coin"]]
                with Session(engine) as session:
                    current = session.get(TrackedWallet, wallet.id)
                    cashflows += record_cashflows(session, current, flows)
                    ingested_at = datetime.now(timezone.utc)
                    state.update(venue_slug="hyperliquid", observed_at=ingested_at)
                    current = record_observation(session, state)
                    fills_recorded += record_wallet_fills(
                        session, current, fills, observed_prices=observed_prices,
                        ingested_at=ingested_at,
                        execution_cost_bps=settings.wallet_copy_execution_cost_bps,
                    )
                    refresh_wallet_score(session, current, settings.wallet_min_observations)
                observed += 1
                # Keep delayed-copy prices close to each wallet's actual ingestion
                # time without adding a market-data request for every address.
                if wallet_index and wallet_index % 10 == 0:
                    observed_prices = await adapter.fetch_all_mids()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{wallet.address}: {type(exc).__name__}: {exc}")

    with Session(engine) as session:
        cohort = maintain_default_cohort(session)
        rows = get_rows(session)
        vaults, ranked = sync_vault_universe(session, cohort, rows)
        # Resolved once for the whole pass; every vault reads the same cohort state.
        coverage = eligible_cohort_positions(session, cohort)
        ticks = 0
        skipped = []
        for vault in vaults:
            row = route_venue(rows, vault.coin)
            if row is None:
                # No venue we can price and trust: skip rather than mark the vault
                # against a stale price, which would fabricate a return.
                skipped.append(vault.coin)
                continue
            tick_paper_vault(
                session, vault, float(row["price"]),
                annualized_funding=row.get("annualized_funding"),
                execution_cost_bps=execution_cost_bps(row) or 0.0,
                positions=coverage.get(vault.coin, []),
            )
            ticks += 1

    return {
        "ok": not errors,
        "seeded": seeded,
        "wallets_observed": observed,
        "cashflows_recorded": cashflows,
        "fills_recorded": fills_recorded,
        "vaults_live": len(vaults),
        "vaults_ticked": ticks,
        "vaults_unpriced": skipped,
        "covered_coins": len(ranked),
        "errors": errors,
        "duration_seconds": round((datetime.now(timezone.utc) - started).total_seconds(), 3),
    }
