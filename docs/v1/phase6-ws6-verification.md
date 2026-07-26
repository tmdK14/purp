# Phase 6 WS6 — Smoke, Docs & Staging Seed: Verification Evidence

- **Date:** 2026-07-26
- **Scope:** LOCAL BUILD + VERIFY, NO DEPLOY. Evidence categories: IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED. Everything runs against a loopback FastAPI on SQLite; staging execution is UNVERIFIED. No push/merge/tag/publish; no live/real-money.
- **Base heads:** backend `bef947c` (WS5). Frontend/agent-kit untouched by WS6.
- **Spec:** `docs/superpowers/specs/2026-07-26-phase6-ws6-smoke-docs-seed-design.md`.

## Required honest evidence sentence
**"The 19-check launch smoke test and the 10-agent demo seeder run green locally against a loopback FastAPI on SQLite; the 18-document set (incl. a clean-env quickstart) is authored and indexed. This is LOCALLY EXECUTED on the local stack only — it does not prove any staging/production environment, and `docs.purp.win` is not deployed (UNVERIFIED)."**

## Deliverables & evidence

| # | Deliverable | Category |
|---|---|---|
| 1 | `scripts/smoke_launch.py` — `run_smoke(base_url=None) -> SmokeReport`; safe env (SQLite temp DB, Redis/worker/collectors/execution OFF, test pepper, test metrics token + admin address), `alembic upgrade head`, seeds a public paper agent + runtime credential, drives the app **in-process** (httpx ASGI transport, no socket/port), runs the **19 checks** below, never prints the credential. **19/19 PASS** (directly observed). | LOCALLY EXECUTED |
| 1 | `apps/api/app/tests/test_smoke_launch_gate.py` — runs the smoke script as an **isolated subprocess** (so its global env/engine reconfiguration cannot contaminate the suite) and asserts exit 0, all 19 `[PASS]`, and credential redaction. **3 passed**; contamination-free co-run verified (44 passed alongside DB-heavy tests). | LOCALLY EXECUTED |
| 2 | `scripts/seed_demo.py` — `seed_demo(session) -> SeedSummary`; **idempotent** (get-or-update by stable `demo-` slugs), 10 clearly-labeled paper agents, upserts `VaultMarketplaceMetrics`. Verified: run1 `created 10/updated 0`, run2 `created 0/updated 10`; all 10 variety traits present; 10 public agents. | LOCALLY EXECUTED |
| 3 | Documentation set (18 documents) — 5 NEW (`quickstart.md`, `authentication.md`, `agent-lifecycle.md`, `error-codes.md`, `sdk-guide.md`) + 13 REUSED existing `docs/v1/*`; `docs/v1/README.md` index (18 rows, 5 marked new); `mkdocs.yml` site scaffold (nav over the 18; parses; AUTHORED, NOT DEPLOYED). | IMPLEMENTED / DOCUMENTED |

## The 19 smoke checks (all PASS)
1 `/health` ok · 2 `/health/venues` · 3 served OpenAPI byte-matches committed `openapi/openapi.json` (189 paths) · 4 agent readable (`/v1/public/agents/{id}`) · 5 activated version listed · 6 deployment paper/running/version-bound · 7 deployment-bound runtime credential (canonical scopes) · 8 `/v1/runtime/capabilities` (execution disabled) · 9 `/v1/runtime/context` · 10 `/v1/runtime/heartbeat` · 11 paper trade-intent → structured intent, `execution_enabled=false`, **no fill** · 12 idempotency replay → `409 IDEMPOTENCY_REPLAY`, same resource (no double effect) · 13 read intent back (no order) · 14 marketplace `/v1/explore/agents` returns the seeded public agent · 15 `/metrics` with token → 200, without → 401 · 16 runtime credential → admin endpoint → 401 (no escalation) · 17 runtime credential → key-revoke admin route → 401 (forbidden) · 18 `restricted_live_enabled`/`public_live_enabled` both False · 19 credential plaintext appears in no output.

## Notes & honest limitations (no vacuous checks)
- Checks 4–7 are **seeded** directly into the DB (real owner-side create/version/deploy/key are wallet-signature authenticated, orthogonal to an unattended launch smoke): checks 4–5 are verified via **real public read endpoints** (`/v1/public/agents/{id}` and its versions), checks 6–7 assert the durable **DB row** (deployment + credential), and all are exercised functionally by the authenticated runtime calls in checks 8–13. The smoke does NOT drive the four owner-side HTTP endpoints; the quickstart states this precisely.
- Check 11 uses the Phase-2 runtime trade-intent path, which records a structured intent with `execution_enabled=false` and **never executes** (`execution_enabled` defaults to `False`). The agent-kit SDK surfaces this paper-only outcome as `EXECUTION_DISABLED`; the quickstart states both layers precisely.
- The smoke uses an async ASGI-transport facade (httpx `ASGITransport` is async-only) to keep the "in-process, no socket" property with synchronous check bodies.
- The seeder writes `VaultMarketplaceMetrics` **directly** (bypassing `refresh_marketplace_metrics`) for deterministic demo shapes — a documented staging convenience, not a claim of compute-job output.

## Workstream verification
- **Backend full suite** (`python -m pytest -q` from `apps/api`, WS6 head): **2290 passed, 2 skipped, 0 failed** in 1034.72s (≈17m15s) — directly observed in one complete run. +3 vs the WS5 baseline 2287 (the subprocess-isolated smoke-launch gate). Same 2 carried skips; 0 new skips. The subprocess gate confirmed non-contaminating (the co-run probe that errored in-process now passes: 44 passed). LOCALLY EXECUTED.
- **Whole-workstream review (reviewer, independent):** verdict **Ready to freeze with fixes** — no Critical/High; smoke checks confirmed non-vacuous; credential redaction, gate subprocess-isolation, and seeder idempotency independently re-run and confirmed. Fixes **applied**: (Important) the quickstart no longer claims the smoke drives the 4 owner-side HTTP endpoints — it states clearly they are seeded directly and only the runtime path is driven over HTTP; (Important) this suite result recorded; (Minor) corrected the `smoke_launch.py` comment (`ErrorCode.EXECUTION_DISABLED` does exist but isn't returned by the trade-intents path); (Minor) added an environment guard to `seed_demo.py` (refuses a non-dev/staging target without `--confirm`, verified). Informational items (checks 6–7 assert the DB row; 16–17 assert denial only) accepted and clarified above.

## UNVERIFIED
- Any staging/production execution of the smoke or seeder (local loopback + SQLite only).
- `docs.purp.win` site build/serve/deploy (`mkdocs.yml` authored, not built/served here).
