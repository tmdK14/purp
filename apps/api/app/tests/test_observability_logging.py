"""Phase 6 WS3 Task 2: structured JSON logging.

Proves: canonical JSON fields + `Z` timestamp; no wallet-derived identity
field is ever present (D3); secret- and wallet-shaped values are redacted
before serialization; `request_id` propagates from the `REQUEST_ID`
ContextVar and is reset (does not leak across "requests"); a malformed
inbound request id is replaced with a freshly minted one; a `body`/`response`
field is dropped rather than merely bounded; a formatter/serialization
failure never propagates into the caller; an over-long exception message is
bounded.
"""
from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.v1.observability.logging import (
    REQUEST_ID,
    configure_logging,
    get_logger,
    log_event,
    resolve_request_id,
)


@app.get("/__test_log_request_id_probe")
def _log_request_id_probe():
    log_event(get_logger("t"), "INFO", "test.request_id.probe", "probe")
    return {"ok": True}


def _probe_record(capsys) -> dict:
    """Find the probe's own log line, ignoring any other lines the test
    client's HTTP stack (e.g. httpx) may emit around it."""
    out = capsys.readouterr().out.strip().splitlines()
    for line in reversed(out):
        record = json.loads(line)
        if record.get("event") == "test.request_id.probe":
            return record
    raise AssertionError("expected a test.request_id.probe log line")


@pytest.fixture()
def client():
    value = TestClient(app, raise_server_exceptions=False)
    yield value
    value.close()


def _last_record(capsys) -> dict:
    out = capsys.readouterr().out.strip().splitlines()
    assert out, "expected at least one log line on stdout"
    return json.loads(out[-1])


def test_log_record_is_json_with_canonical_fields(capsys):
    configure_logging(service="purp-api", environment="development")
    log_event(get_logger("t"), "INFO", "job.collect.completed", "ok", job="collect", result="success")
    rec = _last_record(capsys)

    assert rec["event"] == "job.collect.completed"
    assert rec["severity"] == "INFO"
    assert rec["service"] == "purp-api"
    assert rec["environment"] == "development"
    assert rec["message"] == "ok"
    assert rec["job"] == "collect"
    assert rec["result"] == "success"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", rec["timestamp"])
    # D3: never present, regardless of what a caller passes.
    assert set(rec) & {"user_id", "wallet", "address", "actor_id"} == set()


def test_forbidden_identity_fields_are_stripped_even_when_passed(capsys):
    configure_logging(service="purp-api", environment="development")
    log_event(
        get_logger("t"),
        "INFO",
        "x",
        "m",
        user_id="u_123",
        wallet="0x" + "a" * 40,
        address="0x" + "b" * 40,
        actor_id="actor_9",
        job="collect",
    )
    rec = _last_record(capsys)

    assert set(rec) & {"user_id", "wallet", "address", "actor_id"} == set()
    assert rec["job"] == "collect"


def test_secret_and_wallet_values_are_redacted(capsys):
    configure_logging(service="purp-api", environment="development")
    log_event(
        get_logger("t"),
        "INFO",
        "x",
        "m",
        context={"token": "purp_live_abc", "addr": "0x" + "a" * 40},
    )
    out = capsys.readouterr().out

    assert "purp_live_abc" not in out
    assert "0x" + "a" * 40 not in out


def test_bearer_token_is_redacted_from_message(capsys):
    configure_logging(service="purp-api", environment="development")
    log_event(get_logger("t"), "INFO", "x", "auth failed: Bearer abcdef123456")
    out = capsys.readouterr().out

    assert "abcdef123456" not in out


def test_request_id_propagates(capsys):
    configure_logging(service="purp-api", environment="development")
    token = REQUEST_ID.set("req_" + "a" * 32)
    try:
        log_event(get_logger("t"), "INFO", "x", "m")
        rec = _last_record(capsys)
        assert rec["request_id"] == "req_" + "a" * 32
    finally:
        REQUEST_ID.reset(token)


def test_request_id_contextvar_is_reset_between_requests(capsys):
    """A second "request" that supplies no inbound id must not inherit the prior one."""
    configure_logging(service="purp-api", environment="development")

    token = REQUEST_ID.set(resolve_request_id("req_" + "a" * 32))
    log_event(get_logger("t"), "INFO", "x", "first")
    first_rec = _last_record(capsys)
    REQUEST_ID.reset(token)

    token = REQUEST_ID.set(resolve_request_id(None))
    log_event(get_logger("t"), "INFO", "x", "second")
    second_rec = _last_record(capsys)
    REQUEST_ID.reset(token)

    assert first_rec["request_id"] != second_rec["request_id"]
    assert REQUEST_ID.get() is None


def test_malformed_inbound_request_id_is_replaced():
    malformed = "not a valid id! " + ("x" * 200)
    resolved = resolve_request_id(malformed)

    assert resolved != malformed
    assert re.fullmatch(r"req_[0-9a-f]{32}", resolved)


def test_well_shaped_inbound_request_id_is_accepted():
    candidate = "trace-abc_123"
    assert resolve_request_id(candidate) == candidate


def test_missing_inbound_request_id_mints_fresh():
    resolved = resolve_request_id(None)
    assert re.fullmatch(r"req_[0-9a-f]{32}", resolved)


def test_body_and_response_fields_are_dropped_not_bounded(capsys):
    configure_logging(service="purp-api", environment="development")
    log_event(
        get_logger("t"),
        "INFO",
        "x",
        "m",
        body={"amount": 500, "secret": "purp_live_abc"},
        response={"raw": "sensitive payload"},
        job="collect",
    )
    rec = _last_record(capsys)

    assert "body" not in rec
    assert "response" not in rec
    assert rec["job"] == "collect"


def test_logging_failure_does_not_propagate(monkeypatch, capsys):
    configure_logging(service="purp-api", environment="development")
    import app.v1.observability.logging as logging_module

    def _broken_dumps(*args, **kwargs):
        raise TypeError("boom")

    monkeypatch.setattr(logging_module.json, "dumps", _broken_dumps)

    # Must not raise -- a broken formatter/serializer can never break the
    # caller's request or job loop.
    log_event(get_logger("t"), "INFO", "job.collect.completed", "ok", job="collect")


def test_overlong_exception_message_is_bounded(capsys):
    configure_logging(service="purp-api", environment="development")
    huge_message = "x" * 5000
    log_event(get_logger("t"), "ERROR", "job.collect.failed", huge_message, job="collect")
    rec = _last_record(capsys)

    assert len(rec["message"]) < 5000
    assert rec["message"].endswith("...[TRUNCATED]")


def test_response_header_and_log_request_id_match(capsys, client):
    """The server-minted `x-request-id` response header must equal the
    `request_id` stamped on every log line emitted while handling that same
    request -- otherwise a log line can never be correlated back to the
    response that produced it."""
    configure_logging(service="purp-api", environment="development")

    response = client.get("/__test_log_request_id_probe")
    rec = _probe_record(capsys)

    assert response.status_code == 200
    assert rec["request_id"] == response.headers["x-request-id"]

    # Per the existing hardened contract (see
    # test_request_ids_are_server_generated_and_unique), the server always
    # mints its own id and never honors an inbound `x-request-id` -- for the
    # response header or for log correlation. Header and log id still match.
    response = client.get(
        "/__test_log_request_id_probe", headers={"x-request-id": "attacker-supplied"}
    )
    rec = _probe_record(capsys)

    assert response.headers["x-request-id"] != "attacker-supplied"
    assert rec["request_id"] == response.headers["x-request-id"]


def test_canonical_fields_cannot_be_shadowed_by_caller_kwargs(capsys):
    """A caller-supplied context kwarg named after a canonical field (service,
    timestamp, request_id, environment -- `severity`/`event`/`message` are
    positional parameters of `log_event` itself, so they cannot be passed
    twice) must never win over the real canonical value -- otherwise a
    spoofed value could masquerade as the platform-stamped one in the
    exposed record."""
    configure_logging(service="purp-api", environment="development")
    token = REQUEST_ID.set("req_" + "a" * 32)
    try:
        log_event(
            get_logger("t"),
            "INFO",
            "job.collect.completed",
            "ok",
            service="evil",
            timestamp="fake",
            request_id="spoof",
            environment="attacker-env",
            job="collect",
        )
        rec = _last_record(capsys)
    finally:
        REQUEST_ID.reset(token)

    assert rec["service"] == "purp-api"
    assert rec["environment"] == "development"
    assert rec["request_id"] == "req_" + "a" * 32
    assert rec["severity"] == "INFO"
    assert rec["event"] == "job.collect.completed"
    assert rec["message"] == "ok"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", rec["timestamp"])
    assert rec["job"] == "collect"


def test_amount_shaped_fields_are_not_logged(capsys):
    configure_logging(service="purp-api", environment="development")
    log_event(
        get_logger("t"),
        "INFO",
        "x",
        "m",
        amount=500,
        investor_usd=1000,
        nav_value=42,
        notional_size=10,
        shares_count=3,
        balance_after=99,
        job="collect",
    )
    rec = _last_record(capsys)

    assert set(rec) & {
        "amount",
        "investor_usd",
        "nav_value",
        "notional_size",
        "shares_count",
        "balance_after",
    } == set()
    assert rec["job"] == "collect"
