# Live-Trading Release Checklist (Plan 7, Phase 5)

The authoritative, **read-only** pre-release validation sequence for the
live-trading program. It contains **no real-money actions**: submission stays
globally disabled, and no keys/deposits/withdrawals/deploys are performed here.
NOT-READY is the expected verdict until the external, owner/ops launch gates are
satisfied out-of-band — this checklist validates only what is verifiable from the
repository and the running (non-submitting) service.

## 1. Deterministic release gate (must be READY)
Run the consolidated gate (blocking; exits non-zero on any FAIL):

```bash
cd apps/api && PYTHONPATH=. python scripts/production_ctl.py production-release-gate
```
Confirms: submission disabled · environment separation enforced · secret scan
clean · no-paper/no-mock clean · single migration head · launch-gate structure
sound (unique names, only PASS/FAIL/UNKNOWN, UNKNOWN never PASS). Also runs in
CI (`contracts.yml`). This must print `RESULT: READY`.

## 2. Launch readiness (informational; NOT-READY expected)
```bash
cd apps/api && PYTHONPATH=. python scripts/production_ctl.py production-launch-readiness
```
Reports PASS/FAIL/UNKNOWN across the full launch-gate set. UNKNOWN is never
counted as PASS. The DB-backed view is `GET /v1/admin/launch-readiness`; platform
aggregate is `GET /v1/admin/platform-risk`. NOT-READY is expected until the
external `blocked_required` gates (signer/KMS/emergency deployments, verified
contract registry, deposit functionality, credential registration, legal
compliance, platform launch gate) are satisfied by owner/ops action.

## 3. CI gates — all must be terminal SUCCESS
- **Backend contracts** — full backend suite on PG16 + `alembic check` (single
  head) + OpenAPI drift (`export_openapi.py --check`) + env-separation + secret
  scan + release gate + launch-readiness report + postgres/redis release gates.
- **agent-deployment-mode-pg16-matrix** and **v1-vault-mode-pg16-matrix** —
  migration round-trips on real PG16.
- **live-trading-security** — secret scan + no-paper + env-separation + advisory
  dependency audit.
- Frontend: `npm test`, `npm run lint`, `npm run build` (static export; `_headers`
  CSP check passes) — 0 failures.

## 4. Provenance (deploy-time, out of scope for this phase)
`apps/api/build_info.json` ships as a FAIL-CLOSED null placeholder; a real build
regenerates it via `scripts/make_build_attestation.py generate` and validates
with `--check`. Until then `build_provenance` reads UNKNOWN/FAIL by design.

## 5. Hard boundaries (never crossed by this checklist)
- Submission stays disabled (`live_submission_enabled=false`); no order is placed.
- No production secret is configured; no production wallet/Lighter key is created;
  ChangePubKey is not registered; no deposit/transfer/withdrawal occurs.
- No production deploy (`PURP_ENABLE_DEPLOY` does not exist; the deploy job is
  authored-not-executed).
- PR #14 remains a draft and is not merged.

## 6. Sign-off
Release is **NOT** authorized while: the release gate is not READY, any CI gate is
red, any `blocked_required` launch gate is unmet, or real-money execution would be
required. Enabling real-money execution is a separate, explicitly-approved phase
outside this program's scope.
