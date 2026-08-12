"""Fenced per-agent lease wiring on the live-execution route (real-money safety).

The route used to construct the signer dispatch client with a CONSTANT
``fencing_token_provider=lambda: 1``. A constant token fences nobody: a stale or
concurrent worker for the same agent could still dispatch, so two workflows could
both submit. These tests pin the real per-agent fenced lease that replaced it:

* a dispatch carries the lease's REAL monotonic fencing token (never the old
  constant ``1``);
* the token provider is read FRESH per dispatch and fails closed if the agent's
  fencing generation advanced (a stale generation must never submit);
* if the per-agent workflow lock is held by another operation the route refuses
  with a typed error and dispatches NOTHING (the transport is never called);
* the lease is released (not leaked) on both the success and the error paths.

The route holds a :class:`~app.trading.coordination.agent_lock.FencedLease` for
the duration of the submission (see the module docstring rationale in the route),
so these tests drive it through the same in-memory ``Harness`` the wiring tests
use -- no real infrastructure.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
from sqlmodel import select

from app.tests.trading.test_live_submission_route import NOW, Harness, _Settings
from app.trading.coordination import (
    StaleFencingToken,
    WorkflowPriority,
    acquire as acquire_agent_lease,
    release as release_agent_lease,
    validate as validate_agent_lease,
)
from app.trading.models import AgentWorkflowLock
from app.trading.models.live_agent import LiveAgent


def _agent_id(h: Harness) -> int:
    return h.session.exec(select(LiveAgent)).first().id


def _lock_row(h: Harness) -> AgentWorkflowLock | None:
    return h.session.exec(select(AgentWorkflowLock)).first()


def _real_now() -> datetime:
    # The route acquires its lease against the real wall clock, so a blocking
    # lease seeded by a test must use the same clock to still be unexpired when the
    # route runs (the fixed NOW = 2026-08-01 sentinel would already have expired).
    return datetime.now(timezone.utc)


def _bump_generation(h: Harness, *, times: int) -> int:
    """Advance the agent's fencing generation ``times`` times, then release.

    Leaves the lock inactive but with an advanced ``fencing_token`` so the token
    the route subsequently acquires is strictly greater than the old constant 1 --
    proving the dispatch uses the REAL generation, not a hardcoded value.
    """
    agent_id = _agent_id(h)
    for _ in range(times):
        lease = acquire_agent_lease(
            h.session,
            live_agent_id=agent_id,
            holder="test-bump",
            priority=WorkflowPriority.NORMAL_STRATEGY,
            now=NOW,
        )
        release_agent_lease(h.session, lease, NOW)
    h.session.commit()
    return _lock_row(h).fencing_token


# --------------------------------------------------------------------------- #
# a dispatch uses the lease's REAL fencing token (not the old constant 1)
# --------------------------------------------------------------------------- #
def test_dispatch_uses_real_lease_fencing_token_not_constant() -> None:
    captured: dict = {}

    def _handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"venue_order_id": "777"})

    h = Harness(_handler)
    # Advance the generation so the route's acquired token is > 1; a value of 1
    # would be indistinguishable from the old hardcoded constant.
    base = _bump_generation(h, times=3)
    assert base == 3

    resp = h.submit()
    assert resp.status_code == 200, resp.text

    # The wire body carried the lease's real, monotonic token -- the next
    # generation after the bumps -- and NOT the old constant 1.
    assert captured["body"]["fencing_token"] == base + 1 == 4
    assert captured["body"]["fencing_token"] != 1
    # It matches the authoritative lock row's current generation.
    assert _lock_row(h).fencing_token == base + 1


# --------------------------------------------------------------------------- #
# the provider is read per dispatch and reflects a changed generation
# --------------------------------------------------------------------------- #
def test_token_provider_is_read_fresh_and_fails_closed_on_advanced_generation() -> None:
    """The route's provider re-validates the lease against the lock row on EVERY
    call, so a generation that advanced underneath it fails closed instead of
    submitting a stale token.

    This mirrors the exact closure the route installs
    (``validate`` the lease, then return its token).
    """
    h = Harness(lambda request: httpx.Response(200, json={"venue_order_id": "1"}))
    agent_id = _agent_id(h)

    lease = acquire_agent_lease(
        h.session,
        live_agent_id=agent_id,
        holder="live-exec:idem",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=NOW,
    )

    def provider() -> int:
        validate_agent_lease(h.session, lease, NOW)
        return lease.fencing_token

    # Fresh read #1: returns the current, real generation.
    assert provider() == lease.fencing_token == 1

    # A higher-priority workflow preempts the agent, advancing the generation.
    acquire_agent_lease(
        h.session,
        live_agent_id=agent_id,
        holder="worker-emergency",
        priority=WorkflowPriority.EMERGENCY,
        now=NOW,
    )

    # Fresh read #2: the provider re-reads the row, sees the advanced generation,
    # and fails closed -- it never hands the signer a stale token.
    try:
        provider()
        raise AssertionError("provider must fail closed on an advanced generation")
    except StaleFencingToken:
        pass


# --------------------------------------------------------------------------- #
# failure to obtain a lease -> typed refusal and NO dispatch
# --------------------------------------------------------------------------- #
def test_lock_held_by_another_operation_refuses_and_never_dispatches() -> None:
    def _handler(request):  # pragma: no cover - must never be called
        raise AssertionError("a locked agent must not reach the signer")

    h = Harness(_handler)
    agent_id = _agent_id(h)
    # Another operation holds an unexpired, equal-priority lease on this agent.
    acquire_agent_lease(
        h.session,
        live_agent_id=agent_id,
        holder="other-worker",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=_real_now(),
    )
    h.session.commit()

    resp = h.submit()
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "EXTERNAL_GATE_BLOCKED"
    # Fail closed: the signer transport was NEVER called and nothing was persisted.
    assert h.requests == []
    assert h.intents() == []
    assert h.order_row() is None


def test_lock_held_by_higher_priority_refuses_and_never_dispatches() -> None:
    def _handler(request):  # pragma: no cover - must never be called
        raise AssertionError("an agent under a higher-priority op must not dispatch")

    h = Harness(_handler)
    agent_id = _agent_id(h)
    # An emergency workflow holds the lock; a NORMAL_STRATEGY submission cannot
    # preempt it and must refuse.
    acquire_agent_lease(
        h.session,
        live_agent_id=agent_id,
        holder="worker-emergency",
        priority=WorkflowPriority.EMERGENCY,
        now=_real_now(),
    )
    h.session.commit()

    resp = h.submit()
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "EXTERNAL_GATE_BLOCKED"
    assert h.requests == []
    assert h.intents() == []


# --------------------------------------------------------------------------- #
# the lease is released (not leaked) on the success AND error paths
# --------------------------------------------------------------------------- #
def test_lease_released_on_success_path() -> None:
    counter = {"n": 0}

    def _handler(request):
        # Distinct venue ids per call so two successful submissions do not collide
        # on the unique venue_order_index -- this test is about the lease, not ids.
        counter["n"] += 1
        return httpx.Response(200, json={"venue_order_id": str(700 + counter["n"])})

    h = Harness(_handler)
    resp = h.submit()
    assert resp.status_code == 200

    # The lock is released -- a fresh submission for the same agent can acquire
    # again (the lease was not leaked / left held).
    row = _lock_row(h)
    assert row is not None and row.active is False

    # A second, independent submission acquires cleanly and dispatches again.
    second = h.submit(idempotency_key="idem-route-2")
    assert second.status_code == 200
    assert len(h.requests) == 2
    assert _lock_row(h).active is False


def test_lease_released_on_raising_error_path() -> None:
    # A signer 400 is an outright rejection: the dispatch client raises
    # SignerRequestRejected, the route maps it to a typed 422, and -- critically --
    # the lease is still released in the finally so it is never leaked.
    def _handler(request):
        return httpx.Response(400, json={"detail": "bad_fencing_token"})

    h = Harness(_handler)
    resp = h.submit()
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "VALIDATION_ERROR"
    assert len(h.requests) == 1

    # Despite the raising path, the lease was released.
    row = _lock_row(h)
    assert row is not None and row.active is False

    # And a subsequent submission for the same agent is not blocked by a leaked lease.
    second = h.submit(idempotency_key="idem-route-2")
    assert second.status_code == 422
    assert _lock_row(h).active is False


def test_default_first_submission_token_is_positive_monotonic() -> None:
    # Sanity: with no pre-bump, the very first submission acquires generation 1 --
    # a positive int the dispatch client accepts (it rejects <= 0). This documents
    # that the token is real (row-backed), even when its value happens to be 1.
    captured: dict = {}

    def _handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"venue_order_id": "777"})

    h = Harness(_handler)
    resp = h.submit()
    assert resp.status_code == 200
    assert captured["body"]["fencing_token"] == 1
    assert _lock_row(h).fencing_token == 1
