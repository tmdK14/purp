"""Sensitive-field-name redaction (Plan 2 cleanup).

Proves the strengthened field-name matching redacts the required tokens
anywhere in a key, while value-pattern redaction is preserved.
"""
from __future__ import annotations

import pytest

from app.v1.redaction import redact_secrets

_REDACTED_MARKERS = ("[REDACTED]", "***", "REDACTED")


def _is_redacted(value: object) -> bool:
    return isinstance(value, str) and any(m in value for m in _REDACTED_MARKERS)


@pytest.mark.parametrize(
    "field",
    [
        "private_key", "privateKey", "api_key", "apiKey", "x_api_key_2",
        "secret", "mnemonic", "seed", "seed_phrase", "signing_key",
        "signingKey", "bearer", "authorization", "access_token",
    ],
)
def test_sensitive_field_names_are_redacted_anywhere(field: str) -> None:
    out = redact_secrets({field: "super-sensitive-value"})
    assert _is_redacted(out[field]), f"{field} was not redacted: {out[field]!r}"


def test_benign_fields_are_preserved() -> None:
    out = redact_secrets({"note": "keep", "market": "ETH", "size": "0.5"})
    assert out == {"note": "keep", "market": "ETH", "size": "0.5"}


def test_value_pattern_redaction_is_preserved() -> None:
    # A bearer token in a VALUE (not a sensitive key name) is still redacted by
    # the value-pattern layer.
    out = redact_secrets({"detail": "Authorization: Bearer abcdef1234567890"})
    assert not out["detail"].endswith("abcdef1234567890")
