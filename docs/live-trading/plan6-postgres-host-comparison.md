# Plan 6A.1 — PostgreSQL Host Comparison (evidence matrix, host + region UNSELECTED)

**Status:** design evidence only. **PostgreSQL 16 is fixed** (Decision 8); the **host and
region are UNSELECTED** (Decision 9, charter §10). Per §10, a vendor is **not** chosen merely
because a config file references it (Railway appears in `apps/api/railway.toml` and Cloud SQL
appears in the GCP prose — neither is a selection). No cloud call or provisioning is performed.

Workloads that will use this database (from `db_roles.sql`, `plan3-gcp-deployment.md` §4,
`plan6-pre-execution-report.md`): the consumer API + worker (`apps/api`), and the least-priv
signer/emergency-controller roles. Separate **testnet** and **mainnet** databases/roles/keys
are required (`plan3-gcp-deployment.md` §4; charter §8 isolation).

## 1. Candidates

| # | Host | Character |
|---|---|---|
| H1 | **GCP Cloud SQL for PostgreSQL 16** | Google-managed PostgreSQL; co-locates with the GCP signer/KMS candidate. |
| H2 | **Railway PostgreSQL** | The incumbent referenced by `apps/api/railway.toml`; developer-friendly managed PostgreSQL. |
| H3 | **Third option — AlloyDB for PostgreSQL** *(PostgreSQL-16-compatible)* | Google's PostgreSQL-compatible engine; HA + analytical acceleration. Alternative third option: Neon or Crunchy Bridge (noted where they differ). |

**Authoritative docs to cite** (named, not fetched here):

- Cloud SQL: "Cloud SQL for PostgreSQL documentation" → *Supported database versions*,
  *Private IP / VPC*, *Enforce SSL/TLS*, *IAM database authentication*, *Connection limits*,
  *High availability*, *Point-in-time recovery*, *Read replicas*, *Backups*, *Maintenance*,
  *Cloud SQL Auth Proxy*.
- Railway: "Railway documentation" → *PostgreSQL*, *Private Networking*, *Backups*,
  *Regions*, *Deployments/Maintenance*.
- AlloyDB: "AlloyDB for PostgreSQL documentation" → *Overview / PostgreSQL compatibility*,
  *Private Services Access*, *IAM authentication*, *Continuous backup and recovery (PITR)*,
  *High availability*, *Read pool instances*.
- Cross-cutting: "PgBouncer documentation"; PostgreSQL 16 release notes (feature parity).

## 2. Evaluation matrix

Legend as in the compute doc; **TBV** = to-be-verified in the tool/cloud environment.

| Criterion (measurable) | H1 Cloud SQL PG16 | H2 Railway PostgreSQL | H3 AlloyDB (PG16-compatible) |
|---|---|---|---|
| **PostgreSQL 16 availability** | Yes — *Supported database versions*. | Yes — Railway offers PG16 images; **TBV** exact patch. | PostgreSQL-16 **compatible** engine (not stock Postgres); verify feature parity vs stock PG16. Cite *PostgreSQL compatibility*. |
| **Region compatibility with GCP compute/KMS** | **Strong** — same project/region as the signer candidate + KMS. | Railway region set differs from GCP; likely **cross-provider** hop to the GCP signer. Cite *Railway regions*. **TBV** latency (`plan6-region-evidence.md` C2). | Strong — GCP-native, same-region as compute/KMS. |
| **Private networking (no public IP)** | Yes — *Private IP* on the VPC; no public exposure. | **Partial** — *Private Networking* within Railway; reaching a GCP-hosted signer is cross-provider (public or VPN). **TBV**. | Yes — *Private Services Access* only (no public IP by design). |
| **TLS in transit** | Yes — *Enforce SSL/TLS*, can require client certs. | Yes — TLS supported; enforcement mode **TBV**. | Yes — TLS enforced. |
| **IAM vs password auth** | **Both** — *IAM database authentication* or password. | Password only (connection string); no cloud-IAM DB auth. | **Both** — IAM auth supported. |
| **Connection limits** | Tier-dependent `max_connections`; documented per machine size. Cite *Connection limits*. | Plan-dependent; lower ceilings on smaller plans. **TBV**. | Tier-dependent; generally higher; read pools offload reads. |
| **Pooling** | External PgBouncer or Cloud SQL Auth Proxy; no built-in transaction pooler. | No managed pooler; app-side pool or PgBouncer. | Built-in connection management + read pools; PgBouncer still optional. |
| **High availability** | Yes — regional HA (synchronous standby), automatic failover. Cite *High availability*. | **Limited** — HA/failover story weaker than the cloud managed engines; **TBV** current offering. | Yes — HA with fast failover; multiple read pool nodes. |
| **PITR** | Yes — *Point-in-time recovery* from automated backups + WAL. | Backups available; **PITR granularity TBV** (may be snapshot-only). | Yes — *Continuous backup and recovery*, fine-grained PITR. |
| **Backups** | Automated + on-demand; retention configurable. | Automated backups; retention/config **TBV**. | Automated continuous backup. |
| **Read replicas** | Yes — cross-zone/region read replicas. | **TBV** — limited/none. | Yes — read pool instances. |
| **Maintenance behaviour** | Configurable maintenance windows; version upgrade path documented. | Platform-managed; window control **TBV**. | Managed; windowed. |
| **Observability** | Cloud Monitoring + query insights; integrates with charter §17 SLOs. | Railway metrics dashboard; export to external monitoring **TBV**. | Cloud Monitoring + system insights. |
| **Export / migration portability** | `pg_dump`/`pg_restore`, logical replication — standard PG, portable. | Standard PG dump/restore — portable. | **Caveat** — AlloyDB is PG-compatible; verify any engine-specific feature is not relied on before assuming clean portability back to stock PG. |
| **RPO** | Near-zero with HA + PITR (WAL). **TBV** exact. | **TBV** — likely higher (snapshot cadence). | Near-zero (continuous backup). |
| **RTO** | Minutes (managed failover). **TBV**. | **TBV** — likely higher. | Minutes. |
| **Est. cost (relative, TBV)** | Med — instance + HA + storage + backups + egress. Cite *Cloud SQL pricing*. | **Low** at small scale (incumbent). Cite *Railway pricing*. | **Higher** — premium engine. Cite *AlloyDB pricing*. `infracost`/vendor calc deferred. |

## 3. Reading

- **H1 Cloud SQL** is the strongest fit **if** the signer/compute lands on GCP: same-VPC
  private IP, IAM DB auth, region co-location with KMS, HA + PITR — directly satisfying charter
  §10's private-networking, HA, PITR, and RPO/RTO criteria. Its main costs are money and ops
  vs the incumbent.
- **H2 Railway** is the incumbent for the consumer API and is **operationally cheapest**, but a
  GCP-hosted signer/controller talking to a Railway database is a **cross-provider hop** that
  weakens private networking and adds a shared-failure-domain surface (charter §12) and latency
  (`plan6-region-evidence.md` C2). Choosing it because `railway.toml` references it is
  explicitly **disallowed** (§10) — it must win on the measured criteria or not at all.
- **H3 AlloyDB** matches H1's co-location and adds stronger HA/read scaling and continuous PITR,
  at higher cost and with a **PG-compatibility caveat** for export portability. Neon/Crunchy
  are viable substitutes for the "third option" slot if a non-Google managed PG is preferred;
  they trade GCP co-location for their own networking/latency profile (**TBV**).

## 4. Migration-evidence requirement (charter §10)

Whichever host is chosen, new migrations `[proposed]` from Alembic head `live11walletbind01`
must be verified `upgrade → downgrade (where safe) → re-upgrade` on **managed PostgreSQL 16**
(never sqlite — dev-only). The CI PostgreSQL lane already exists
(`.github/workflows/contracts.yml`; `apps/api/app/tests/postgres_release_gate.py`) and is the
evidence vehicle. The backup/PITR/RPO/RTO **drill** is a **6A.2** action, not 6A.1.

## 5. Open decisions requiring human approval (`BLOCKED_REQUIRED`)

- **PostgreSQL host** (H1/H2/H3/other) — Owner: **Ops owner** after measured region/latency
  evidence (`plan6-region-evidence.md`).
- **Region** for the database — coupled to the compute/KMS region decision.
- **HA tier + PITR retention + backup retention** targets (drive RPO/RTO) — Owner: **Ops
  owner + Security owner**.
- **IAM vs password auth** enforcement — Owner: **Security owner** (recommend IAM DB auth
  where the host supports it).

**Blocked-here disclosure:** all latency (region), RPO/RTO exact values, connection ceilings,
and cost cells are **TBV/TBM** — no cloud credentials in this sandbox
(`plan6a1-execution-manifest.md`). No host and no region is selected here.
