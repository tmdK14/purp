# Runbook: Backup and Restore (PostgreSQL logical)

Operator procedure for creating PostgreSQL logical backups, verifying their
checksum/metadata, and restoring them into an **isolated** verification
database. All commands are WS4 **CLI-only, local direct-execution** tools:
they shell out to `pg_dump`/`pg_restore` (argument vectors, never shell
strings) and/or open a direct DB session against an explicit URL. They do
**not** go through the API and have **no** SDK/UI surface. Run from the repo
root with `python -m purp_admin ...`.

## Evidence disclosure (BINDING — read first)

This environment has **no PostgreSQL server**, **no `pg_dump`/`pg_restore`**,
and **no Docker**. Evidence categories for the procedures below:

- **LOCALLY EXECUTED:** the integrity suite, report/redaction, the
  checksum + metadata logic, and the restore-verify **orchestration** on
  SQLite — a real drill (`restore verify ok=True`, all 6 stages, Alembic
  `current == head == ws2admin0001`, integrity ok, ~357ms).
- **SYNTAX-VALIDATED:** the `pg_dump` / `pg_restore` argv construction
  (unit-tested argument vectors and env handling; the binaries are never
  executed here).
- **DOCUMENTED:** this runbook.
- **UNVERIFIED:** the actual PostgreSQL backup/restore round-trip against a
  real PG 16 server.

A SQLite drill is **NOT** PostgreSQL restore verification and is never
presented as such. Running any `--execute` / `pg_restore` step below requires
a real PostgreSQL server with `pg_dump`/`pg_restore` on `PATH`.

## Sensitivity and credential rules (BINDING)

- Backups are **SENSITIVE**. Never commit them to Git — `*.dump`,
  `*.sql.gz`, and `backups/` are gitignored. Keep them **outside the repo
  tree** (`PURP_BACKUP_DIR`, defaulting outside the repo).
- Backups **never** include application `.env` files.
- Supply the DB password via `PGPASSWORD` or `~/.pgpass` — **never** in
  process argv. Logs redact the connection URL to host/db only.
- Every backup carries a **SHA-256 checksum** and a metadata sidecar (see
  below).

## 1. Create a backup

```
python -m purp_admin backup create --reason "R" \
  [--database-url URL] [--kind full|schema|data] \
  [--output-dir DIR] [--environment ENV] [--execute] [--json]
```

- **`full`** — complete backup (`pg_dump -Fc`, custom format).
- **`schema`** — schema-only (`pg_dump --schema-only`).
- **`data`** — data-only (`pg_dump --data-only`).

Behavior:

- **Without `--execute`** the command is a **dry-run**: it builds and prints
  the `pg_dump` argv and does **not** run anything. Use this to review the
  exact command (SYNTAX-VALIDATED path).
- **With `--execute`** it runs `pg_dump`, then writes two sidecars next to
  the dump:
  - `<dump>.meta.json` — sha256, byte size, database server version, Alembic
    schema revision, `created_at` (UTC), and source environment.
  - `<dump>.sha256` — the checksum.
- Requires PostgreSQL plus `pg_dump` on `PATH` to actually execute.

## 2. Verify a backup

```
python -m purp_admin backup verify --dump PATH [--meta PATH] [--json]
```

- Recomputes the sha256 of the dump and validates it against the metadata
  sidecar.
- Exit `0` = ok, `1` = fail (checksum mismatch or metadata invalid).
- Run this immediately after creating a backup and again before any restore.

## 3. Restore into an isolated target (verification)

```
python -m purp_admin restore verify --dump PATH --target-url URL \
  --reason "R" [--meta PATH] [--environment ENV] \
  [--force-empty] [--skip-restore-exec] [--json]
```

Restore always targets a **new or explicitly empty** database — never the
live DB. The command runs the following chain, each stage gating the next:

```text
validate metadata + checksum
→ guard target
→ pg_restore
→ Alembic head verification
→ schema-drift check
→ accounting integrity suite
→ read-only smoke check
→ restore report
```

### Guards (why a restore is refused)

- **Refuses** if the target resolves to the **live DB** — restore never runs
  over an active database.
- A non-marker-named PostgreSQL target must pass **`--force-empty`** (typed
  confirmation) before it will be written.
- Production-resolving targets require explicit environment selection.

### `--skip-restore-exec`

Skips the `pg_restore` binary step for a target that is **already populated**
— used for the SQLite orchestration drill, where the temp DB stands in for a
restored target so the rest of the chain (Alembic → drift → integrity → smoke
→ report) can be exercised end to end. This is the LOCALLY EXECUTED path; it
does not perform a PostgreSQL dump/restore.

## Retention guidance (DOCUMENTED only — no scheduler shipped)

WS4 ships **no** backup scheduler, cron, or rotation job. As guidance until
production infrastructure exists:

- Keep backups in `PURP_BACKUP_DIR` outside the repo, access-restricted.
- Retain enough generations to cover the intended (future) RPO; the concrete
  cadence and count are set when production backup infrastructure is defined
  (see `recovery.md`).
- Verify (`backup verify`) each backup on creation and before relying on it.
- No provider snapshots / PITR / cross-region replication are configured or
  claimed.

## Related

- `recovery.md` — end-to-end drill, objectives, integrity-check catalog.
- `reconciliation.md` — the read-only integrity/reconciliation report.
