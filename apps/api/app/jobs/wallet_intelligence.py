"""Scheduled wallet observations, cohort maintenance, and paper-vault marking."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
from sqlmodel import Session, select

from ..collectors.hyperliquid import HyperliquidAdapter
from ..config import settings
from ..database import engine
from ..models import (
    PaperVault, StrategyListing, TrackedWallet, WalletCohort, WalletCohortMember,
    WalletSnapshot,
)
from ..services.queries import get_rows
from ..services.wallet_store import (
    latest_scores, record_cashflows, record_observation, refresh_wallet_score,
    tick_paper_vault,
)

DEFAULT_VAULT_COINS = ("BTC", "ETH", "SOL")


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
        )
        session.add(cohort)
        session.commit()
        session.refresh(cohort)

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


def ensure_default_vaults(session: Session, cohort: WalletCohort) -> list[PaperVault]:
    existing = {vault.coin: vault for vault in session.exec(select(PaperVault)).all()}
    for coin in DEFAULT_VAULT_COINS:
        if coin in existing:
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
        existing[coin] = vault
    return [existing[coin] for coin in DEFAULT_VAULT_COINS]


def ensure_default_listings(session: Session, vaults: list[PaperVault]) -> None:
    listed = {listing.paper_vault_id for listing in session.exec(select(StrategyListing)).all()}
    for vault in vaults:
        if vault.id in listed:
            continue
        session.add(StrategyListing(
            slug=vault.slug,
            name=vault.name,
            description=f"Skill-weighted {vault.coin} positioning from forward-observed Hyperliquid wallets.",
            paper_vault_id=vault.id,
            status="paper",
            risk_tier="balanced",
            performance_fee_bps=1000,
            execution_fee_bps=2,
            featured=True,
        ))
    session.commit()


async def collect_wallet_intelligence_once() -> dict:
    started = datetime.now(timezone.utc)
    with Session(engine) as session:
        seeded = _seed_wallets(session)
        wallets = session.exec(select(TrackedWallet).where(
            TrackedWallet.venue_slug == "hyperliquid", TrackedWallet.is_active == True,  # noqa: E712
        )).all()

    observed = 0
    errors = []
    cashflows = 0
    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
        adapter = HyperliquidAdapter(client)
        for wallet in wallets:
            try:
                with Session(engine) as session:
                    latest = session.exec(select(WalletSnapshot).where(
                        WalletSnapshot.wallet_id == wallet.id
                    ).order_by(WalletSnapshot.timestamp.desc())).first()
                # Begin cash-flow accounting at first observation; earlier deposits
                # are part of the forward starting equity, not trading return.
                start_ms = int((latest.timestamp if latest else started).timestamp() * 1000) + 1
                flows = await adapter.fetch_wallet_cashflows(wallet.address, start_ms)
                state = await adapter.fetch_wallet_state(wallet.address)
                if state["account_value_usd"] <= 0:
                    continue
                with Session(engine) as session:
                    current = session.get(TrackedWallet, wallet.id)
                    cashflows += record_cashflows(session, current, flows)
                    state.update(venue_slug="hyperliquid", observed_at=datetime.now(timezone.utc))
                    current = record_observation(session, state)
                    refresh_wallet_score(session, current, settings.wallet_min_observations)
                observed += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{wallet.address}: {type(exc).__name__}: {exc}")

    with Session(engine) as session:
        cohort = maintain_default_cohort(session)
        vaults = ensure_default_vaults(session, cohort)
        ensure_default_listings(session, vaults)
        rows = get_rows(session)
        ticks = 0
        for vault in vaults:
            candidates = [row for row in rows if row.get("base_asset") == vault.coin and row.get("price")]
            candidates.sort(key=lambda row: (row.get("venue_slug") != "hyperliquid", row.get("stale", False)))
            if candidates:
                row = candidates[0]
                # Half-spread crosses the touch; two extra bps model modest impact.
                execution_cost_bps = max(0.0, float(row.get("spread_bps") or 0) / 2 + 2.0)
                tick_paper_vault(
                    session, vault, float(row["price"]),
                    annualized_funding=row.get("annualized_funding"),
                    execution_cost_bps=execution_cost_bps,
                )
                ticks += 1

    return {
        "ok": not errors,
        "seeded": seeded,
        "wallets_observed": observed,
        "cashflows_recorded": cashflows,
        "vaults_ticked": ticks,
        "errors": errors,
        "duration_seconds": round((datetime.now(timezone.utc) - started).total_seconds(), 3),
    }
