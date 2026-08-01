# Runbook: Signer Outage (Plan 3)

## Trigger
The isolated signer is unreachable or failing health checks (mTLS timeouts,
KMS unwrap failures, or the signer service down).

## Immediate containment
- New signing is already impossible (the signer is the only signer). No
  fallback signer exists and none may be created — do NOT sign anywhere else.
- The emergency controller marks affected agents' exits BLOCKED (it never
  bypasses signing) and remains EMERGENCY_EXIT_INCOMPLETE, scheduling retries.

## Exposure verification
- Read authoritative positions/orders via Lighter read APIs (no signing needed).
- Do NOT guess exposure; if the DB or reads are also unavailable, fail closed.

## Recovery criteria
- Signer health restored (KMS reachable, mTLS healthy, no key at rest).
- Reconciliation clean; then the emergency loop resumes bounded reduce-only
  exits, and normal recovery requires five continuous healthy minutes.

## Evidence to preserve
- Health-quorum observations, halt incidents, emergency-exit attempts, signer
  request/decision records (all append-only).

## Post-incident review
- Confirm no signed tx or key material left the boundary; confirm no signing
  occurred during the outage.
