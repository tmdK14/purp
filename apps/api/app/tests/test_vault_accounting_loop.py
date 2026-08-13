"""The gated vault-accounting loop keeps the public marketplace alive.

`/v1/explore/agents` INNER JOINs `vault_marketplace_metrics`; nothing but
`run_vault_accounting_cycle` writes that table, and nothing but this loop
schedules the cycle. These tests pin three properties that, together, are the
difference between a populated marketplace and a permanently empty one:

* the loop is default-off wiring -- it is started iff `v1_vault_accounting_enabled`
  is set, because two API instances share one database and only one should
  schedule the (idempotent) cycle;
* a single pass calls the cycle and records a `success` job run; and
* a cycle that raises never escapes the loop -- the loop records a `failure`
  and proceeds to its sleep rather than dying and taking the marketplace down
  until the next deploy.
"""
from __future__ import annotations

import asyncio

import pytest

from app.config import settings
from app.v1.observability import metrics as obs_metrics


def _count(metric, **labels) -> float:
    """Sum the `_total` samples of a counter family matching `labels`.

    Mirrors the helper in `test_metrics_events.py`; a not-yet-observed label
    combination reads as 0, so before/after deltas need no registry reset.
    """
    total = 0.0
    for family in metric.collect():
        for sample in family.samples:
            if not sample.name.endswith("_total"):
                continue
            if all(sample.labels.get(k) == v for k, v in labels.items()):
                total += sample.value
    return total


_REPORT = {
    "snapshot_interval": 0,
    "snapshot_daily": 0,
    "performance_aggregation": 0,
    "fee_estimation": 0,
    "fee_settlement": 0,
    "invariant_checks": 0,
    "marketplace_metrics": 3,
}


# --- Lifespan wiring: default-off, opt-in ------------------------------------


def _drive_lifespan(monkeypatch) -> list[str]:
    """Enter the app lifespan once, capturing the names of every loop the
    startup schedules, with all startup side effects neutralized.

    We only care which background loops get an `asyncio.create_task`, so the
    fake task closes each coroutine (no loop actually runs) and the config
    validators / DB init / rate-limiter startup are stubbed to no-ops. This
    isolates the gating conditional from unrelated startup behaviour.
    """
    import app.main as main_module

    created: list[str] = []

    class _DummyTask:
        def cancel(self) -> None:
            pass

        def __await__(self):
            async def _noop():
                return None

            return _noop().__await__()

    def _fake_create_task(coro):
        created.append(coro.cr_code.co_name)
        coro.close()
        return _DummyTask()

    monkeypatch.setattr(main_module.asyncio, "create_task", _fake_create_task)
    monkeypatch.setattr(main_module, "configure_logging", lambda **_: None)
    monkeypatch.setattr(main_module, "validate_metrics_config", lambda _s: None)
    monkeypatch.setattr(main_module, "validate_database_config", lambda _s: None)
    monkeypatch.setattr(main_module, "validate_privy_config", lambda _s: None)
    monkeypatch.setattr(main_module, "validate_production_config", lambda _s: None)
    monkeypatch.setattr(main_module, "assert_single_process", lambda: None)
    monkeypatch.setattr(main_module, "init_db", lambda: None)
    monkeypatch.setattr(
        main_module, "runtime_credential_config_status", lambda _s: (True, "")
    )
    monkeypatch.setattr(main_module.runtime_rate_limiter, "startup", lambda: None)

    import app.trading.recovery.proposal_recovery as recovery
    monkeypatch.setattr(recovery, "recover_proposals", lambda *a, **k: None)

    async def _run() -> None:
        async with main_module.lifespan(main_module.app):
            pass

    asyncio.run(_run())
    return created


def test_lifespan_does_not_start_the_loop_when_flag_is_false(monkeypatch):
    monkeypatch.setattr(settings, "v1_vault_accounting_enabled", False)
    created = _drive_lifespan(monkeypatch)
    assert "_vault_accounting_loop" not in created


def test_lifespan_starts_the_loop_when_flag_is_true(monkeypatch):
    monkeypatch.setattr(settings, "v1_vault_accounting_enabled", True)
    monkeypatch.setattr(settings, "v1_vault_accounting_interval_seconds", 300)
    created = _drive_lifespan(monkeypatch)
    assert "_vault_accounting_loop" in created


# --- One pass of the loop ----------------------------------------------------


def test_one_pass_invokes_the_cycle_and_records_a_success(monkeypatch):
    import app.main as main_module
    import app.jobs.vault_accounting as vault_accounting

    calls: list[dict] = []

    def _fake_cycle(session, *, now):
        calls.append({"now": now})
        return dict(_REPORT)

    monkeypatch.setattr(vault_accounting, "run_vault_accounting_cycle", _fake_cycle)

    async def _boom_sleep(_seconds):
        # Stop the otherwise-infinite loop at the tick boundary, exactly like
        # the source_refresh loop test does.
        raise asyncio.CancelledError()

    monkeypatch.setattr(main_module.asyncio, "sleep", _boom_sleep)

    before = _count(
        obs_metrics.JOB_RUNS_TOTAL, job="vault_accounting", result="success"
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main_module._vault_accounting_loop())
    after = _count(
        obs_metrics.JOB_RUNS_TOTAL, job="vault_accounting", result="success"
    )

    assert len(calls) == 1
    assert calls[0]["now"] is not None
    assert after == before + 1


def test_cycle_exception_does_not_escape_the_loop_and_records_a_failure(monkeypatch):
    import app.main as main_module
    import app.jobs.vault_accounting as vault_accounting

    class _Sentinel(Exception):
        pass

    def _boom_cycle(session, *, now):
        raise RuntimeError("cycle blew up")

    monkeypatch.setattr(vault_accounting, "run_vault_accounting_cycle", _boom_cycle)

    async def _sentinel_sleep(_seconds):
        # Reaching the sleep proves the RuntimeError was swallowed rather than
        # propagated; the sentinel then breaks us out after this one iteration.
        raise _Sentinel()

    monkeypatch.setattr(main_module.asyncio, "sleep", _sentinel_sleep)

    before = _count(
        obs_metrics.JOB_RUNS_TOTAL, job="vault_accounting", result="failure"
    )
    # The escaping exception is the sleep sentinel, never the cycle's RuntimeError.
    with pytest.raises(_Sentinel):
        asyncio.run(main_module._vault_accounting_loop())
    after = _count(
        obs_metrics.JOB_RUNS_TOTAL, job="vault_accounting", result="failure"
    )

    assert after == before + 1
