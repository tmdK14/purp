# Runbook: Backend Rollback (Railway API + worker)

Operator procedure for reverting the Purp backend to the previous release. The
backend runs on **Railway** as **two separate Docker services from the same
image/repo** -- an **API** service (`apps/api/Dockerfile`, serves HTTP) and a
**worker** service (`apps/api/Dockerfile.worker`, no HTTP), both pointed at the
**same** `PURP_DATABASE_URL` (see `docs/v1/deploy-config.md` section 1). A
rollback re-promotes a prior image/deployment for both services.

## Evidence disclosure (BINDING -- read first)

**Scope: LOCAL BUILD + VERIFY, NO DEPLOY.** The Railway deployment, image
rollback, and the commands below are **UNVERIFIED** in Phase 6 -- this runbook is
an **authored procedure**, not one exercised against live infrastructure. No
real credentials appear here.

## THE MIGRATION CAVEAT (CRITICAL -- read before rolling back)

Migrations are **forward-only** and run **on API boot**: `app.main`'s lifespan
calls `init_db()` -> `migrate()`, applying the Alembic revisions shipped in the
image. **The worker never migrates** (`start_worker.py` only waits for the DB
with `SELECT 1`); exactly one process -- the API -- owns schema
(`docs/v1/deploy-config.md` section 1, "Migrations run on API boot, API only").

Consequences for a rollback:

- **NEVER auto-downgrade a migration.** There is no downgrade-on-boot path, and
  Alembic downgrades against real accounting data are not part of any supported
  flow. Rolling an image back does **not** and must **not** revert schema.
- **Roll the image back ONLY if it is schema-compatible** with the migrations
  already applied to the live DB. An older image whose code still works against
  the newer (already-applied) schema is safe to run. An older image that would
  boot, see a newer schema revision, and behave incorrectly -- or that expects a
  schema that no longer matches -- is **not** a safe rollback.
- **If a bad migration itself shipped** (it corrupted or mis-shaped data, or the
  new schema is incompatible with the code you must run), an image rollback
  alone will **not** fix it. In that case do **not** try to reverse the
  migration; instead **restore from a WS4 backup** into a fresh database and cut
  over deliberately. See `backup-restore.md` and `recovery.md`. Restore always
  targets a new/empty DB and never the live one.

## When to use

- A backend release introduced a regression (elevated 5xx, broken endpoint,
  incorrect behavior) and the **schema is unchanged or backward-compatible**.
- Prefer this over ad-hoc hotfixes when a known-good prior image exists.

If the release included an incompatible or damaging migration, this runbook
hands off to `backup-restore.md` / `recovery.md` -- an image rollback is not
sufficient on its own.

## 1. Confirm schema compatibility FIRST

Before rolling anything back, determine whether the bad release changed the
schema.

- Compare the Alembic head shipped in the bad image vs the previous image
  (the revision graph under `apps/api/alembic/`). If the head is **unchanged**,
  the rollback is schema-safe.
- If the bad release advanced the head, the migration is **already applied** to
  the live DB (the API ran it on boot). Decide whether the older image's code is
  compatible with that newer schema. If not, stop and go to step 4 (restore).

## 2. Roll the image back (schema-compatible case)

Re-promote the previous known-good deployment for **both** services:

- **Dashboard:** Railway -> project -> the **API** service -> Deployments ->
  the last-good deployment -> **Redeploy / Rollback**. Repeat for the **worker**
  service so both run the same image.
- Keep the two services on the **same** image revision. Do not leave the API on
  one release and the worker on another.

The API boot will run migrations again, but since the older image ships an
**older-or-equal** Alembic head, `migrate()` is a **no-op** against the
already-current DB -- it never downgrades.

## 3. Verify after rollback

1. API health: the container boots past the lifespan validators
   (`configure_logging` -> metrics-config -> database-config -> single-process
   -> rate limiter -> `init_db`; `docs/v1/deploy-config.md` section 4) and
   begins serving.
2. 5xx rate returns to baseline (cross-ref `elevated-api-5xx.md`).
3. Worker is processing: agent loops run only where
   `PURP_AGENT_WORKER_ENABLED=true` (worker service), not on the API service.
4. Run the WS4 read-only reconciliation report as a data-integrity spot check
   if the incident touched accounting (`purp-admin recovery report`; see
   `reconciliation.md`).

## 4. If a bad migration shipped (restore path)

Do **not** downgrade. Instead:

1. Freeze user-facing financial mutations via the WS2 emergency flags if the
   incident is accounting-sensitive (see `accounting-incident.md` and
   `docs/v1/admin-controls.md`).
2. Restore the most recent verified backup into an **isolated** target and run
   the full restore-verify chain (`backup-restore.md`).
3. Plan the cutover deliberately with an engineer -- there is no automated
   production cutover in the WS4 flow; restore never overwrites the live DB
   (`recovery.md`).

## Related

- `docs/v1/deploy-config.md` -- Railway topology; migrate-on-boot (API only).
- `backup-restore.md` -- backup + isolated restore (the migration-damage path).
- `recovery.md` -- end-to-end recovery drill, objectives, integrity catalog.
- `elevated-api-5xx.md`, `database-errors.md` -- post-rollback health signals.
- `frontend-rollback.md` -- reverting the separately-deployed frontend.
