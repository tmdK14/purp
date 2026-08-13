"""Durable replay-nonce store for the emergency gateway.

The in-process :class:`~app.gateway.InMemoryNonceStore` cannot survive a restart
and is not shared across replicas, so a captured mutating request could be
replayed against a fresh process. This module provides a SQL-backed store whose
uniqueness constraint makes a replay impossible even across restarts/replicas.

Nothing sensitive is persisted: only the nonce itself (an opaque one-time token
supplied by the caller), and a timestamp used to prune old rows. Auth tokens,
reasons, and agent identifiers are never written here.
"""
from __future__ import annotations

import time
from typing import Any

_DEFAULT_TTL_SECONDS = 24 * 60 * 60


class NonceStoreUnavailable(RuntimeError):
    """The durable nonce store could not be reached or written.

    Raised so the caller can fail CLOSED: if we cannot prove a nonce is unused,
    a mutating emergency request must be refused rather than accepted blindly.
    Messages carry no DSN, credential, host, or nonce value.
    """


class SqlNonceStore:
    """A replay-nonce store backed by any SQLAlchemy-compatible engine.

    ``seen`` / ``remember`` implement the :class:`~app.gateway.NonceStore`
    protocol. ``remember`` relies on the table's PRIMARY KEY for atomicity, so
    two concurrent processes cannot both accept the same nonce.
    """

    def __init__(self, *, engine: Any, table_name: str = "emergency_gateway_nonce",
                 ttl_seconds: int = _DEFAULT_TTL_SECONDS) -> None:
        self._engine = engine
        self._table = table_name
        self._ttl = int(ttl_seconds)

    # ------------------------------------------------------------------ #
    def ensure_schema(self) -> None:
        """Create the nonce table if absent (idempotent)."""
        from sqlalchemy import text

        try:
            with self._engine.begin() as conn:
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {self._table} ("
                        "nonce VARCHAR(255) PRIMARY KEY, "
                        "created_at DOUBLE PRECISION NOT NULL)"
                    )
                )
        except Exception as exc:  # noqa: BLE001 - sanitized, never leaks the DSN
            raise NonceStoreUnavailable(
                f"could not initialize the nonce table ({type(exc).__name__})"
            ) from exc

    def seen(self, nonce: str) -> bool:
        """True when ``nonce`` has already been consumed.

        A store failure raises :class:`NonceStoreUnavailable` rather than
        returning False, so an unreachable store can never be mistaken for
        "this nonce is fresh".
        """
        from sqlalchemy import text

        try:
            with self._engine.connect() as conn:
                row = conn.execute(
                    text(f"SELECT 1 FROM {self._table} WHERE nonce = :n"),
                    {"n": nonce},
                ).first()
            return row is not None
        except Exception as exc:  # noqa: BLE001
            raise NonceStoreUnavailable(
                f"could not read the nonce store ({type(exc).__name__})"
            ) from exc

    def remember(self, nonce: str) -> None:
        """Record ``nonce`` as consumed, pruning expired rows first.

        A PRIMARY KEY violation means a concurrent process consumed the same
        nonce first -- that is a REPLAY, so it is surfaced as unavailable and
        the caller fails closed rather than proceeding.
        """
        from sqlalchemy import text

        now = time.time()
        try:
            with self._engine.begin() as conn:
                conn.execute(
                    text(f"DELETE FROM {self._table} WHERE created_at < :cutoff"),
                    {"cutoff": now - self._ttl},
                )
                conn.execute(
                    text(f"INSERT INTO {self._table} (nonce, created_at) VALUES (:n, :t)"),
                    {"n": nonce, "t": now},
                )
        except Exception as exc:  # noqa: BLE001
            raise NonceStoreUnavailable(
                f"could not record the nonce ({type(exc).__name__})"
            ) from exc


__all__ = ["SqlNonceStore", "NonceStoreUnavailable"]
