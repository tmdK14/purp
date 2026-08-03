"""Staging-only idempotent demo seed for the Plan 6A stack.

Creates a small amount of NON-SENSITIVE demo data (published public *paper* agents
with paper vaults) via the application service layer so the staging UI renders
useful content (marketplace/explore listing + detail). Idempotent (safe to rerun,
no duplicates), deterministic, refuses to run outside staging.

Creates NO real wallet, NO Privy wallet, NO Lighter API key, NO funding/deposit/
withdrawal, NO live order, NO production user/credential. All agents are paper-mode.
Paper-performance data is generated over time by the paper worker (not seeded).

Run inside Railway against Postgres16-plan6a:
    python scripts/seed_staging.py
"""
from __future__ import annotations

import os
import sys

_ENV = os.environ.get("PURP_ENVIRONMENT", "").strip().lower()
if _ENV != "staging":
    print(f"REFUSED: PURP_ENVIRONMENT={_ENV!r} is not 'staging'; seed aborts.", file=sys.stderr)
    sys.exit(3)

# Ensure the app root (parent of scripts/) is importable when run as a plain
# script, as a module, or via inline exec (no __file__).
try:
    _APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
except NameError:
    _APP_ROOT = os.getcwd()
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)

from datetime import datetime, timezone  # noqa: E402

from sqlmodel import Session, select  # noqa: E402

from app.database import engine  # noqa: E402
from app.jobs.vault_accounting import marketplace_metrics_refresh  # noqa: E402
from app.models import StrategyAgent  # noqa: E402
from app.services.auth import Principal  # noqa: E402
from app.v1.models import Vault  # noqa: E402
from app.v1.lifecycle import create_agent_aggregate  # noqa: E402
from app.v1.schemas import AgentAggregateCreateRequest  # noqa: E402
from app.v1.vaults.nav import record_snapshot  # noqa: E402

# Deterministic, obviously-fake demo owner (NOT a real wallet; no key exists).
DEMO_OWNER = "0x00000000000000000000000000000000dEmoSeed"

_RISK = {
    "max_leverage": "2.5", "max_position_notional": "1000", "max_position_pct_nav": "0.25",
    "max_total_exposure_pct_nav": "2.5", "max_market_exposure_pct_nav": "0.5",
    "max_daily_loss_pct": "0.05", "max_drawdown_pct": "0.20", "max_order_notional": "250",
    "max_orders_per_minute": 10, "max_slippage_bps": 25, "minimum_liquidity": "100000",
    "allowed_markets": ["BTC-PERP"], "allowed_order_types": ["market", "limit"],
    "cooldown_seconds": 5, "close_only": False,
}

_AGENTS = [
    ("demo-alpha", "Demo Alpha", "DALP", "Staging demo paper agent (momentum)."),
    ("demo-beta", "Demo Beta", "DBET", "Staging demo paper agent (mean reversion)."),
    ("demo-gamma", "Demo Gamma", "DGAM", "Staging demo paper agent (carry)."),
]


def _payload(slug: str, name: str, ticker: str, desc: str) -> dict:
    return {
        "identity": {"name": name, "slug": slug, "ticker": ticker, "description": desc,
                     "visibility": "public", "agent_type": "custom"},
        "version": {"version_number": 1, "version_label": "initial", "strategy_type": "custom",
                    "strategy_config": {"market": "BTC-PERP"}, "runtime_protocol_version": "3.0"},
        "vault": {"name": f"{name} Vault", "capacity": "10000", "base_asset": "USDC"},
        "risk_limits": dict(_RISK),
        "deployment": {"environment": "paper", "mode": "paper", "spec_hash": "spec-v1"},
    }


def main() -> int:
    principal = Principal(address=DEMO_OWNER, scopes=frozenset({"account:trade", "account:read"}))
    created = updated = unchanged = 0
    with Session(engine) as session:
        for slug, name, ticker, desc in _AGENTS:
            if session.exec(select(StrategyAgent).where(StrategyAgent.slug == slug)).first() is not None:
                unchanged += 1
                print(f"UNCHANGED agent slug={slug}")
                continue
            req = AgentAggregateCreateRequest.model_validate(_payload(slug, name, ticker, desc))
            out = create_agent_aggregate(session, principal, req, idempotency_key=f"seed-agg-{slug}")
            created += 1
            print(f"CREATED agent slug={slug} id={getattr(out, 'id', '?')}")
        # Populate marketplace metrics via the SAME supported job the worker uses
        # (eligibility = published + public + has-vault; paper-only). Idempotent:
        # it upserts one row per eligible vault each run.
        now = datetime.now(timezone.utc)
        # Baseline paper NAV snapshot per demo vault via the supported service
        # function (idempotent by period_key; paper-only; no fabricated profit —
        # a fresh vault's baseline share price is 1.0 with zero paper capital).
        demo_slugs = {s for s, *_ in _AGENTS}
        nav_written = 0
        for agent in session.exec(select(StrategyAgent).where(StrategyAgent.slug.in_(demo_slugs))).all():
            if agent.vault_id is None:
                continue
            vault = session.get(Vault, agent.vault_id)
            if vault is not None:
                record_snapshot(session, vault, now=now, trigger="manual", period_key="seed-baseline")
                nav_written += 1
        # Metrics AFTER snapshots so they reflect this cycle's NAV observation.
        metrics = marketplace_metrics_refresh(session, now=now)
        session.commit()
    print(
        f"SEED_RESULT created={created} updated={updated} unchanged={unchanged} "
        f"marketplace_metrics_rows={metrics} nav_snapshots={nav_written}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
