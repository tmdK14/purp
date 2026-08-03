# Plan 6A Stack 0 — CI baseline & failure classification

## Purpose

Establish that `main` is a trustworthy green CI baseline, and classify every
failing check on PR #11 (`live-trading/plan-6a`) as either a pre-existing
main-baseline defect (which Stack 0 would have to fix) or a Plan-6A-introduced /
Plan-6A-regression issue (which is deferred to the later stack that ports the
corresponding code).

## Baseline: `main`

- Current `main` SHA: `4726f66670e31498b9ffe35c92240c4d1486b18f`.
- `main`'s CI workflow is `.github/workflows/contracts.yml` ("Backend
  contracts"), with jobs `verify` and `deploy`. (The `deploy` job is authored
  but never executed — its `if` guard is always false — so `verify` is the
  effective gate.)
- The last 3 runs of "Backend contracts" on `main` were **SUCCESS** — a green
  baseline.
- `main` defines exactly one workflow; the Plan-6A verification workflow
  (`plan6a-verify.yml`) does **not** exist on `main`.

## Baseline: fresh clean-checkout Plan 6A backend suite

A clean checkout of the Plan 6A tip was run to characterize the backend suite
independently of the branch's CI wiring.

- Tested SHA: `efee776896cf1a32c06e2f4f685ab6b2a2e53054`
- Command (run in `apps/api`): `python -m pytest app/tests -q`
- Result: **`2745 passed, 3 skipped, 40 warnings in 1491.49s`**, exit code `0`.
- Log SHA-256: `e5c8a713eae74a23ee956bcc2245ce59eff7fb88ceeac0897a5c804ed5ec2425`

The default backend suite (`app/tests`) is green on Plan 6A. The failing CI
checks below come from the additional, Plan-6A-only `plan6a-verify.yml` jobs and
from an external frontend build integration — not from the default backend
suite.

## Failure classification (PR #11 checks)

| Check | Source (workflow / integration) | On main | On Plan 6A | Classification | Where the fix belongs |
|---|---|---|---|---|---|
| **guard** | `.github/workflows/plan6a-verify.yml` (workflow does not exist on main) | N/A (workflow absent) | FAIL | Unavailable on main / Plan-6A-introduced | The corrected no-deploy guard script added in **this Stack 0** (`scripts/ci/check_no_deploy_commands.py`); wiring it into the workflow belongs in the CI stack that ports `plan6a-verify.yml`. |
| **backend-postgres** | `plan6a-verify.yml` (workflow absent on main) | PASS (setting exists) | FAIL (`AttributeError`) | Passes on main, fails on Plan 6A — **Plan-6A regression** | The later stack that lands the config change (update `postgres_release_gate.py` to the then-current settings). **Do NOT fix in Stack 0** — the setting is present on `main`. |
| **terraform** | `plan6a-verify.yml` + `infra/**` (both absent on main) | N/A (absent) | FAIL (tflint: missing provider version constraint) | Unavailable on main / Plan-6A-introduced | The infra stack (or drop `infra/**` entirely). |
| **frontend / Cloudflare Pages** | External Cloudflare Pages build integration building `apps/app` from the branch | PASS (production builds green) | FAIL (`Module not found: clsx` / `tailwind-merge` + offline Google-font fetch) | Passes on main, fails on Plan 6A — branch build/integration drift | The frontend stack. |

### Notes per row (verified against the code)

- **guard** — The `guard` job's step greps its own workflow file
  (`.github/workflows/plan6a-verify.yml`) for prohibited mutating commands using
  the pattern `... |railway +up`. Because the grep command line containing that
  pattern lives *inside* the very file being scanned, `grep -REn` matches its
  own pattern line and the step exits `1`. This is a **self-match bug** in the
  guard, not evidence of an actual prohibited command. Stack 0 supplies a
  corrected, testable guard as a standalone script
  (`scripts/ci/check_no_deploy_commands.py`) that does not self-match.

- **backend-postgres** — Fails with
  `AttributeError: 'Settings' object has no attribute 'paper_deposits_enabled'`
  raised from `app/tests/postgres_release_gate.py` (which reads/writes
  `app_settings.paper_deposits_enabled` at lines 645–646 and restores it at
  733). On `main` the setting **exists** (`apps/api/app/config.py`:
  `paper_deposits_enabled: bool = False`, line 359) and the gate passes. Plan 6A
  **removed** the setting from `config.py` but left the gate referencing it —
  hence a regression that surfaces only on the branch. The fix belongs in the
  stack that lands the config removal, not in Stack 0 (where the setting is
  still present on `main`).

- **terraform** — `tflint` reports a "missing provider version constraint".
  Both the `plan6a-verify.yml` workflow and the `infra/**` tree it validates are
  absent from `main`, so this is entirely Plan-6A-introduced. It is fixed in the
  infra stack (or by dropping `infra/**`).

- **frontend / Cloudflare Pages** — The external Cloudflare Pages integration
  building `apps/app` from the branch fails with
  `Module not found: clsx` / `tailwind-merge` plus an offline Google-font fetch.
  On `main`, `apps/app/package.json` declares both dependencies (`clsx ^2.1.1`,
  `tailwind-merge ^3.6.0`) and production builds are green.
  Verification note: `apps/app/package.json` **and** `apps/app/package-lock.json`
  on the Plan 6A tip also declare `clsx ^2.1.1` and `tailwind-merge ^3.6.0`
  identically to `main`; the observed `Module not found` is therefore a
  Cloudflare Pages build-environment / integration failure on the branch (build
  context, install step, or offline network access to fonts), not a missing
  source-level dependency declaration. Either way the failure is
  branch-specific — `main` builds green — and the fix belongs in the frontend
  stack.

## Conclusion

`main` is a trustworthy green CI baseline. **None** of the PR #11 failures are
main-baseline defects: each failing check is either produced by a Plan-6A-only
workflow/integration that does not exist on `main`, or is a Plan-6A regression
against a definition that still passes on `main`.

Stack 0 therefore adds only:

1. A corrected, reusable no-deploy guard script + tests
   (`scripts/ci/check_no_deploy_commands.py`).
2. A reproducible migration-integration harness.
3. This CI baseline & failure classification.
4. The identity-model ADR (`docs/adr/0001-privy-identity-models.md`).

The Plan-6A-specific CI corrections (the PostgreSQL gate for the removed
setting, the frontend dependency/build drift, and terraform/infra) are deferred
to the stacks that introduce the corresponding code, and are enumerated below as
"Stack 1+ blockers".

## Stack 1+ deferred fixes

- **PostgreSQL release gate vs. removed setting** — update
  `apps/api/app/tests/postgres_release_gate.py` (references
  `paper_deposits_enabled` at lines 645–646, 733) to the current settings in the
  stack that removes `paper_deposits_enabled` from `apps/api/app/config.py`.
- **Frontend dependency / build drift** — resolve the Cloudflare Pages
  `Module not found: clsx` / `tailwind-merge` + offline-font build failure for
  `apps/app` (touches `apps/app/package.json` / `apps/app/package-lock.json` and
  the Cloudflare Pages build configuration) in the frontend stack.
- **Terraform provider version constraint** — satisfy `tflint`
  ("missing provider version constraint") in `infra/**` (provider blocks under
  `infra/envs/*` and shared modules) in the infra stack, or drop `infra/**`.
- **`plan6a-verify.yml` guard wiring** — port `.github/workflows/plan6a-verify.yml`
  and wire its `guard` job to call the corrected
  `scripts/ci/check_no_deploy_commands.py` (replacing the self-matching inline
  grep) in the CI stack that ports that workflow.
