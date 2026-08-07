# Plan 6A.1 — Group 12: PostgreSQL 16 integration lane

PostgreSQL 16 is the approved engine; **sqlite is dev-only and never counts as production
verification.** This environment has no local PostgreSQL/`docker`, so the lane is **run in
CI / a PostgreSQL-provisioned reviewer environment** — it is not executed here. No cloud
provisioning is involved (a local/CI PostgreSQL 16 container suffices).

## Existing coverage (already on real PostgreSQL)

`apps/api/app/tests/postgres_release_gate.py` (gated on `PURP_TEST_POSTGRES_DSN`; fails at
import if absent) already proves, on **PostgreSQL**:
- the service is real PostgreSQL **at the migration head** (`repository_alembic_head`);
- **unique-claim race** → exactly one completed winner (concurrent idempotency);
- equal heartbeat sequences → one DB winner (**row locking / CAS**);
- concurrent deployment creation → one active runtime (**fencing**);
- pause + heartbeat race cannot restore paused authority (**isolation**).
CI (`.github/workflows/contracts.yml`) runs `alembic upgrade head && alembic check` on
PostgreSQL plus this gate and `redis_release_gate.py`.

## Additional cases to add (Group 12) — authored in CI where a DSN exists

To be added to a companion `postgres_release_gate_plan6a.py` (same import-fails-without-DSN
pattern), each asserting behavior that a sqlite pass cannot prove:

1. **Partial-unique-index enforcement** — the Plan 5 `UserWalletBinding` partial indexes
   `uq_wallet_binding_active` (one ACTIVE binding per wallet) and `uq_wallet_binding_primary`
   (one primary per user): insert a second ACTIVE/primary row concurrently → expect a unique
   violation (PostgreSQL partial indexes; sqlite differs).
2. **CHECK constraints** — the binding `status ∈ {ACTIVE,REMOVED}` CHECK rejects an invalid
   status at the DB layer.
3. **Transaction rollback isolation** — a failed transaction leaves no partial rows visible
   to a concurrent session.
4. **Connection pooling + exhaustion** — open pool_size+overflow connections; the pool
   queues/timeouts deterministically rather than corrupting state; verify `statement_timeout`
   / pool recycle behavior.
5. **Deadlock behavior (where reproducible)** — two sessions acquiring locks in opposite
   order → PostgreSQL aborts one with a deadlock error; the app surfaces it as a ret/fail,
   not a hang.

## Migration reversibility (managed PostgreSQL)

`upgrade head → downgrade (where safe) → re-upgrade` for every new Plan 6 migration on
**managed PostgreSQL** (not sqlite), verifying constraints + partial indexes survive.
Backup/restore/PITR/failover are **6A.2** drills (Group 13/25), not 6A.1.

## Exact CI command

```
apps/api $ PURP_TEST_POSTGRES_DSN=postgresql://user:pass@localhost:5432/purp_test \
           .venv/Scripts/python.exe -m pytest app/tests/postgres_release_gate.py \
           app/tests/postgres_release_gate_plan6a.py -q
```

## Status

Existing gate: **runs in CI on PostgreSQL** (not runnable here — no local PG). Additional
cases: designed above; to be authored + run where a PostgreSQL 16 DSN is available so they
are never committed unverified.
