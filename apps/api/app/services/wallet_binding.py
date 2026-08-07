"""User↔wallet binding identity model (Plan 5 multi-wallet).

One user may hold multiple ACTIVE wallet bindings. A wallet is ACTIVE for at most
one user (DB partial-unique index), so a wallet can never be silently reassigned.
Authenticating with any verified wallet resolves the SAME user, preserving agent
ownership. Adding a wallet is an explicit, session-authenticated flow requiring a
fresh signature from the wallet being added. The primary wallet never changes
automatically and the last ACTIVE wallet cannot be removed.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import HTTPException
from sqlmodel import Session, select

from ..v1.models import User, UserWalletBinding


class WalletBindingError(HTTPException):
    def __init__(self, code: str, detail: str, status_code: int = 409) -> None:
        self.code = code
        super().__init__(status_code=status_code, detail={"code": code, "message": detail})


def resolve_user_id_for_wallet(session: Session, address: str) -> int | None:
    """Resolve the authoritative user for a wallet via its ACTIVE binding."""
    binding = session.exec(
        select(UserWalletBinding).where(
            UserWalletBinding.wallet_address == address.lower(),
            UserWalletBinding.status == "ACTIVE",
        )
    ).first()
    return binding.user_id if binding is not None else None


def ensure_primary_identity(session: Session, address: str, now: datetime) -> int:
    """Resolve the user for ``address``; first sign-in creates the User + its
    ACTIVE primary binding. Never rebinds a wallet already bound to another user."""
    address = address.lower()
    existing = resolve_user_id_for_wallet(session, address)
    if existing is not None:
        return existing
    # Reuse a legacy User row for this wallet if present (backfill safety), else
    # create the identity.
    user = session.exec(select(User).where(User.wallet_address == address)).first()
    if user is None:
        user = User(wallet_address=address, display_name="")
        session.add(user)
        session.flush()
    session.add(
        UserWalletBinding(
            user_id=user.id, wallet_address=address, is_primary=True,
            status="ACTIVE", binding_version=1, verified_at=now, created_at=now, updated_at=now,
        )
    )
    session.flush()
    return user.id


def add_wallet(session: Session, *, user_id: int, new_address: str, now: datetime) -> UserWalletBinding:
    """Attach a verified wallet to ``user_id`` (explicit add-wallet flow).

    Rejects a wallet that is ACTIVE-bound to a DIFFERENT user (no silent
    reassignment). Idempotent if already bound to this user.
    """
    new_address = new_address.lower()
    owner = resolve_user_id_for_wallet(session, new_address)
    if owner is not None and owner != user_id:
        raise WalletBindingError("WALLET_MISMATCH", "wallet is already bound to another user")
    if owner == user_id:
        return session.exec(
            select(UserWalletBinding).where(
                UserWalletBinding.wallet_address == new_address,
                UserWalletBinding.status == "ACTIVE",
            )
        ).first()
    binding = UserWalletBinding(
        user_id=user_id, wallet_address=new_address, is_primary=False,
        status="ACTIVE", binding_version=1, verified_at=now, created_at=now, updated_at=now,
    )
    session.add(binding)
    session.commit()
    session.refresh(binding)
    return binding


def list_wallets(session: Session, user_id: int) -> list[UserWalletBinding]:
    return session.exec(
        select(UserWalletBinding).where(
            UserWalletBinding.user_id == user_id,
            UserWalletBinding.status == "ACTIVE",
        )
    ).all()


def remove_wallet(session: Session, *, user_id: int, address: str, now: datetime) -> None:
    """Explicitly remove a wallet binding. The last ACTIVE wallet cannot be
    removed (recovery lock-out), and the primary is not removed automatically."""
    address = address.lower()
    active = list_wallets(session, user_id)
    target = next((b for b in active if b.wallet_address == address), None)
    if target is None:
        raise WalletBindingError("AGENT_NOT_FOUND", "wallet binding not found", status_code=404)
    if len(active) <= 1:
        raise WalletBindingError(
            "LAST_WALLET", "cannot remove the last authentication wallet without a "
            "separately approved recovery mechanism"
        )
    if target.is_primary:
        raise WalletBindingError(
            "PRIMARY_WALLET", "the primary wallet cannot be removed; set a new primary first"
        )
    target.status = "REMOVED"
    target.updated_at = now
    session.add(target)
    session.commit()
