"""Regression coverage for runtime rate-limiter test isolation.

A lifespan-entering test (`with TestClient(app):`) calls
`runtime_rate_limiter.startup()`, which in CI connects the shared singleton to a
live Redis service. Without isolation that Redis backend -- and its accumulated
`preauth:testclient` bucket -- leaks into every later runtime test and produces
spurious `429`s. The autouse `_isolate_runtime_rate_limiter` fixture in
`conftest.py` must reset the singleton to single-process mode between tests.

These two tests run in definition order: the first leaves the singleton in
distributed mode; the second proves the next test nonetheless starts clean.
"""
from __future__ import annotations

import app.main as main_module


def test_a_lifespan_entry_can_flip_the_singleton_into_distributed_mode():
    # Simulate a lifespan-entering test connecting the shared singleton to Redis.
    main_module.runtime_rate_limiter._redis = object()
    assert main_module.runtime_rate_limiter.distributed is True


def test_b_next_test_starts_with_a_clean_single_process_limiter():
    limiter = main_module.runtime_rate_limiter
    # The autouse isolation fixture reset the singleton between tests, so this
    # test does not inherit the previous test's Redis backend.
    assert limiter.distributed is False
    # A pre-auth budget check therefore uses the clean in-memory path and is not
    # contaminated by any bucket accumulated under a leaked Redis connection.
    for _ in range(5):
        limiter.hit("preauth:testclient", limit=600, window_seconds=60)
    assert any(key[0] == "preauth:testclient" for key in limiter._local)
