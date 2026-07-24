"""Investor portfolio and public vault reads.

Privacy is structural: the public card's response model has no account
fields, and portfolio endpoints only ever read the caller's rows.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlmodel import Session, select

from app.tests.test_phase4_deposits import auth, deposit, grant, world  # noqa: F401
from app.tests.test_phase4_nav import install_market, market_row
from app.v1.models import NavSnapshot, Vault
from app.v1.money import q


def test_portfolio_shows_balance_and_positions(world):
    grant(world)
    deposit(world, amount="1000", key="p1")
    response = world.get("/v1/portfolio", headers=auth())
    assert response.status_code == 200
    body = response.json()
    assert body["paper_balance"] == "9000.000000000000000000"
    assert body["currency"] == "PAPER_USDC"
    assert len(body["vaults"]) == 1
    row = body["vaults"][0]
    assert row["shares"] == "1000.000000000000000000"
    assert row["value"] == "1000.000000000000000000"
    assert row["nav_status"] == "complete"
    assert response.headers["cache-control"] == "private, no-store"


def test_portfolio_requires_auth(world):
    assert world.get("/v1/portfolio").status_code == 401


def test_activity_pages_with_a_stable_cursor(world):
    grant(world)
    for index in range(6):
        deposit(world, amount="20", key=f"act-{index}")

    first = world.get("/v1/portfolio/activity?limit=4", headers=auth())
    assert first.status_code == 200
    page_one = first.json()
    assert len(page_one["items"]) == 4
    assert page_one["next_cursor"] is not None

    second = world.get(
        f"/v1/portfolio/activity?limit=4&cursor={page_one['next_cursor']}",
        headers=auth(),
    )
    page_two = second.json()
    ids_one = {item["id"] for item in page_one["items"]}
    ids_two = {item["id"] for item in page_two["items"]}
    assert ids_one.isdisjoint(ids_two)
    # 6 deposits + 1 grant = 7 entries total across both pages.
    assert len(ids_one | ids_two) == 7
    assert page_two["next_cursor"] is None

    kinds = {item["kind"] for item in page_one["items"] + page_two["items"]}
    assert kinds == {"deposit", "grant"}


def test_portfolio_vault_detail_and_404_without_position(world):
    grant(world)
    missing = world.get(
        f"/v1/portfolio/vaults/{world.ids['vault_id']}", headers=auth()
    )
    assert missing.status_code == 404

    deposit(world, amount="1000", key="pv1")
    detail = world.get(
        f"/v1/portfolio/vaults/{world.ids['vault_id']}", headers=auth()
    )
    assert detail.status_code == 200
    assert detail.json()["account"]["shares"] == "1000.000000000000000000"
    assert detail.json()["vault"]["mode"] == "paper"


def test_public_vault_card_has_no_account_fields(world):
    from app.v1.schemas import PublicVaultOut

    response = world.get(f"/v1/vaults/{world.ids['vault_id']}")
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "paper"
    forbidden = {
        "share_balance", "total_deposited", "total_withdrawn", "user_id",
        "accounts", "investors", "paper_balance",
    }
    assert forbidden.isdisjoint(body.keys())
    assert forbidden.isdisjoint(PublicVaultOut.model_fields.keys())
    assert response.headers["cache-control"] == "public, max-age=30"


def test_performance_endpoint_serializes_nulls(world):
    response = world.get(f"/v1/vaults/{world.ids['vault_id']}/performance")
    assert response.status_code == 200
    body = response.json()
    assert body["return_24h"] is None
    assert body["trade_count"] == 0
    assert body["calculation_version"] == 1
    assert response.headers["cache-control"] == "public, max-age=30"


def test_nav_series_caps_and_downsamples(world):
    base = datetime(2026, 7, 1, tzinfo=timezone.utc)
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        for index in range(600):
            session.add(
                NavSnapshot(
                    vault_id=vault.id,
                    timestamp=base + timedelta(minutes=10 * index),
                    trigger="fill",
                    share_price=q(Decimal("1")),
                    net_assets=q(Decimal("1000")),
                    total_shares=q(Decimal("1000")),
                )
            )
        session.commit()

    raw = world.get(f"/v1/vaults/{world.ids['vault_id']}/nav?interval=raw")
    assert raw.status_code == 200
    assert len(raw.json()["points"]) == 500  # hard cap

    daily = world.get(f"/v1/vaults/{world.ids['vault_id']}/nav?interval=day")
    points = daily.json()["points"]
    # 600 ten-minute snapshots span ~5 days: one point per UTC day.
    assert 1 <= len(points) <= 6

    hourly = world.get(f"/v1/vaults/{world.ids['vault_id']}/nav?interval=hour")
    assert 90 <= len(hourly.json()["points"]) <= 101


def test_nav_series_unknown_interval_is_422(world):
    assert (
        world.get(f"/v1/vaults/{world.ids['vault_id']}/nav?interval=week").status_code
        == 422
    )


# --- repair group 4: owner/public response isolation ------------------------


OWNER_ADDRESS = "0x" + "c3" * 20
OWNER_TOKEN = "phase4-isolation-owner"


def test_owner_gets_the_full_record_and_non_owners_get_the_card(world):
    """Must fail if the ownership guard on GET /v1/vaults/{id} is removed."""
    from datetime import datetime, timedelta, timezone

    from app.models import UserSession
    from app.services.auth import _hash
    from app.v1.schemas import PublicVaultOut

    with Session(world.engine) as session:
        session.add(
            UserSession(
                address=OWNER_ADDRESS,
                token_hash=_hash(OWNER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            )
        )
        session.commit()

    url = f"/v1/vaults/{world.ids['vault_id']}"
    public_fields = set(PublicVaultOut.model_fields)
    account_fields = {
        "share_balance", "total_deposited", "total_withdrawn", "user_id",
        "accounts", "investors", "paper_balance",
    }

    owner = world.get(url, headers={"Authorization": f"Bearer {OWNER_TOKEN}"})
    assert owner.status_code == 200
    assert "agent_id" in owner.json()          # the full owner record
    assert "total_shares" in owner.json()

    # An AUTHENTICATED NON-OWNER receives only the public card.
    stranger = world.get(url, headers=auth())  # the investor is not the owner
    assert stranger.status_code == 200
    body = stranger.json()
    assert set(body) <= public_fields, set(body) - public_fields
    assert "agent_id" not in body
    assert account_fields.isdisjoint(body.keys())

    # Anonymous receives the same public card.
    anonymous = world.get(url)
    assert anonymous.status_code == 200
    assert set(anonymous.json()) <= public_fields
