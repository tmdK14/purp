"""Unit tests for the fail-closed signer custody-status client.

No network: every case injects a fake ``transport``. The client must pass ONLY
the sanitized custody fields through, mark an older signer "unavailable", and
fail CLOSED (reachable False / "unreachable") on any transport error, non-200,
or bad JSON -- never leaking a forbidden field name or value.
"""
from __future__ import annotations

import httpx

from app.onboarding.signer_custody import fetch_signer_custody_status

# Field names that must NEVER appear in the returned view.
_FORBIDDEN = {"wrapped_dek", "secret", "private"}

_ALL_CUSTODY_FIELDS = (
    "durable_enabled",
    "volume_present",
    "kek_present",
    "encrypted_key_present",
    "format_version",
    "storage_backend",
    "kek_id",
)


def _custody_block() -> dict:
    return {
        "storage_backend": "volume",
        "format_version": 2,
        "volume_present": True,
        "kek_present": True,
        "kek_id": "kek-abc",
        "encrypted_key_present": True,
        "durable_enabled": True,
        "key_fingerprints": ["fp1", "fp2"],
    }


class _FakeResponse:
    def __init__(self, *, status_code: int, json_data=None, json_error: Exception | None = None):
        self.status_code = status_code
        self._json_data = json_data
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._json_data


def test_success_passes_sanitized_fields_through():
    readiness = {"custody": _custody_block(), "status": "ok"}

    def transport(url, timeout):
        assert url == "https://signer.example/readiness"
        return readiness

    out = fetch_signer_custody_status(
        signer_base_url="https://signer.example/", transport=transport
    )

    assert out["reachable"] is True
    assert out["custody_health"] == "healthy"
    assert out["durable_enabled"] is True
    assert out["volume_present"] is True
    assert out["kek_present"] is True
    assert out["encrypted_key_present"] is True
    assert out["format_version"] == 2
    assert out["storage_backend"] == "volume"
    assert out["kek_id"] == "kek-abc"
    assert out["key_fingerprints"] == ["fp1", "fp2"]
    assert not (set(out) & _FORBIDDEN)


def test_missing_custody_block_is_unavailable():
    def transport(url, timeout):
        return {"status": "ok"}

    out = fetch_signer_custody_status(signer_base_url="https://s", transport=transport)

    assert out["reachable"] is True
    assert out["custody_health"] == "unavailable"
    assert out["kek_id"] is None
    assert all(out[field] is None for field in _ALL_CUSTODY_FIELDS)
    assert out["key_fingerprints"] == []


def test_missing_key_fingerprints_defaults_to_empty_list():
    block = _custody_block()
    del block["key_fingerprints"]

    def transport(url, timeout):
        return {"custody": block}

    out = fetch_signer_custody_status(signer_base_url="https://s", transport=transport)

    assert out["custody_health"] == "healthy"
    assert out["key_fingerprints"] == []


def _assert_unreachable(out: dict):
    assert out["reachable"] is False
    assert out["custody_health"] == "unreachable"
    assert all(out[field] is None for field in _ALL_CUSTODY_FIELDS)
    assert out["key_fingerprints"] == []
    assert not (set(out) & _FORBIDDEN)


def test_transport_raises_fails_closed():
    def transport(url, timeout):
        raise httpx.ConnectError("boom")

    out = fetch_signer_custody_status(signer_base_url="https://s", transport=transport)
    _assert_unreachable(out)


def test_transport_timeout_fails_closed():
    def transport(url, timeout):
        raise httpx.ReadTimeout("slow")

    out = fetch_signer_custody_status(signer_base_url="https://s", transport=transport)
    _assert_unreachable(out)


def test_non_200_response_fails_closed():
    def transport(url, timeout):
        return _FakeResponse(status_code=503, json_data={"custody": _custody_block()})

    out = fetch_signer_custody_status(signer_base_url="https://s", transport=transport)
    _assert_unreachable(out)


def test_bad_json_fails_closed():
    def transport(url, timeout):
        return _FakeResponse(status_code=200, json_error=ValueError("bad json"))

    out = fetch_signer_custody_status(signer_base_url="https://s", transport=transport)
    _assert_unreachable(out)


def test_non_dict_readiness_fails_closed():
    def transport(url, timeout):
        return ["not", "a", "dict"]

    out = fetch_signer_custody_status(signer_base_url="https://s", transport=transport)
    _assert_unreachable(out)


def test_forbidden_fields_and_values_are_never_passed_through():
    block = _custody_block()
    block.update(
        {
            "wrapped_dek": "WRAPPED_DEK_VALUE",
            "secret": "SECRET_VALUE",
            "private": "PRIVATE_VALUE",
            "kek": "RAW_KEK_VALUE",
            "ciphertext": "CIPHERTEXT_VALUE",
        }
    )

    def transport(url, timeout):
        return {"custody": block}

    out = fetch_signer_custody_status(signer_base_url="https://s", transport=transport)

    # No forbidden key names leak.
    for name in ("wrapped_dek", "secret", "private", "kek", "ciphertext"):
        assert name not in out
    # No forbidden VALUES leak either.
    scalar_values = [v for v in out.values() if not isinstance(v, list)]
    for forbidden_value in (
        "WRAPPED_DEK_VALUE",
        "SECRET_VALUE",
        "PRIVATE_VALUE",
        "RAW_KEK_VALUE",
        "CIPHERTEXT_VALUE",
    ):
        assert forbidden_value not in scalar_values
    # The healthy, sanitized fields still come through.
    assert out["custody_health"] == "healthy"
    assert out["kek_id"] == "kek-abc"
