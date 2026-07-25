from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel

from app import models as _legacy_models  # noqa: F401 - registers full metadata
from app.config import settings
from app.tests.conftest import count_queries
from app.v1.admin_credentials import (
    AdminPepperRegistry,
    generate_admin_token,
    hash_admin_secret,
    mint_admin_session,
    parse_admin_token,
    resolve_admin_session,
    revoke_admin_session,
    revoke_all_admin_sessions,
)
from app.v1.admin_models import AdminSession
from app.v1.errors import V1Error


WALLET = "0x" + "a" * 40


@pytest.fixture()
def engine():
    value = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(value)
    return value


@pytest.fixture()
def session(engine):
    with Session(engine) as db_session:
        yield db_session


@pytest.fixture(autouse=True)
def admin_pepper(monkeypatch):
    monkeypatch.setattr(settings, "admin_session_pepper", "current-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 3)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", '{"2":"old-admin-pepper"}')
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)


def test_generated_token_shape_and_prefix_indexable():
    gen = generate_admin_token()
    assert gen.plaintext.startswith("purp_adm_")
    assert gen.plaintext.count("_") >= 3
    parsed = parse_admin_token(gen.plaintext)
    assert parsed.prefix == gen.prefix
    assert hash_admin_secret(parsed.secret) == gen.token_hash


def test_resolve_uses_prefix_lookup_not_full_scan(session):
    now = datetime.now(timezone.utc)
    plaintext, record = mint_admin_session(
        session,
        wallet_address=WALLET,
        exchange_request_id="req-1",
        now=now,
    )
    with count_queries(session) as counter:
        resolved = resolve_admin_session(session, plaintext, now=now)
    assert resolved is not None
    assert resolved.id == record.id

    select_statements = [s for s in counter.statements if s.strip().upper().startswith("SELECT")]
    assert select_statements, "expected at least one SELECT"
    # Every SELECT against admin_sessions must carry a WHERE clause -- no
    # statement may scan the whole table. The lookup itself must filter on
    # the indexed token_prefix column, not iterate every row to compare hashes.
    prefix_lookups = [s for s in select_statements if "WHERE" in s.upper()]
    assert len(prefix_lookups) == len(select_statements), "found a full-table SELECT"
    assert any("admin_sessions" in s and "token_prefix" in s for s in select_statements)


def test_wrong_secret_same_prefix_is_rejected(session):
    now = datetime.now(timezone.utc)
    plaintext, record = mint_admin_session(
        session,
        wallet_address=WALLET,
        exchange_request_id="req-2",
        now=now,
    )
    tampered = plaintext[:-1] + ("x" if plaintext[-1] != "x" else "y")
    assert resolve_admin_session(session, tampered, now=now) is None


def test_unknown_prefix_is_rejected(session):
    now = datetime.now(timezone.utc)
    mint_admin_session(session, wallet_address=WALLET, exchange_request_id="req-3", now=now)
    unknown = generate_admin_token().plaintext
    assert resolve_admin_session(session, unknown, now=now) is None


def test_expired_and_revoked_sessions_are_rejected(session):
    now = datetime.now(timezone.utc)
    expired_plaintext, expired_record = mint_admin_session(
        session,
        wallet_address=WALLET,
        exchange_request_id="req-expired",
        now=now - timedelta(minutes=30),
    )
    assert resolve_admin_session(session, expired_plaintext, now=now) is None

    revoked_plaintext, revoked_record = mint_admin_session(
        session,
        wallet_address=WALLET,
        exchange_request_id="req-revoked",
        now=now,
    )
    revoke_admin_session(session, revoked_record.id, now=now)
    assert resolve_admin_session(session, revoked_plaintext, now=now) is None


def test_missing_pepper_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "admin_session_pepper", "")
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    with pytest.raises(V1Error) as exc_info:
        generate_admin_token()
    assert exc_info.value.status_code == 503


def test_previous_pepper_version_still_verifies(session):
    now = datetime.now(timezone.utc)
    old_registry = AdminPepperRegistry(
        current_version=2, secrets={2: b"old-admin-pepper", 3: b"current-admin-pepper"}
    )
    plaintext, record = mint_admin_session(
        session,
        wallet_address=WALLET,
        exchange_request_id="req-old-version",
        now=now,
        registry=old_registry,
    )
    assert record.pepper_version == 2
    # Resolution uses the *current* default registry (version 3), which still
    # carries version 2 as a previous pepper -- verification must still work.
    resolved = resolve_admin_session(session, plaintext, now=now)
    assert resolved is not None
    assert resolved.id == record.id


def test_malformed_admin_addresses_fail_closed(monkeypatch):
    monkeypatch.setattr(settings, "admin_addresses", "0xnot-an-address")
    with pytest.raises(ValueError):
        settings.admin_address_list


def test_admin_addresses_are_normalized(monkeypatch):
    addr = "0x" + "B" * 40
    monkeypatch.setattr(settings, "admin_addresses", f" {addr}, {addr.lower()} ,")
    normalized = settings.admin_address_list
    assert normalized == [addr.lower()]


def test_revoke_all_admin_sessions(session):
    now = datetime.now(timezone.utc)
    mint_admin_session(session, wallet_address=WALLET, exchange_request_id="req-a", now=now)
    mint_admin_session(session, wallet_address=WALLET, exchange_request_id="req-b", now=now)
    other_wallet = "0x" + "c" * 40
    mint_admin_session(session, wallet_address=other_wallet, exchange_request_id="req-c", now=now)

    count = revoke_all_admin_sessions(session, WALLET, now=now)
    assert count == 2

    from sqlmodel import select

    remaining = session.exec(
        select(AdminSession).where(AdminSession.wallet_address == other_wallet)
    ).all()
    assert all(r.revoked_at is None for r in remaining)
