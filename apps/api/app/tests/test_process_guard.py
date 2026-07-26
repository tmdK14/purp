"""Phase 6 WS3 Task 1: deterministic multi-worker startup guard.

`assert_single_process` must raise `RuntimeError` in EVERY environment
(development, staging, production) when a concrete multi-worker indicator
is present, and must be silent otherwise. Detection is deterministic --
based on known env vars, never hostname/provider heuristics.
"""
from __future__ import annotations

import pytest

from app.v1.observability.process_guard import assert_single_process


@pytest.mark.parametrize(
    "env,val",
    [
        ("WEB_CONCURRENCY", "2"),
        ("UVICORN_WORKERS", "4"),
        ("PURP_METRICS_MULTIPROC", "1"),
    ],
)
def test_multi_worker_indicator_aborts_startup_every_environment(env, val):
    for purp_env in ("development", "staging", "production"):
        environ = {"PURP_ENVIRONMENT": purp_env, env: val}
        with pytest.raises(RuntimeError):
            assert_single_process(environ)


def test_gunicorn_cmd_args_workers_flag_aborts_startup():
    for purp_env in ("development", "staging", "production"):
        environ = {"PURP_ENVIRONMENT": purp_env, "GUNICORN_CMD_ARGS": "--workers=3 --bind=0.0.0.0:8000"}
        with pytest.raises(RuntimeError):
            assert_single_process(environ)


def test_gunicorn_cmd_args_short_workers_flag_aborts_startup():
    environ = {"GUNICORN_CMD_ARGS": "-w 4"}
    with pytest.raises(RuntimeError):
        assert_single_process(environ)


def test_web_concurrency_of_one_is_ok():
    environ = {"WEB_CONCURRENCY": "1"}
    assert assert_single_process(environ) is None


def test_uvicorn_workers_of_one_is_ok():
    environ = {"UVICORN_WORKERS": "1"}
    assert assert_single_process(environ) is None


def test_single_process_ok():
    assert assert_single_process({}) is None


def test_single_process_ok_default_reads_os_environ(monkeypatch):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)
    monkeypatch.delenv("GUNICORN_CMD_ARGS", raising=False)
    monkeypatch.delenv("PURP_METRICS_MULTIPROC", raising=False)
    assert assert_single_process() is None
