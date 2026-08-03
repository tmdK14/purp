# Plan 6A migration-integration harness

`scripts/migration_integration_check.py` reproduces — **without touching any
shared database** — the two upgrade paths for integrating the divergent Plan 6A
Alembic lineage (`live14privyauth01`) with the canonical `main` lineage
(`privy0001`). It is an **analysis tool**, not a migration.

## What it does
1. Copies `main`'s Alembic dir + ini into a temp dir.
2. Merges in the Plan 6A migration files supplied via `--extra-versions`
   (deduplicating by revision id, so the shared prefix is not duplicated).
3. Detects the two graph heads and writes a **temporary analytical merge
   revision** (`down_revision = (main_head, plan6a_head)`, empty up/downgrade).
4. Creates isolated databases and runs:
   - **Path A — fresh install:** apply the combined graph to an empty DB.
   - **Path B — realistic upgrade:** bring an empty DB to `privy0001`, insert a
     representative NON-SENSITIVE `privy_identities` row, upgrade to the
     integrated head, and verify the row is preserved.
5. Inspects heads/tables and **drops the isolated databases** afterward.

It prints, and this document restates, that:
- the temporary merge revision is **analytical only** — NOT the proposed
  production migration;
- graph convergence does **not** resolve identity-model semantics
  (`privy_identities` vs `privy_auth_identities`; see
  [ADR-0001](../adr/0001-privy-identity-models.md));
- **no `alembic stamp`** is used;
- it never connects to a shared staging/production database — you pass the DSN.

## Key finding: Plan 6A migrations import Plan 6A app code
Several Plan 6A `live_*` migrations import Plan 6A application modules (e.g.
`app.trading`). Alembic loads **all** revision scripts to resolve the graph, so
the integrated graph can only be applied with the **Plan 6A application on the
Python path** (`--app-path <plan6a>/apps/api`). This is expected for the real
integration branch (which will carry that code) and is called out here so the
"PG-compatible migrations" stack keeps migrations loadable in the target tree.

## Usage
Portable self-test (no external DB; used in Stack 0 verification):
```bash
python scripts/migration_integration_check.py --sqlite \
  --extra-versions <plan6a>/apps/api/alembic/versions \
  --app-path <plan6a>/apps/api
```
Against an isolated PostgreSQL 16 (creates + drops throwaway databases on the
given server; requires CREATE DATABASE privileges; Railway-independent):
```bash
python scripts/migration_integration_check.py \
  --pg-dsn postgresql://user:pass@host:5432/postgres \
  --extra-versions <plan6a>/apps/api/alembic/versions \
  --app-path <plan6a>/apps/api
```

## Recorded results
**SQLite self-test** (Stack 0, exit 0):
```
graph heads before merge: ['live14privyauth01', 'privy0001']
PATH_A upgrade rc=0 :: heads_rows=1 privy_identities=True privy_auth_identities=True lighter_api_key_bindings=True
PATH_B base(privy0001) rc=0 -> head rc=0 :: privy_identities_before=1 after=1 preserved_row='did:privy:existing' privy_auth_identities=True heads_rows=1
RESULT: PASS (single integrated head; existing rows preserved; additive)
```

**PostgreSQL 16 (16.14)** reference run (isolated throwaway databases, created
and dropped; app DB untouched):
```
INTEGRATED_HEADS: intg_merge (head)
PATH_A: heads_rows=1 privy_identities=True privy_auth_identities=True tables=131
PATH_B: seeded privy_identities=1 -> after upgrade privy_identities_rows=1 preserved
        privy_auth_identities=True lighter_api_key_bindings=True heads_rows=1
CLEANUP_DONE (temp DBs dropped)
```

## Interpretation
Fresh install and the realistic `main@privy0001` upgrade both converge to a
single head and are **additive and non-destructive** — the existing
`privy_identities` data is preserved and the Plan 6A tables are added. This
proves *graph* feasibility only. The **identity-model reconciliation**
(`privy_identities` → `privy_auth_identities`) is a separate, reviewed migration
with a data backfill; see ADR-0001. This harness must not be used to justify
skipping that step.


## Reviewer one-command (worktree mode)
From a clean checkout, point the harness at a `main` checkout and a Plan 6A
checkout; it derives the migration dirs + app path and prints main/Plan6A SHAs,
PostgreSQL version, heads, merge head, tables, row-preservation and cleanup:
```bash
python scripts/migration_integration_check.py   --pg-dsn postgresql://user:pass@host:5432/postgres   --main-worktree <main-checkout>   --plan6a-worktree <plan6a-checkout>
# or --sqlite for the portable self-test
```
The `--app-path` requirement (Plan 6A migrations import `app.trading`) is handled
automatically in worktree mode. This exact analysis runs in CI on PostgreSQL 16
via `.github/workflows/stack0-verify.yml` (job `migration-analysis`), which checks
out `main` + the PR #11 Plan 6A SHA, installs the Plan 6A deps, and runs Path A/B
against isolated temporary databases. See also the import-dependency merge
blocker in `plan6a-migration-import-blockers.md`.
