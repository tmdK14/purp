"""Plan 6A.1 Group 3 — log-redaction red-green against the REAL logging path.

Exercises `app.v1.observability.logging.log_event` end-to-end (the production
emitter used by the API + worker), capturing the JSON it writes, and asserts the
Plan 6 never-log set is removed/irreversibly masked while normal operational
fields survive. This drives the real path, not a standalone helper.
"""
from __future__ import annotations

import io
import logging

import pytest

from app.v1.observability.logging import get_logger, log_event

# Distinctive sentinels so a leak is unambiguous in the emitted JSON.
SENTINELS = {
    "private_key": "SENTINEL_VSK_0xabc123deadbeefraw",
    "dek": "SENTINEL_DEK_rawdatakeymaterial",
    "kek": "SENTINEL_KEK_kmskeyencryptionkey",
    "data_encryption_key": "SENTINEL_DATAENCKEY_material",
    "session_token": "SENTINEL_SESSION_tokvalue123",
    "authorization": "Bearer SENTINEL_AUTHHEADER_xyz",
    "signature": "SENTINEL_SIGNATURE_deadbeefsig",
    "signed_tx": "SENTINEL_SIGNEDTX_payloadblob",
    "tx_info": "SENTINEL_TXINFO_signedblob",
    "calldata": "SENTINEL_CALLDATA_0xfeed",
    "eligibility_evidence": "SENTINEL_ELIGIBILITY_ssn999",
    "sanctions_match": "SENTINEL_SANCTIONS_matchdetail",
    "webhook_secret": "SENTINEL_WEBHOOK_secretval",
    "database_url": "postgresql://dbuser:SENTINEL_DBPASSWORD@db.internal:5432/purp",
}


@pytest.fixture()
def capture():
    """Attach a StringIO handler to the real logger and return the buffer."""
    logger = get_logger("plan6a.redaction.test")
    logger.setLevel(logging.DEBUG)
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        yield logger, buf
    finally:
        logger.removeHandler(handler)


def test_never_log_set_is_redacted_through_real_log_event(capture):
    logger, buf = capture
    log_event(logger, "INFO", "signer.sign", "signed an order", **SENTINELS)
    emitted = buf.getvalue()

    # The record must still be a usable line (event/message survive).
    assert "signer.sign" in emitted
    assert "signed an order" in emitted

    # No sentinel secret value may appear anywhere in the emitted JSON.
    leaks = sorted(name for name, value in SENTINELS.items() if _raw_value(value) in emitted)
    assert leaks == [], f"secret values leaked through log_event for fields: {leaks}\n{emitted}"


def test_normal_operational_fields_survive(capture):
    logger, buf = capture
    log_event(
        logger, "INFO", "order.reconciled", "ok",
        request_id_hint="req-123", endpoint_group="live", result="SETTLED",
        error_code=None, job="reconcile", agent_id=42,
    )
    emitted = buf.getvalue()
    assert "order.reconciled" in emitted
    assert "SETTLED" in emitted
    assert "reconcile" in emitted
    assert "42" in emitted  # agent_id is an operational correlation field, not a secret


def _raw_value(value: str) -> str:
    """The distinctive part of a sentinel (drop a leading 'Bearer '/scheme)."""
    if value.startswith("Bearer "):
        return value.split(" ", 1)[1]
    if "://" in value and "@" in value:
        # the DB password sentinel
        return "SENTINEL_DBPASSWORD"
    return value
