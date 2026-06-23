"""Collector retry tests — transient venue/proxy errors should recover."""
from __future__ import annotations

import asyncio

import pytest

from app.jobs.collect_snapshots import _retry


def test_retry_recovers_after_transient_failures():
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("522 transient")
        return "ok"

    assert asyncio.run(_retry(flaky, attempts=3, base_delay=0.01)) == "ok"
    assert calls["n"] == 3


def test_retry_raises_after_exhausting_attempts():
    async def broken():
        raise RuntimeError("blocked")

    with pytest.raises(RuntimeError, match="blocked"):
        asyncio.run(_retry(broken, attempts=3, base_delay=0.01))
