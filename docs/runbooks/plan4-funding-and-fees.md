# Runbook — Plan 4 Funding & Fees Operations

Operational procedures for the Plan 4 funding, fee, eligibility, and
notification subsystems. All monetary values are Decimal; chain amounts are
exact base units (USDG = 6 decimals).

## Deposit stuck (not reaching SETTLED)
1. Read the `live_deposit_intents` row and its `state`.
2. Check `live_chain_transactions` for the tx hash: confirmations, `success`,
   `finality_satisfied`, `reorged`.
3. Check `live_deposit_reconciliations` for the first unmet settlement condition
   (`reconciliation_ref` encodes it). Only a full twelve-condition match settles.
4. If chain-confirmed but Lighter not credited past the expected latency →
   escalate as `LIGHTER_PENDING`; do NOT mark settled. Route to `MANUAL_REVIEW`
   if inputs are inconsistent.
5. Never edit the intent's pinned amount/addresses (immutable).

## Deposit reorg
1. If a settled/confirmed tx disappears past the finality depth, set the intent
   `REORGED`.
2. Write a compensating `DepositReconciliation` reversing the collateral effect;
   never edit prior rows.
3. Notify (incident dispatcher) and reconcile the Lighter collateral.

## Creation-fee refund owed
1. A failure after payment writes a `live_refund_obligations` row
   (`status='REFUND_OWED'`) — this is an obligation, NOT a completed refund.
2. Confirm partial resources were disabled and the signer policy stayed disabled.
3. Issue the refund only through the approved payment path; then set status
   `REFUNDED` with the refund tx hash. Retry is idempotent (never double-charge).

## Fee collection blocked / deferred
1. Fees are always `ACCRUED_UNPAID` in Plan 4 (no approved mechanism). A
   `live_fee_collection_attempts` row records the outcome:
   `DEFERRED_NO_MECHANISM` (expected), `DEFERRED_UNSAFE` (margin), or `BLOCKED`
   (UNKNOWN order / dirty reconciliation / emergency active / disputed).
2. Never attempt manual collateral transfer and never use the trading signer.
3. Resolve the blocking condition (reconcile, clear UNKNOWN, finish emergency),
   then re-evaluate; collection remains disabled until a mechanism is approved
   (see plan4-fee-collection-decision-report.md).

## Eligibility / screening provider outage
1. Outage → `PROVIDER_UNAVAILABLE`; activation, reactivation, and additional-risk
   are blocked (fail closed). Do NOT flatten solely because a provider is down.
2. Restore the provider; a fresh `APPROVED` decision clears the block.
3. Sanctions/legal/venue rejection requires manual review + manual recovery;
   flatten only if an explicit reason-linked policy rule plus authoritative
   exposure and safe venue data are confirmed.

## Notification outage
1. Delivery failures are recorded as `FAILED`/`RETRYABLE` in
   `live_notification_delivery_attempts` with sanitized errors.
2. Emergency handling is never blocked by notification failure.
3. Notifications are deduplicated by
   `incident_id|event_type|material_state_version|channel` — do not manually
   resend; a new material state version produces a new notification.

## Withdrawal readiness
1. `live_withdrawal_readiness_checks` records each typed condition (code,
   current, required, evidence). Withdrawal is prepared only when every
   condition is met.
2. An unresolved fee obligation defaults to `MANUAL_REVIEW` (fail-safe) — do not
   silently seize or silently release; escalate per the versioned policy flag.
3. The withdrawal is user-authorized and user-signed to the account's own L1
   address; the trading signer never signs it.
