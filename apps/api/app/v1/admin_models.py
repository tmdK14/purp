"""Phase 6 WS2: admin session and login-request tables.

Two tables back the admin authentication flow:

- ``AdminLoginRequest`` records one PKCE-style wallet-signature login attempt
  from creation through approval and exchange. ``exchange_code_hash`` is
  UNIQUE so the code-for-session exchange is single-use *at the database
  level*, not merely by application convention -- a second exchange attempt
  with the same code hash hits an IntegrityError, not a race.
- ``AdminSession`` is the resulting bearer session. Only ``token_hash`` (and
  ``token_prefix``, for fast lookup/display) are stored -- never the raw
  token -- and ``pepper_version`` lets the hashing secret rotate without
  invalidating every session at once.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Index
from sqlmodel import Field, SQLModel

from .models import utcnow


class AdminSession(SQLModel, table=True):
    """A bearer session issued to a wallet after a completed admin login."""

    __tablename__ = "admin_sessions"
    __table_args__ = (
        Index("ix_admin_sessions_token_prefix", "token_prefix", unique=True),
        Index("ix_admin_sessions_expires_at", "expires_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    token_prefix: str
    token_hash: str
    pepper_version: int = 1
    wallet_address: str = Field(index=True)
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
    revoked_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    purpose: str = ""
    exchange_request_id: Optional[str] = None
    client_label: str = ""


class AdminLoginRequest(SQLModel, table=True):
    """One wallet-signature login attempt, from creation through exchange."""

    __tablename__ = "admin_login_requests"
    __table_args__ = (
        Index("ix_admin_login_requests_exchange_code_hash", "exchange_code_hash", unique=True),
        Index("ix_admin_login_requests_expires_at", "expires_at"),
        Index("ix_admin_login_requests_exchange_code_expires_at", "exchange_code_expires_at"),
    )

    request_id: str = Field(primary_key=True)
    pkce_challenge: str
    pkce_method: str = "S256"
    redirect_uri: str = ""
    state_hash: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
    approved_at: Optional[datetime] = None
    approving_wallet: Optional[str] = None
    exchange_code_hash: Optional[str] = None
    exchange_code_expires_at: Optional[datetime] = None
    consumed_at: Optional[datetime] = None
    status: str = "pending"
    failure_reason: str = ""
