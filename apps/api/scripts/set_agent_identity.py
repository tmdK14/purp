"""Give a marketplace-listed agent a real public identity.

Agents created through the onboarding path carry placeholder identity: a
generated name, an empty ticker, a NULL slug, and an `owner_address` of the form
``onboarding:<id>`` rather than a wallet. None of that matters while an agent is
private, but all of it is rendered once the agent is listed publicly -- the
explore card falls back to ``_truncate_address(owner_address)`` for the
developer name, which turns ``onboarding:1`` into ``onboar…ng:1``.

(That ellipsis is a correctly-encoded U+2026 from `_truncate_address`; it only
looks like mojibake in a terminal that decodes UTF-8 as cp1252. The bug is the
placeholder address, not the encoding.)

Identity is display-only. This script never touches ownership, custody,
`owner_wallet_address`, `owner_user_id`, or anything the venue or the risk
system reads -- changing the rendered developer name must not be able to change
who controls an agent.

Dry run by default; --apply commits.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

try:
    _APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
except NameError:  # pragma: no cover
    _APP_ROOT = os.getcwd()
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)

from sqlmodel import Session, select  # noqa: E402

from app.database import engine  # noqa: E402
from app.models import StrategyAgent  # noqa: E402
from app.v1.models import User  # noqa: E402

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def set_identity(
    session: Session,
    *,
    agent_id: int,
    name: str | None,
    ticker: str | None,
    slug: str | None,
    developer_name: str | None,
    apply: bool,
) -> int:
    agent = session.get(StrategyAgent, agent_id)
    if agent is None:
        print(f"agent {agent_id} not found")
        return 1
    print(
        f"BEFORE  name={agent.name!r} ticker={agent.ticker!r} slug={agent.slug!r} "
        f"owner_address={agent.owner_address!r}"
    )

    if slug is not None:
        if not _SLUG_RE.match(slug):
            print(f"refusing: slug {slug!r} must be lowercase alphanumeric with hyphens")
            return 1
        clash = session.exec(
            select(StrategyAgent).where(
                StrategyAgent.slug == slug, StrategyAgent.id != agent_id
            )
        ).first()
        if clash is not None:
            print(f"refusing: slug {slug!r} already used by agent {clash.id}")
            return 1
        agent.slug = slug
    if name is not None:
        agent.name = name
    if ticker is not None:
        agent.ticker = ticker.upper()
    session.add(agent)

    if developer_name is not None:
        user = session.get(User, agent.owner_user_id)
        if user is None:
            print(f"refusing: owner user {agent.owner_user_id} not found")
            return 1
        # Set the display name rather than rewriting owner_address: the address
        # is an identity/ownership key, and the public surface prefers
        # display_name whenever it is non-empty.
        print(f"  developer display_name {user.display_name!r} -> {developer_name!r}")
        user.display_name = developer_name
        session.add(user)

    print(
        f"AFTER   name={agent.name!r} ticker={agent.ticker!r} slug={agent.slug!r} "
        f"owner_address={agent.owner_address!r} (unchanged)"
    )
    if not apply:
        session.rollback()
        print("DRY RUN -- nothing written. Re-run with --apply to commit.")
        return 0
    session.commit()
    print("committed")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-id", type=int, required=True)
    ap.add_argument("--name")
    ap.add_argument("--ticker")
    ap.add_argument("--slug")
    ap.add_argument("--developer-name")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    with Session(engine) as session:
        return set_identity(
            session,
            agent_id=args.agent_id,
            name=args.name,
            ticker=args.ticker,
            slug=args.slug,
            developer_name=args.developer_name,
            apply=args.apply,
        )


if __name__ == "__main__":
    sys.exit(main())
