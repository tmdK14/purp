# Plan 4 — Safe Defaults & Rollback

## Safe defaults (all fail-closed; the shipped state)
- **Deposits disabled** — the verified-contract registry has no `VERIFIED`
  entry in production, so `create_deposit_intent` fails closed
  (`RegistryUnverified`). Testnet stays disabled until UNRESOLVED-A is resolved.
- **Withdrawals unavailable** — withdrawal readiness requires every condition;
  the trading signer can never sign a withdrawal (Plan 3 closed union).
- **Creation-fee charging disabled** — no fee is charged without an explicit
  user-signed payment flow; settling never activates a signer policy.
- **Fee collection disabled** — no approved mechanism; every obligation is
  `ACCRUED_UNPAID`; collection-safety only defers/blocks, never transfers.
- **Eligibility not approved** — `PRODUCTION_ELIGIBILITY_PROVIDER` /
  `PRODUCTION_WALLET_SCREENING_PROVIDER` return `PROVIDER_UNAVAILABLE`; no
  decision on record ⇒ `UNKNOWN` (fail closed).
- **Email/push readiness false** — production notification-readiness defaults
  remain the fail-closed Plan 3 stubs until a real, validated record exists.
- **Mainnet activation unavailable** — production consumer activation stays
  disabled; all Plan 3 BLOCKED_REQUIRED external gates remain enforced.

## Rollback by scenario
| Scenario | Rollback behavior |
|---|---|
| **Database revision** | `alembic downgrade live04sigemg01` drops the Plan 4 tables; append-only rows are retained for audit while enabled. Tested up/down/re-up on SQLite. PostgreSQL up/down/re-up is a BLOCKED_REQUIRED external gate. |
| **Partially confirmed deposit** | Remains in its lifecycle state; the reconciler resolves it or routes to `MANUAL_REVIEW`. No risk authority was granted (deposit never alters risk). |
| **Chain reorganization** | A confirmed/settled deposit whose tx disappears past finality → `REORGED`; the collateral effect is reversed by a compensating `DepositReconciliation`/ledger entry (history never edited). |
| **Failed Lighter crediting** | `LIGHTER_PENDING` → `MANUAL_REVIEW`; never marked `SETTLED`. A Lighter increase without a matching intent → `EXTERNAL_FUNDING` incident. |
| **Partial agent provisioning** | Creation-fee saga disables partial resources; signer policy stays disabled; idempotent retry never double-charges. |
| **Paid creation fee, failure after** | Automatic refund only if the approved payment path supports it; otherwise an immutable `REFUND_OWED` obligation + alert. An unpaid obligation is never described as refunded. |
| **Incorrect fee event** | A compensating `FeeCorrection`; settled `FeeEvent`/ledger rows are never mutated or deleted (immutability guard). |
| **Failed collection** | Obligation stays `ACCRUED_UNPAID`; a `FeeCollectionAttempt` records the deferral/block reason; retry only via the future approved mechanism. |
| **Provider outage** | Eligibility/screening fail closed (`PROVIDER_UNAVAILABLE`); activation blocked; no flatten solely due to outage. |
| **Notification outage** | Dispatcher records `FAILED`/`RETRYABLE` attempts with sanitized errors and swallows the failure; emergency handling, reconciliation, revocation, and incident persistence continue unaffected. |

## Non-bypass
No configuration or frontend flag may enable deposits, withdrawals, fee
collection, mainnet activation, or mark any Plan 3/Plan 4 external gate satisfied.
Enabling any of these requires the recorded external evidence.
