"""start_worker smoke test (Plan 2 regression guard).

Executes ``start_worker._run`` with every loop disabled. ``_run`` imports its
loop symbols at function entry regardless of settings, so a dangling reference
to a deleted symbol (e.g. the retired System B ``_reconciliation_loop``) raises
ImportError here instead of only at worker boot in production. No test imported
``_run`` before, which is how the broken import slipped through.
"""
from __future__ import annotations

import asyncio

import start_worker
from app.config import settings


def test_run_imports_resolve_and_exit_cleanly_when_all_loops_disabled(monkeypatch):
    # Disable every loop so _run reaches its "nothing to run" early return
    # without creating background tasks — but only after it has executed its
    # top-of-function imports (which is what this guards).
    monkeypatch.setattr(settings, "launchpad_enabled", False)
    monkeypatch.setattr(settings, "agent_worker_interval_seconds", 0)
    monkeypatch.setattr(settings, "agent_source_refresh_enabled", False)

    # Must not raise ImportError / NameError for a deleted symbol.
    asyncio.run(start_worker._run())


def test_start_worker_does_not_reference_retired_reconciliation_loop():
    import inspect

    source = inspect.getsource(start_worker)
    assert "_reconciliation_loop" not in source
