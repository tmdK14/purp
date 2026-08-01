# Runbook: Platform-Wide Halt (Plan 3)

## Trigger
A platform-level incident (sustained authorization failure across independent
paths for 45s, mass reconciliation mismatch, signer integrity failure).

## Immediate containment
- The 45s fail-closed quorum (two independent paths, continuous 45s, monotonic,
  persisted, multi-source) trips FAIL_CLOSED; critical integrity incidents bypass
  the grace period.
- Emergency controller pauses new exposure platform-wide and begins bounded
  reduce-only flattening for affected agents where exposure is confirmed.
- Do NOT flatten merely because monitoring is unavailable; a single failing path
  or a monitoring outage does not trip the quorum.

## Recovery criteria
Independent health paths healthy; per-agent five-minute stability; security/
integrity incidents require manual recovery.

## Evidence
Health-quorum observations, halt incidents, emergency attempts (append-only).
