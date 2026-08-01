# Runbook: Emergency Exit Incomplete (Plan 3)

## Trigger
An agent is in EMERGENCY_EXIT_INCOMPLETE: exposure remains after emergency exits.

## Immediate containment
- The emergency controller retries bounded reduce-only LIMIT+IOC exits with
  deterministic slippage widening up to the user's approved maximum (never
  exceeded), reconciling before each attempt.
- It will NOT submit on stale pricing, while an order is UNKNOWN, or if the
  signer is unavailable — it stays incomplete and retries.

## Exposure verification
Per-attempt records include reconciled position before/after, order-book
timestamp, selected vs max slippage, filled/cancelled quantities.

## User communication
Notify: emergency exit started/incomplete, residual exposure, partial fills,
retry status, and that the user may close directly on Lighter.

## Recovery criteria
Venue confirms flat, OR the user closes directly. Then normal recovery gates apply.

## Escalation
If liquidity/venue conditions block closure within the ceiling indefinitely,
surface the residual-exposure incident; the ceiling is user-approved and is not
exceeded.
