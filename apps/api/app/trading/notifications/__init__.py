"""Email/push verification and incident-notification service (Plan 4).

This package owns the *application* logic on top of the append-only persistence
models in :mod:`app.trading.models.notifications`:

* :mod:`email_verification` — single-use, hashed-token email verification with
  expiry, replay protection, attempt rate-limiting, and bounce/revoke handling.
* :mod:`push_verification` — device push-subscription registration, test, and
  revocation with multi-device readiness.
* :mod:`dispatcher` — the incident notification dispatcher: deduplicated by the
  material key, append-only sanitized delivery attempts, and a fail-safe
  emergency path that never lets a provider failure propagate.
* :mod:`webhook` — provider-agnostic inbound webhook verification (signature,
  freshness, replay, idempotency, event-type allowlist).
* :mod:`providers` — the provider Protocols, fail-closed production defaults,
  and deterministic test-only fixtures.
"""
from __future__ import annotations
