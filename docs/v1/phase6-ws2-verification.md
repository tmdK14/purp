# Phase 6 WS2 — Admin Controls & Emergency Ops: Verification Evidence

- **Date:** 2026-07-25
- **Scope:** local build + verify, no deploy. Evidence categories: IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.
- **Heads (WS2 freeze):** backend `eb7fc10` → **`c18ccd3`** (branch `codex/v2-runtime-sdk-impl`); frontend `3ddf647` → **`3f1a5d3`** (branch `codex/v2-developer-onboarding`, contract re-sync commits).
- **Freeze-boundary owner decisions (applied after the whole-workstream review, each scoped-reviewed clean):**
  - **1A — controls 9–11 atomicity fixed.** `set_feature_override_in_transaction`/`clear_feature_override_in_transaction` (non-committing) so the framework owns the single commit (Task-9 pattern); committing wrappers preserve all other callers; crash-simulation proves both-or-neither at both boundaries (post-mutation/pre-audit and post-audit/pre-idempotency). LOCALLY EXECUTED.
  - **2B — control 12 visible-but-unranked.** Under-review agents stay publicly discoverable (separate labeled unranked section + name/id search), carry an `under_review` badge on card + detail, have no rank, are excluded from the ranked keyset sequence (pagination intact) and top-performer surfaces, but are **restored to marketplace census totals** (agent_count/total_paper_aum/investor_count/trades_24h) to avoid an AUM-drop data-integrity issue; the private review reason is never exposed; clear restores ranking. LOCALLY EXECUTED. (Frontend badge *rendering* is a follow-up for the frontend workstream.)
- **Method:** subagent-driven — fresh implementer per task (sandboxed worktrees on the shared object store; each commit cherry-picked onto the phase2 branch with the scratch report stripped), independent task review per task, scoped fix + re-review, bounded verification (one backend full suite at workstream end).

## Task results (all reviewed clean)

| Task | Deliverable | Fixes required (all re-reviewed clean) | Category |
|---|---|---|---|
| 1 | Migration `ws2admin0001` + admin models | — (6-check migration matrix + round-trip) | LOCALLY EXECUTED |
| 2 | Admin token/pepper/AdminSession service | — | LOCALLY EXECUTED |
| 3 | Three admin dependencies; retire ambiguous `is_admin` | **Important:** `_optional_principal` residual `is_admin` retired | LOCALLY EXECUTED |
| 4 | Loopback login state machine (PKCE S256) | **2 Minor:** redirect query-string; approve rate-limit per-IP | LOCALLY EXECUTED |
| 5 | Atomic control framework | **Medium:** redact audit before/after at framework level | LOCALLY EXECUTED |
| 7A | Emergency-flag enforcement foundation | — (opus-verified narrow-only + fail-closed) | LOCALLY EXECUTED |
| 6 | Controls 1–2 agent pause/resume | — | LOCALLY EXECUTED |
| 7 | Controls 3–4 vault deposits + display fix | **High:** display resolver mismatch with real gate | LOCALLY EXECUTED |
| 8 | Control 5 vault close-only | **Important:** disconnect reconstruction false-release | LOCALLY EXECUTED |
| 9 | Controls 6–7 key revoke/revoke-all | **Important:** atomic single-commit (non-committing helper) | LOCALLY EXECUTED |
| 10 | Control 8 market disable/enable | Test time-bomb fix (production correct) | LOCALLY EXECUTED |
| 11 | Controls 9–11 paper-flag disable/enable | — (real end-to-end block) | LOCALLY EXECUTED |
| 12 | Control 12 performance under review | — (privacy verified) — **carried owner decision (see below)** | LOCALLY EXECUTED |
| 13 | Control 13 per-vault NAV recalc | — (zero issues) | LOCALLY EXECUTED |
| 14 | Control 14 read-only reconciliation diagnostics | **2 Minor:** mismatch truncation + dead import | LOCALLY EXECUTED |
| 15 | `purp-admin` CLI | **2 Important + Medium:** logout wiring, callback path, fail-closed prod | LOCALLY EXECUTED |
| 16 | Forbidden-access matrix + docs | — (28 admin endpoints deny runtime + wallet) | LOCALLY EXECUTED |

## Workstream verification (Task 16)

- **Backend full suite** (`python -m pytest -q` from `apps/api`): **2094 passed, 1 skipped, 0 failed** in 946.13s ≈ 15m46s — **directly observed in one complete run at the freeze head `c18ccd3`** (after the two owner-decision fixes; the pre-fix run at `bffa8fb` was 2085 passed / 1 skipped / 0 failed). LOCALLY EXECUTED.
  - **The first full-suite run (at `f7cb29f`) surfaced a real WS2 regression:** 2 migration-doctor tests (`test_migration_doctor::test_pre_alembic_database_is_adopted`, `test_wallet_schema_migration::test_fill_aware_schema_upgrades_existing_snapshot_tables`) failed with `PartialMigrationState: ws2admin0001 has ['markets.admin_disabled'], missing [admin_sessions, ...]`. **Root cause:** WS2 added `markets.admin_disabled` to a *baseline* table; `_create_baseline_tables` builds baseline tables from live model metadata, so a freshly-created synthetic baseline `markets` wrongly carried the column, making the migration doctor correctly report a partial revision. **Fix (`bffa8fb`, `database.py`):** strip `admin_disabled` from a *freshly-created* baseline `markets` only (never a pre-existing one) so the synthetic baseline matches the true pre-Alembic shape. The doctor's genuine-partial-state detection logic is untouched; `test_migration_doctor.py` + `test_wallet_schema_migration.py` (9 tests) verify both the fix and that genuine partial states are still refused. A real production pre-Alembic DB is unaffected (its `markets` pre-exists, so `create_all(checkfirst=True)` never adds the column).
- **Forbidden-admin-access matrix:** 28 admin endpoints (14 controls + flag endpoints + 6 legacy admin + logout) enumerated by walking the route table; every one denies a runtime agent credential AND a wallet `UserSession` (401/403). Login-bootstrap endpoints (`/auth/admin/login-requests`, `/approve`, `/exchange`) explicitly excluded with rationale (approve legitimately authenticates the existing wallet session). LOCALLY EXECUTED.
- **Migration matrix (ws2admin0001):** fresh upgrade, upgrade-from-`2f6c8a1d9e40`, downgrade, ORM/Alembic drift, uniqueness+expiry-index, PostgreSQL DDL rendering — all pass; alembic upgrade/downgrade/upgrade round-trip clean. LOCALLY EXECUTED (SQLite). Postgres migration *execution* including the `ALTER TABLE markets DROP COLUMN` baseline path: **SYNTAX-VALIDATED** locally (standard SQL); **UNVERIFIED** against a live PostgreSQL server (CI).
- **OpenAPI + cross-repo contract:** backend `export_openapi.py --check` current; frontend `api:generate` re-synced + `api:check` clean; frontend `build` green with `out/_headers` present. LOCALLY EXECUTED.

## Security gates (owner-flagged) — all verified

- **Auth boundaries (Task 3):** three explicit dependencies; `require_principal` no longer mints admin; UserSession/AdminSession/runtime/machine tokens cannot cross boundaries; dual-credential rejected; non-revealing denials. Opus-reviewed.
- **Loopback login (Task 4):** PKCE S256 only; exact-loopback redirect (rejects localhost/0.0.0.0/[::1]/https/wildcard/fragment/userinfo/query/wrong-path); single-use transactional exchange consume; hashes-only; approve never returns the admin token; per-IP rate limits. Opus-reviewed.
- **Atomic framework (Task 5):** mutation + audit + idempotency-completion commit exactly once; audit failure blocks the mutation; savepoints not outer rollback; before/after + response redacted. Reviewed; crash-simulation proven for Task 9.
- **Emergency enforcement (Task 7A):** global DB overrides enforced at the real deposit/withdrawal/paper-trading gates; override can only narrow (never force-enable an env-disabled flag); fail-closed on resolution error; controls 9–11 block real operations end-to-end. Opus-reviewed.
- **Reconciliation read-only (Task 14):** no domain/accounting mutation (no kill-switch, no PositionReconciliation, no ledger writes); only the audit + idempotency rows are written. Opus-verified by tracing every write path.
- **CLI (Task 15):** keychain-only, no plaintext fallback, fail-closed; loopback 127.0.0.1-only; PKCE S256 never logged; machine-token isolation; fail-closed production detection (non-local requires explicit `--environment`; production requires flag + confirm). Opus-reviewed.

## Carried owner decision (before WS2 freeze)

**Task 12 — label vs. delist.** A "performance under review" mark currently **fully removes** the agent from the explore ranked list, with the under-review label visible only on the agent detail page. The spec text ("publicly label the data AND exclude it from ranking") is ambiguous between "delist entirely" and "stay visible with a badge but unranked." The implementation is sound, tested (privacy verified — the private reason is only in the audit event), and reversible either way. **Owner to confirm** the intended public discoverability semantics; if visible-but-unranked is preferred, it is a small Task-12 follow-up.

## Minors carried to whole-workstream review triage

- Task 6: `IDEMPOTENCY_CONFLICT` reused for "no eligible deployment" (matches `lifecycle_conflict` precedent) — backlog a dedicated precondition code.
- Task 8: daily_loss reconstruction reads `vault.net_asset_value` vs the latest snapshot; `IDEMPOTENCY_CONFLICT` reused for preconditions.
- Task 9: revoke-all holds row locks across the audit path for large batches (informational).
- Task 10: symbol-based market matching over-blocks the same symbol across venues (fail-closed; intents carry no venue field); no order-cancellation primitive exists (synchronous fills).
- Task 14: idempotency canonical hash excludes `checks`; `paper_balances` check is global-scope only.
- Task 15: `reconcile` target flags not mutually exclusive; `--checks` not client-side validated (server 422s).

## UNVERIFIED ledger (not exercised locally)

- **PostgreSQL** migration *execution* (incl. the baseline `DROP COLUMN` path and ws2admin0001) — SYNTAX-VALIDATED / PG-DDL-rendered locally; execution against a live PostgreSQL server is **UNVERIFIED** (CI).
- **Live browser wallet round-trip** for `purp-admin login` (loopback-nonce end-to-end against a running server + real wallet) — the primitives are unit-tested with mocked transport; the full live flow is **UNVERIFIED** (carry to WS7/alpha).
- **OS keychain** behavior across platforms beyond the primary dev OS — **UNVERIFIED**.
- **GitHub Actions** runners, concurrent/production load, Cloudflare application of `out/_headers` — **UNVERIFIED**.
