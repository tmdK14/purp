"""Task A8: measured p50/p95 latency for the public marketplace read surface.

TestClient in-process timing is the honest local proxy for production request
latency -- not a substitute for real network/infra measurement. It excludes
TCP/TLS handshake, proxy/CDN hops, and real network jitter, but it does
exercise the full FastAPI dependency graph, SQLAlchemy query execution, and
Pydantic serialization for each request -- the same code path a real request
runs, minus the wire.

Seeding reuses the fixture builders from ``test_v1_public_explore.py``
(``_make_agent``/``_make_vault``/``_snapshot``/``_markets``/``_strategy``)
and the real ``refresh_marketplace_metrics`` precompute path, rather than
hand-writing a second seeding implementation, so this timing fixture can
never silently diverge from the shape the other public-surface tests already
exercise.

Set ``PURP_SKIP_TIMING=1`` to skip this module (useful for flaky/loaded CI
runners); it runs by default.
"""
from __future__ import annotations

import os
import statistics
import time
from decimal import Decimal
from datetime import timedelta

import pytest
from sqlmodel import Session

from app.v1.models import User
from app.v1.vaults.marketplace_metrics import refresh_marketplace_metrics

from app.tests.test_v1_public_explore import (  # noqa: F401
    FIXED_NOW,
    _make_agent,
    _make_vault,
    _markets,
    _snapshot,
    _strategy,
    client,
    engine,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("PURP_SKIP_TIMING") == "1",
    reason="PURP_SKIP_TIMING=1: timing suite disabled for this run",
)

N_AGENTS = 30
P95_BUDGET_MS = 250.0

_MARKETS = ["BTC-PERP", "ETH-PERP", "SOL-PERP"]
_STRATEGIES = ["momentum", "mean_reversion", "arbitrage"]


@pytest.fixture()
def timing_marketplace(engine):
    """~30 published public agents, each with a vault, NAV history, a
    market, a strategy category, and (for half of them) a display-named
    developer -- enough to drive explore/detail/performance-series/developers
    with realistic, non-trivial payloads."""
    vault_ids: list[int] = []
    agent_ids: list[int] = []
    user_ids: list[int] = []
    with Session(engine) as session:
        for i in range(N_AGENTS):
            owner_address = "0x" + f"{i:040x}"
            owner_user_id = None
            if i % 2 == 0:
                user = User(wallet_address=owner_address, display_name=f"Dev Team {i}")
                session.add(user)
                session.flush()
                owner_user_id = user.id
                user_ids.append(owner_user_id)

            agent = _make_agent(
                session,
                name=f"Timing Agent {i}",
                ticker=f"TMG{i}",
                owner_address=owner_address,
                owner_user_id=owner_user_id,
            )
            vault = _make_vault(
                session,
                agent,
                cash=str(1000 + i * 137),
                shares=str(1000 + i * 137),
                capacity=str(50_000 + i * 1000),
                created_at=FIXED_NOW - timedelta(days=10 + i * 5),
            )
            # A handful of daily NAV points over the trailing ~30d so
            # performance-series and the explore sparkline both have real
            # series to downsample/serialize, not just two points.
            for d in range(10, -1, -1):
                price = Decimal("100") + Decimal(i) + Decimal(d) * Decimal("0.25")
                _snapshot(session, vault, ts=FIXED_NOW - timedelta(days=d), price=str(price))
            _markets(session, vault, [_MARKETS[i % len(_MARKETS)]])
            _strategy(session, agent, _STRATEGIES[i % len(_STRATEGIES)])

            vault_ids.append(vault.id)
            agent_ids.append(agent.id)

        session.commit()
        refresh_marketplace_metrics(session, now=FIXED_NOW)
        session.commit()

    return {"vault_ids": vault_ids, "agent_ids": agent_ids, "user_ids": user_ids}


def _timed_get(client, url: str) -> tuple[float, int]:
    start = time.perf_counter()
    response = client.get(url)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    assert response.status_code == 200, f"{url} -> {response.status_code}: {response.text}"
    return elapsed_ms, response.status_code


def _percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile -- no numpy dependency for a 12-13 sample group."""
    ordered = sorted(values)
    if not ordered:
        return 0.0
    k = max(0, min(len(ordered) - 1, int(round(pct / 100.0 * (len(ordered) - 1)))))
    return ordered[k]


def test_public_marketplace_p95_under_budget(client, timing_marketplace):
    vault_ids = timing_marketplace["vault_ids"]
    agent_ids = timing_marketplace["agent_ids"]
    user_ids = timing_marketplace["user_ids"]

    explore_urls = [
        "/v1/explore/agents?limit=24",
        "/v1/explore/agents?sort=trending&limit=24",
        "/v1/explore/agents?sort=return_7d&limit=24",
        "/v1/explore/agents?sort=return_30d&limit=24",
        "/v1/explore/agents?sort=aum&limit=24",
        "/v1/explore/agents?sort=drawdown&limit=24",
        "/v1/explore/agents?sort=newest&limit=24",
        "/v1/explore/agents?sort=risk_adjusted&limit=24",
        "/v1/explore/agents?limit=10",
        "/v1/explore/agents?limit=10&mode=paper",
        "/v1/explore/agents?limit=10&market=BTC-PERP",
        "/v1/explore/agents?limit=10&strategy=momentum",
        "/v1/explore/agents?limit=10&deposits_open=true",
        "/v1/explore/agents?limit=10&min_track_days=5",
        "/v1/explore/agents?limit=10&q=timing",
    ]
    # A real page-2 fetch via cursor, not just a repeat of page 1.
    page1 = client.get("/v1/explore/agents?sort=aum&limit=10").json()
    if page1.get("next_cursor"):
        explore_urls.append(f"/v1/explore/agents?sort=aum&limit=10&cursor={page1['next_cursor']}")

    detail_urls = [f"/v1/public/agents/{agent_id}" for agent_id in agent_ids[:15]]

    series_urls = [
        f"/v1/public/vaults/{vault_id}/performance-series?range={rng}&interval={interval}"
        for vault_id, (rng, interval) in zip(
            vault_ids[:12],
            [("7d", "hour"), ("30d", "day"), ("90d", "day")] * 4,
        )
    ]

    developers_urls = [
        "/v1/developers?limit=24",
        "/v1/developers?limit=10",
        "/v1/developers?limit=24",
        "/v1/developers?limit=5",
        "/v1/developers?limit=24",
    ]
    dev_page1 = client.get("/v1/developers?limit=5").json()
    if dev_page1.get("next_cursor"):
        developers_urls.append(f"/v1/developers?limit=5&cursor={dev_page1['next_cursor']}")
    # Developer profile detail reads, keyed off the owner_user_id values seeded
    # above (every even-indexed agent got a display-named User in
    # timing_marketplace).
    developers_urls.extend(f"/v1/developers/{dev_id}" for dev_id in user_ids[:6])

    groups: dict[str, list[str]] = {
        "explore": explore_urls,
        "agent_detail": detail_urls,
        "performance_series": series_urls,
        "developers": developers_urls,
    }

    # Pad every group up to its share of 50 total requests by cycling its URLs,
    # so the 50-request budget is spent proportionally rather than front-loaded
    # onto whichever group happens to list the most distinct URLs.
    total_requests = 50
    per_group = total_requests // len(groups)
    timings: dict[str, list[float]] = {name: [] for name in groups}

    request_count = 0
    for name, urls in groups.items():
        assert urls, f"{name} has no URLs to time"
        n = per_group if name != "developers" else total_requests - per_group * (len(groups) - 1)
        for i in range(n):
            url = urls[i % len(urls)]
            elapsed_ms, _ = _timed_get(client, url)
            timings[name].append(elapsed_ms)
            request_count += 1

    assert request_count >= total_requests

    summary = {}
    for name, values in timings.items():
        p50 = _percentile(values, 50)
        p95 = _percentile(values, 95)
        summary[name] = {"n": len(values), "p50_ms": round(p50, 3), "p95_ms": round(p95, 3)}
        assert p95 < P95_BUDGET_MS, f"{name}: p95={p95:.2f}ms exceeds {P95_BUDGET_MS}ms budget ({values})"

    # Surfaced in `pytest -q -s` / CI logs as the measured evidence for
    # docs/v1/phase5-backend-verification.md. Not asserted on beyond the p95
    # budget checks above -- this print is the record, not a second gate.
    print("\npublic marketplace timing (TestClient in-process, ms):")
    for name, stats in summary.items():
        print(f"  {name}: n={stats['n']} p50={stats['p50_ms']} p95={stats['p95_ms']}")
