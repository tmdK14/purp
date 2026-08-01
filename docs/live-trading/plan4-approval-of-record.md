# Plan 4 — Approval of Record

**Status:** Plan 4 is **approved as service-layer code-complete and locally
verified**. This document is the decision of record; it is documentation-only and
adds no executable behavior.

## 1. Approved Plan 4 head
- Branch: `live-trading/plan-4`
- Approved head commit: **`03635b591a5ce34c802c56517997bbe4590ee2b0`** (`03635b5`).

Any change after this commit is outside the approved Plan 4 scope.

## 2. Alembic head
- **`live05fundfee01`** (single head; `down_revision = live04sigemg01`), tested
  up/down/re-up on SQLite. PostgreSQL up/down/re-up remains BLOCKED_REQUIRED.

## 3. Full-suite result
- **Clean full backend suite: `2483 passed, 2 skipped, 2 failed`, no errors**
  (+112 tests over the 2371 baseline).
- The two failures are the accepted pre-existing baseline failures, unrelated to
  Plan 4:
  - `app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`
  - `app/tests/test_v1_public_subresources.py::test_performance_series_never_interpolates`

## 4. Completion-status distinctions (decisions of record)
- **Service-layer complete** — funding, accounting, eligibility, notification,
  and readiness domain services are implemented and unit-tested; the Plan 4
  database schema and migration are implemented.
- **API exposure incomplete** — HTTP API routers for the Plan 4 services are
  **not** implemented; the OpenAPI snapshot is unchanged.
- **Frontend exposure incomplete** — consumer frontend contracts are **not**
  implemented.
- **External verification blocked** — no real Robinhood Chain USDG deposit was
  executed; no real Lighter collateral credit was verified; no real eligibility/
  screening/email/push provider is connected; no performance-fee collection
  mechanism is approved or implemented.

## 5. Remaining BLOCKED_REQUIRED gates
All Plan 3 gates remain in force (see
[plan3-approval-of-record.md](plan3-approval-of-record.md)), plus the Plan 4
external gates:

| Gate | State |
|---|---|
| GCP signer / emergency-controller / emergency-gateway deployment | BLOCKED_REQUIRED |
| Cloud KMS testnet key provisioning | BLOCKED_REQUIRED |
| RH Lighter testnet signing-domain verification | BLOCKED_REQUIRED |
| Protected LIMIT+IOC testnet order / reduce-only exit / cancel + cancel-all | BLOCKED_REQUIRED |
| Signer restart verification | BLOCKED_REQUIRED |
| Credential registration / replacement verification | BLOCKED_REQUIRED |
| PostgreSQL upgrade / downgrade / re-upgrade | BLOCKED_REQUIRED |
| Testnet-deposit boundary resolution (chain 46630 vs layer1 123456; testnet USDG has no bytecode on 46630) | BLOCKED_REQUIRED |
| Verified funding-contract registry entry (mainnet + testnet) | BLOCKED_REQUIRED |
| Real RH testnet USDG deposit + Lighter collateral credit | BLOCKED_REQUIRED |
| Reorg / finality assumption verification | BLOCKED_REQUIRED |
| Provider webhook verification; real email delivery; real push delivery; wallet screening | BLOCKED_REQUIRED |
| Performance-fee collection mechanism (after its architecture is approved) | BLOCKED_REQUIRED |

## 6. Non-bypass rule
**No frontend affordance and no configuration flag can satisfy any external
gate.** A gate is satisfied only by executed evidence recorded in the isolated
deployed / verified environment. Production consumer activation remains
unavailable.

## 7. Performance-fee collection
**No performance-fee obligation has been collected.** There is no approved
collection mechanism; every obligation remains `ACCRUED_UNPAID`. The 20 USDG
creation fee is separate and, when charged, uses an explicit user-signed payment
flow; settling it never activates a signer policy.
