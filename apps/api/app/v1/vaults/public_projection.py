"""The public vault projection, shared by every public/investor-facing route.

``public_vault_out`` used to live only in ``investor_routes.py`` (behind
authenticated portfolio reads). Task A4 (the public, unauthenticated agent
detail endpoint) needs the identical projection, so it moved here as the one
place both ``investor_routes.py`` and ``public_routes.py`` import from --
never copied, so the two surfaces cannot silently drift apart on what counts
as "public-safe" vault data.

Deliberately carries no investor account data, no owner wallet, no
API-key/idempotency internals: only what a logged-out visitor is meant to
see.
"""
from __future__ import annotations

from datetime import datetime, timezone

from ..models import Vault
from ..money import qs
from ..schemas import PublicVaultOut


def public_vault_out(vault: Vault) -> PublicVaultOut:
    created = vault.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    age = max(0, int((datetime.now(timezone.utc) - created).total_seconds()))
    return PublicVaultOut(
        id=vault.id,
        name=vault.name,
        mode=vault.mode,
        status=vault.status,
        share_price=qs(vault.share_price),
        net_asset_value=qs(vault.net_asset_value),
        capacity=qs(vault.capacity),
        minimum_deposit=qs(vault.minimum_deposit),
        maximum_deposit_per_user=qs(vault.maximum_deposit_per_user),
        performance_fee_bps=vault.performance_fee_bps,
        protocol_fee_share_bps=vault.protocol_fee_share_bps,
        deposits_enabled=vault.deposits_enabled,
        withdrawals_enabled=vault.withdrawals_enabled,
        vault_age_seconds=age,
        created_at=vault.created_at,
    )
