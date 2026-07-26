# Purp Closed-Alpha Go / No-Go Checklist

Operator-facing pre-alpha readiness checklist. Work top to bottom; **every box
must be checked** before opening the closed alpha. This is a **paper-only**
alpha -- live/real-money trading stays off and impossible.

**Honest boundary:** items marked (UNVERIFIED) depend on real infrastructure
(Railway, Cloudflare Pages, remote Postgres/Redis, DNS/TLS) that is **not**
provisioned or exercised in Phase 6. Their procedures are authored; check the
box only once you have actually performed the step against the real deployment.

## Environment configuration (per `docs/v1/deploy-config.md`)

- [ ] `PURP_ENVIRONMENT` set to exactly `production` (or `staging`) -- any other
      value fails `Settings()` construction.
- [ ] `PURP_DATABASE_URL` set to a **real remote Postgres** (not SQLite, not
      loopback) -- `validate_database_config` fails boot otherwise. (UNVERIFIED:
      real PG server.)
- [ ] `PURP_METRICS_TOKEN` set to a non-blank token -- `validate_metrics_config`
      fails boot on a blank token in staging/production.
- [ ] `PURP_AGENT_KEY_PEPPER` and `PURP_ADMIN_SESSION_PEPPER` set, **distinct
      from each other** and **distinct per environment** (staging != production).
- [ ] `PURP_ADMIN_ADDRESSES` set to the intended per-environment allowlist
      (empty admits nobody; a malformed entry fails closed).
- [ ] `PURP_RUNTIME_REDIS_URL` set to a **separate remote Redis** and
      `PURP_RUNTIME_REQUIRE_REDIS=true` for multi-process runtime. (UNVERIFIED:
      real Redis.)
- [ ] `PURP_AGENT_WORKER_ENABLED` set correctly per service (`false` on API,
      `true` on worker) so agent loops run in the worker only.
- [ ] `PURP_SECURITY_HSTS_ENABLED=true` once TLS is terminated in front of the
      API (leave false for plain HTTP).
- [ ] Frontend origin(s) permitted by backend CORS (`cors_origin_regex` /
      `PURP_CORS_ORIGINS`) and the API origin permitted by the frontend CSP
      `connect-src`.
- [ ] **No production secret present in any staging service** (binding
      isolation rule: staging must never hold production credentials).

## Feature-flag audit (per WS7 flag audit + `docs/v1/feature-flags.md`)

- [ ] Live/network flags **OFF**: `restricted_live_enabled`,
      `public_live_enabled`, `agent_live_trading_enabled`, and
      `agent_network_enabled` are all `false` (WS7 flag-audit invariants).
- [ ] Product flags **ON** as intended: `agent_creation_enabled`,
      `custom_agents_enabled`, `template_agents_enabled`, `paper_trading_enabled`,
      `shadow_mode_enabled` are `true`.
- [ ] Financial-enable flags reviewed: `paper_deposits_enabled`,
      `paper_withdrawals_enabled`, `developer_fees_enabled` default `false` and
      are only enabled via explicit env override if the alpha intends them on.
- [ ] Confirmed **no runtime credential can toggle a live flag** (WS1
      forbidden-capability coverage holds for `restricted_live` and
      `public_live`).
- [ ] Confirmed the venue signer SDKs are **not** in the API image (only the
      worker image carries them) -- a live venue order is impossible by image.

## Backups & recovery (per `docs/v1/runbooks/backup-restore.md`, `recovery.md`)

- [ ] Backup procedure configured against the real Postgres, with backups stored
      **outside the repo tree** (`PURP_BACKUP_DIR`), access-restricted, and never
      committed. (UNVERIFIED: PG `pg_dump`/`pg_restore` round-trip.)
- [ ] Each backup carries a SHA-256 checksum + metadata sidecar and passes
      `purp-admin backup verify`.
- [ ] A **restore drill** has been performed into an **isolated** target and the
      full restore-verify chain passed (Alembic head, schema-drift, integrity
      suite, smoke). Observed restore time and backup size recorded.

## Verification & smoke

- [ ] Smoke gate green (including the OpenAPI-in-sync check).
- [ ] Forbidden-capability tests green (no runtime path can reach live).
- [ ] Backend full test suite green (directly observed).
- [ ] WS4 read-only reconciliation report clean (`purp-admin recovery report`
      exits `0` -- no critical/high finding).

## Documentation & operational readiness

- [ ] Docs published: `deploy-config.md`, `feature-flags.md`,
      `admin-controls.md`, the alert runbooks, and the WS7 completion report.
- [ ] **Rollback runbooks reviewed** by the on-call operator:
      `frontend-rollback.md`, `backend-rollback.md`, `accounting-incident.md`,
      `market-data-outage.md`, `runtime-outage.md`.
- [ ] Admin login flow validated (`purp-admin login`) and at least one operator
      holds working human-admin credentials; machine `X-Admin-Token` set for
      CI/automation if used.
- [ ] Issue/feedback intake ready (`.github/ISSUE_TEMPLATE/`), so alpha
      participants can report bugs and feedback.

## Launch-blocker triage

- [ ] **No unresolved Critical** launch-blocker outstanding.
- [ ] Every High is either resolved or has a documented, accepted mitigation.
- [ ] Known UNVERIFIED items (real PG/Redis, Railway/Cloudflare deploy, DNS/TLS,
      production load, Lighthouse, live alert delivery) are **explicitly
      acknowledged** as not-yet-exercised -- not silently assumed working.

---

**Go decision:** proceed to closed alpha only when every box above is checked
and no unresolved Critical remains. Otherwise: **No-Go.**
