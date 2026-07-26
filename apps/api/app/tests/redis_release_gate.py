"""Redis-only distributed rate-limit gate, invoked explicitly by CI."""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from redis import Redis

from app.v1.errors import ErrorCode, V1Error
from app.v1.rate_limit import RuntimeRateLimiter


REDIS_URL = os.environ["PURP_TEST_REDIS_URL"]


def test_real_redis_state_is_shared_across_limiter_instances():
    key = f"release-gate-{uuid4().hex}"
    first = RuntimeRateLimiter(REDIS_URL, require_redis=True, clock=lambda: 120.0)
    second = RuntimeRateLimiter(REDIS_URL, require_redis=True, clock=lambda: 120.0)
    first.startup()
    second.startup()

    first.hit(key, limit=2, window_seconds=60)
    second.hit(key, limit=2, window_seconds=60)
    with pytest.raises(V1Error) as caught:
        first.hit(key, limit=2, window_seconds=60)

    assert caught.value.status_code == 429
    assert caught.value.code == ErrorCode.RATE_LIMITED


def test_required_redis_outage_fails_closed():
    client = Redis.from_url(REDIS_URL)
    host = client.connection_pool.connection_kwargs.get("host", "127.0.0.1")
    unavailable = f"redis://{host}:1/15"
    limiter = RuntimeRateLimiter(unavailable, require_redis=True)

    with pytest.raises(RuntimeError, match="Redis is required but unavailable"):
        limiter.startup()
