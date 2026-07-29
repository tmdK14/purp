"""Shared test fixtures for the app test suite.

``count_queries`` is the query-counting context manager the Phase 3 risk-context
loader tests use to prove the loader is not N+1. It listens on SQLAlchemy's
``before_cursor_execute`` event, so it counts *real* SQL emissions -- a hidden
lazy load, an autoflush, or a relationship access all show up here, which is the
whole point: the loader's "exactly three round trips" claim is only meaningful if
a fourth emission would make the count test fail.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import pytest
from sqlalchemy import event
from sqlmodel import Session


@pytest.fixture(autouse=True)
def _isolate_runtime_rate_limiter():
    """Keep the module-level ``runtime_rate_limiter`` singleton in single-process
    (in-memory) mode for every test.

    Test isolation: in CI a live Redis service is reachable at the default
    ``runtime_redis_url``. A test that enters the FastAPI lifespan (e.g.
    ``with TestClient(app):``) calls ``runtime_rate_limiter.startup()``, which
    permanently flips the *shared singleton* into Redis mode. From then on
    ``hit()`` uses Redis, each test's ``_local.clear()`` becomes a no-op, and
    every ``TestClient`` request (all from host ``testclient``) accumulates in a
    single Redis fixed-window bucket -- so later runtime tests receive ``429``
    where they expect ``200``/``426``. Locally there is no Redis, so ``startup``
    fails closed to the in-memory path and nothing leaks, which is why this only
    manifested on CI.

    There is no public ``shutdown()`` that clears the backend reference, so this
    fixture resets the private state directly (test-only): drop the Redis
    reference and clear the local buckets before and after every test. Dedicated
    Redis/rate-limiter tests construct their own limiter instances and are
    unaffected; a test that genuinely needs the singleton in Redis mode must opt
    in explicitly within its own body.
    """
    from app.main import runtime_rate_limiter

    runtime_rate_limiter._redis = None
    runtime_rate_limiter._local.clear()
    try:
        yield
    finally:
        runtime_rate_limiter._redis = None
        runtime_rate_limiter._local.clear()


class QueryCounter:
    """Accumulates the SQL statements executed while it is active."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    @property
    def total(self) -> int:
        return len(self.statements)


@contextmanager
def count_queries(session: Session) -> Iterator[QueryCounter]:
    """Count every SQL statement executed on ``session``'s engine in the block."""
    engine = session.get_bind()
    counter = QueryCounter()

    def _record(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        counter.statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", _record)


def assert_vault_invariants(session: Session, *, vault_id: int | None = None) -> None:
    """Fail the calling test if any Phase 4 accounting invariant is violated.

    Called after every scenario step so a corrupted ledger is caught at the
    transaction that corrupted it, not in a NAV number three days later.
    """
    from datetime import datetime, timezone

    from app.v1.vaults import invariants

    findings = invariants.run_invariant_checks(
        session, vault_id=vault_id, now=datetime.now(timezone.utc)
    )
    assert not findings, [f"{f.check}: {f.message} {f.details}" for f in findings]


# --- Privy token fixtures (opt-in; NON-autouse, so the rest of the suite is
# --- unaffected). Shared by the verifier (Task 3) and exchange (Task 4) tests.
@pytest.fixture()
def privy_keys():
    """A fresh ES256 (P-256) keypair as PEM strings: (private_pem, public_pem)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private_key = ec.generate_private_key(ec.SECP256R1())
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


@pytest.fixture()
def make_token(privy_keys):
    """Factory for signed Privy-shaped JWTs.

    Defaults model a valid ACCESS token (non-empty ``sid``, no ``linked_accounts``).
    Pass ``sid=None`` and ``extra={"linked_accounts": ...}`` for an IDENTITY token
    (the real identity token carries no ``sid``). ``alg``/``key`` allow negative
    (wrong-alg / wrong-signature) cases.
    """
    import time as _time

    import jwt as _jwt

    default_priv_pem, _ = privy_keys

    def _make(
        *,
        sub="did:privy:abc",
        aud="app-123",
        iss="privy.io",
        iat=None,
        exp=None,
        sid="sid-abc",
        extra=None,
        alg="ES256",
        key=None,
    ):
        now = int(_time.time())
        payload = {
            "aud": aud,
            "iss": iss,
            "iat": iat if iat is not None else now,
            "exp": exp if exp is not None else now + 600,
        }
        if sub is not None:
            payload["sub"] = sub
        if sid is not None:
            payload["sid"] = sid
        if extra:
            payload.update(extra)
        return _jwt.encode(payload, key if key is not None else default_priv_pem, algorithm=alg)

    return _make
