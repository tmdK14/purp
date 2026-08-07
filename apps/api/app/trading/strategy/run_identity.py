"""Deterministic strategy-run identity (Plan 7, Phase 3B).

A strategy run is uniquely and deterministically identified by the agent, its
active strategy version, the exact spec content (``spec_hash``), and the bar
"slot" it was evaluated against. Re-evaluating the same slot yields the same
``run_id`` (idempotent, never a duplicate run), while a distinct slot or spec
yields a distinct run. ``market_snapshot_id`` names the exact bar a signal was
derived from, so the downstream proposal's determinism axis is stable.

Only stdlib is used; no floating-point value appears here.
"""
from __future__ import annotations

import base64
from datetime import datetime
from hashlib import blake2b
from typing import Optional

__all__ = ["compute_strategy_run_id", "market_snapshot_id_for"]


def _b32(data: bytes) -> str:
    return base64.b32encode(data).decode("ascii").rstrip("=").lower()


def compute_strategy_run_id(
    *,
    environment: str,
    live_agent_id: int,
    strategy_version_id: int,
    spec_hash: str,
    bar_timestamp: Optional[datetime],
) -> str:
    """Deterministic ``run_`` id for one evaluation slot."""
    slot = bar_timestamp.isoformat() if bar_timestamp is not None else "no-bar"
    seed = "|".join(
        [
            environment,
            str(live_agent_id),
            str(strategy_version_id),
            spec_hash,
            slot,
        ]
    ).encode("utf-8")
    return "run_" + _b32(blake2b(seed, digest_size=16).digest())


def market_snapshot_id_for(*, market_id: int, bar_timestamp: datetime) -> str:
    """A stable, human-readable id for the exact bar a signal used."""
    return f"{market_id}:{bar_timestamp.isoformat()}"
