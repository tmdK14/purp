"""Make an existing agent visible on the public explore marketplace.

`/v1/explore/agents` INNER JOINs `vault_marketplace_metrics`, and
`refresh_marketplace_metrics` only writes a row for an agent that is
non-archived, has `published_at` set, has `visibility == 'public'`, and has a
linked vault. Agent 6 was created through the onboarding path, which leaves an
agent at `status='draft'` / `visibility='private'` with no vault at all, so it
could never appear no matter how often the refresh ran.

The normal way to get those rows is `create_agent_aggregate`, but that builds a
NEW agent; there is no path that retrofits a vault onto an agent that already
exists and is already trading. This script is that retrofit.

DEPOSITS STAY CLOSED. `deposits_open` is derived, not stored:

    deposits_enabled AND vault.status == 'active' AND vault.mode == 'restricted_live'

The vault is created with `deposits_enabled=False` (the model default) AND left
at `status='draft'`, so the derived flag is False twice over. Publishing here
makes the agent *visible*, never *investable* -- listing an agent whose track
record is still unreconciled must not be able to take someone's money.

Idempotent: safe to re-run. It never creates a second vault (there is a unique
index on `vaults.agent_id`) and never re-stamps an existing `published_at`.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone

# Make the app root (parent of scripts/) importable when run as a plain script
# -- mirrors seed_staging.py / onboarding_ctl.py.
try:
    _APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
except NameError:  # pragma: no cover - only when exec'd without __file__
    _APP_ROOT = os.getcwd()
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)

from sqlmodel import Session, select  # noqa: E402

from app.database import engine  # noqa: E402
from app.models import StrategyAgent  # noqa: E402
from app.v1.models import Vault, VaultRiskLimits  # noqa: E402


def _now() -> datetime:
    return datetime.now(timezone.utc)


def publish(session: Session, *, agent_id: int, markets: list[str], apply: bool) -> int:
    agent = session.get(StrategyAgent, agent_id)
    if agent is None:
        print(f"agent {agent_id} not found")
        return 1

    print(
        f"BEFORE  id={agent.id} name={agent.name!r} status={agent.status!r} "
        f"visibility={agent.visibility!r} published_at={agent.published_at} "
        f"vault_id={agent.vault_id}"
    )

    if agent.status == "archived":
        print("refusing: agent is archived and can never be listed")
        return 1

    vault = session.exec(select(Vault).where(Vault.agent_id == agent_id)).first()
    if vault is None:
        vault = Vault(
            agent_id=agent_id,
            name=f"{agent.name} Vault",
            base_asset="USDC",
            mode="restricted_live",
            # Deliberately NOT 'active': keeps the derived deposits_open False
            # even if deposits_enabled is ever flipped by mistake.
            status="draft",
        )
        session.add(vault)
        session.flush()
        print(f"  + created vault id={vault.id} status=draft deposits_enabled=False")
    else:
        print(f"  = vault already exists id={vault.id} status={vault.status!r}")

    if session.get(VaultRiskLimits, vault.id) is None:
        # allowed_markets is what the explore card renders as the agent's
        # markets; mirror the mandate the agent actually trades.
        session.add(VaultRiskLimits(vault_id=vault.id, allowed_markets=markets))
        print(f"  + created risk limits allowed_markets={markets}")

    agent.vault_id = vault.id
    agent.visibility = "public"
    if agent.published_at is None:
        agent.published_at = _now()
        print(f"  + published_at set to {agent.published_at.isoformat()}")
    session.add(agent)

    # Prove the invariant rather than trusting the defaults.
    deposits_open = bool(
        vault.deposits_enabled and vault.status == "active" and vault.mode == "restricted_live"
    )
    if deposits_open:
        print("refusing: this would open deposits; aborting without writing")
        session.rollback()
        return 1
    print(f"  deposits_open={deposits_open} (visible, not investable)")

    if not apply:
        session.rollback()
        print("DRY RUN -- nothing written. Re-run with --apply to commit.")
        return 0

    session.commit()
    session.refresh(agent)
    print(
        f"AFTER   id={agent.id} status={agent.status!r} visibility={agent.visibility!r} "
        f"published_at={agent.published_at} vault_id={agent.vault_id}"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-id", type=int, required=True)
    ap.add_argument(
        "--markets", default="ETH",
        help="comma-separated markets shown on the explore card (default: ETH)",
    )
    ap.add_argument("--apply", action="store_true", help="commit (default is a dry run)")
    args = ap.parse_args()
    markets = [m.strip() for m in args.markets.split(",") if m.strip()]
    with Session(engine) as session:
        return publish(session, agent_id=args.agent_id, markets=markets, apply=args.apply)


if __name__ == "__main__":
    sys.exit(main())
