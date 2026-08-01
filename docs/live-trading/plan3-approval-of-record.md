# Plan 3 — Approval of Record

**Status:** Plan 3 is **approved as code-complete and locally verified**.
This document is the decision of record. It is documentation-only and adds no
executable behavior.

## Approved Plan 3 head

- Branch: `live-trading/plan-3`
- Approved head commit: **`0823549d503826a3b979b683e1095d4e4f4090cd`**
  (`0823549` — "plan3: fix security-review findings (container entrypoints + gateway hardening)")

Any change after this commit is outside the approved Plan 3 scope.

## What is complete

- Signer, emergency-controller, and emergency-gateway **code** is complete.
- Their **deployment configurations** are complete
  (Confidential-VM / Cloud KMS / VPC-SC / internal-LB+mTLS / IAP config,
  Dockerfiles, `services/signer/db_roles.sql`, and the runbooks).

## What has explicitly NOT happened (decisions of record)

- The three services have **not** been deployed to GCP.
- **No** real Cloud KMS key was provisioned.
- **No** real Lighter testnet credential was provisioned.
- **No** signed Robinhood Chain (RH) Lighter testnet transaction was executed.
- **PostgreSQL** migration verification remains unexecuted (only SQLite
  upgrade/downgrade/re-upgrade was run locally).

**Therefore the live signer is NOT yet operational.** It must not be described,
in code, docs, UI, or reporting, as deployed or production-ready.

## External gates — BLOCKED_REQUIRED

The following gates are **BLOCKED_REQUIRED**: each must be executed and its
evidence recorded in the isolated deployed environment before any live
signing-dependent behavior is enabled. None of these has been executed.

| # | Gate | State |
|---|------|-------|
| 1 | GCP signer deployment | BLOCKED_REQUIRED |
| 2 | GCP emergency-controller deployment | BLOCKED_REQUIRED |
| 3 | GCP emergency-gateway deployment | BLOCKED_REQUIRED |
| 4 | Cloud KMS testnet key provisioning | BLOCKED_REQUIRED |
| 5 | RH Lighter testnet signing-domain verification | BLOCKED_REQUIRED |
| 6 | Protected LIMIT+IOC testnet order | BLOCKED_REQUIRED |
| 7 | Reduce-only testnet exit | BLOCKED_REQUIRED |
| 8 | Cancellation and cancel-all verification | BLOCKED_REQUIRED |
| 9 | Signer restart verification | BLOCKED_REQUIRED |
| 10 | Credential registration / replacement verification | BLOCKED_REQUIRED |
| 11 | PostgreSQL upgrade / downgrade / re-upgrade | BLOCKED_REQUIRED |

## Non-bypass rule

**None of the gates above may be bypassed by configuration or frontend flags.**
There is no environment variable, feature flag, config toggle, admin control, or
frontend affordance that may mark any of these gates satisfied. A gate is
satisfied only by executed evidence recorded in the isolated deployed
environment.

## Consumer activation

**Production consumer activation remains unavailable.** No production consumer
onboarding or agent activation path is enabled at the close of Plan 3.

## Accepted pre-existing baseline failures

The two documented pre-existing backend failures remain **accepted** and are
unrelated to Plan 3:

- `app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`
- `app/tests/test_v1_public_subresources.py::test_performance_series_never_interpolates`

(See [plan3-baseline.md](plan3-baseline.md).)
