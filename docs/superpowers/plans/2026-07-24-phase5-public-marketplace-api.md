# Phase 5A — Public Marketplace API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expose the Phase 4 accounting engine as a fast, public, unauthenticated,
cursor-paginated marketplace read surface: explore, stats, public agent detail,
public sub-resources, developer directory, and cache headers.

**Architecture:** A per-vault `vault_marketplace_metrics` snapshot row is
refreshed inside the existing idempotent vault-accounting job cycle, so every
public list read is a single indexed query over precomputed columns — no
per-row NAV recomputation, no N+1. Public endpoints live in a new
`apps/api/app/v1/public_routes.py` router with no authentication dependency and
expose only deliberately public projections. All money values remain
fixed-precision decimal strings.

**Tech Stack:** FastAPI, SQLModel/SQLAlchemy, Alembic, pytest. Baseline head
`cd7fc18` (1538 passed, 1 skipped).

## Global Constraints

- Paper-only. `execution_mode` CHECK and feature flags stay untouched.
- No unpaginated public list endpoints. Default page 24, max 100.
- Public read p95 below 250 ms; no N+1 query patterns (assert query counts in tests).
- Decimals serialize as strings via existing patterns; never float.
- Default explore ranking must NOT be purely raw return.
- Unavailable NAV is an explicit state, never zero.
- No private data on public routes: no owner wallet beyond the public developer
  identity (truncated address + optional display name), no investor account
  data, no API-key metadata, no idempotency internals.
- Agent-reported reasoning must be labeled `source: "agent_reported"` in the
  contract.
- Do not fabricate performance data outside seeds/test fixtures.
- One reversible Alembic migration for the new table; dialect-aware money type
  (`PreciseNumeric`) for every decimal column, matching the Phase 4 repair.
- OpenAPI regenerated only via `python scripts/export_openapi.py`.
- TDD per task; commit per task; full suite green before each commit.

---

### Task A1: `vault_marketplace_metrics` snapshot table + job refresh

**Files:**
- Modify: `apps/api/app/v1/models.py` (add `VaultMarketplaceMetrics`)
- Create: `apps/api/app/alembic/versions/<generated>_vault_marketplace_metrics.py`
- Create: `apps/api/app/v1/vaults/marketplace_metrics.py`
- Modify: the accounting job cycle module that runs NAV snapshots (see
  `apps/api/app/v1/vaults/nav.py::record_snapshot` callers; the Phase 4
  idempotent job entry invoked by `/v1/admin/jobs/vault-accounting/run`) to call
  `refresh_marketplace_metrics` after snapshots.
- Test: `apps/api/app/tests/test_v1_marketplace_metrics.py`

**Interfaces:**
- Produces: `VaultMarketplaceMetrics` table model (one row per vault,
  upserted; columns below) and
  `refresh_marketplace_metrics(session, *, now: datetime) -> int` (rows
  refreshed) in `vaults/marketplace_metrics.py`.
- Consumes: `compute_performance` (`vaults/returns.py:129`),
  `compute_nav`/`NavResult` (`vaults/nav.py:109`), `Vault`, `StrategyAgent`,
  `VaultShareholding` (investor count), heartbeat recency for runtime status.

Columns (all decimals `PreciseNumeric`, nullable where the metric can be
unavailable): `vault_id` (PK, FK), `agent_id` (indexed), `mode`,
`runtime_status` (`online|stale|offline|none`), `share_price`, `aum`,
`return_7d`, `return_30d`, `return_all_time`, `max_drawdown`,
`current_drawdown`, `volatility_30d`, `investor_count` (int),
`trade_count` (int), `vault_age_seconds` (int), `deposits_open` (bool),
`strategy_category` (str), `markets` (JSON list of market symbols),
`nav_status` (`complete|unavailable`), `risk_adjusted_score` (nullable),
`trending_score` (nullable), `computed_at`.

Normative score definitions (documented in the module docstring and pinned by
test):
- `risk_adjusted_score = return_30d / max(volatility_30d, 0.005)` when both
  exist and vault age ≥ 7 days; else NULL (sorts last).
- `trending_score = return_7d_clamped * ln(1 + aum) * freshness` where
  `return_7d_clamped = clamp(return_7d, -0.5, 0.5)`, and
  `freshness = 1` if the latest complete NAV snapshot is < 2h old else `0.5`.
  NULL when `return_7d` is NULL. This intentionally mixes return with adoption
  and freshness so default ranking is not raw return.

- [ ] **Step 1: Write failing tests**

```python
# apps/api/app/tests/test_v1_marketplace_metrics.py
def test_refresh_creates_row_per_eligible_vault(session, seeded_paper_vault):
    from app.v1.vaults.marketplace_metrics import refresh_marketplace_metrics
    n = refresh_marketplace_metrics(session, now=FIXED_NOW)
    row = session.get(VaultMarketplaceMetrics, seeded_paper_vault.id)
    assert n >= 1
    assert row.mode == "paper"
    assert row.share_price is not None

def test_refresh_is_idempotent_upsert(session, seeded_paper_vault):
    refresh_marketplace_metrics(session, now=FIXED_NOW)
    refresh_marketplace_metrics(session, now=FIXED_NOW)
    rows = session.exec(select(VaultMarketplaceMetrics)).all()
    assert len({r.vault_id for r in rows}) == len(rows)

def test_unavailable_nav_marks_status_not_zero(session, vault_with_stale_mark):
    refresh_marketplace_metrics(session, now=FIXED_NOW)
    row = session.get(VaultMarketplaceMetrics, vault_with_stale_mark.id)
    assert row.nav_status == "unavailable"
    assert row.aum is None  # never zero-substituted

def test_trending_score_is_not_raw_return_ordering(session, two_vault_fixture):
    # vault A: +40% 7d return, tiny AUM; vault B: +5% 7d, large AUM.
    refresh_marketplace_metrics(session, now=FIXED_NOW)
    a, b = fetch_metrics(session, two_vault_fixture)
    assert b.trending_score > a.trending_score

def test_young_vault_has_null_risk_adjusted_score(session, day_old_vault):
    refresh_marketplace_metrics(session, now=FIXED_NOW)
    assert fetch(session, day_old_vault).risk_adjusted_score is None
```

- [ ] **Step 2: Run tests, verify FAIL** (`pytest apps/api/app/tests/test_v1_marketplace_metrics.py -q` → import errors / missing model)
- [ ] **Step 3: Implement model + migration** (Alembic autogenerate then hand-verify `PreciseNumeric` usage and reversibility; run `alembic upgrade head` and `alembic check` on a fresh scratch DB)
- [ ] **Step 4: Implement `refresh_marketplace_metrics`** — single pass: load all published/non-archived agents' vaults, batch-load latest snapshots and shareholding counts (two grouped queries, no per-vault loop queries for counts), call `compute_performance` per vault (allowed: it reads the per-vault series), upsert.
- [ ] **Step 5: Wire into the accounting job cycle after snapshot recording; add a job-level test asserting metrics refresh runs in the idempotent cycle.**
- [ ] **Step 6: Full suite green, `alembic check` clean, commit** `feat(v1): precompute vault marketplace metrics in the accounting cycle`

---

### Task A2: Opaque cursor helper + `GET /v1/explore/agents`

**Files:**
- Create: `apps/api/app/v1/public_cursor.py`
- Create: `apps/api/app/v1/public_routes.py` (router `public_router`, prefix `/v1`, no auth dependency)
- Modify: `apps/api/app/v1/schemas.py` (add `ExploreAgentCardOut`, `ExplorePageOut`)
- Modify: `apps/api/app/main.py` (include router)
- Test: `apps/api/app/tests/test_v1_public_explore.py`

**Interfaces:**
- Produces: `encode_cursor(sort_key: str, value: str | None, last_id: int) -> str`,
  `decode_cursor(raw: str, *, expected_sort: str) -> tuple[str | None, int]`
  (base64url JSON `{"s": sort, "v": value, "i": id}`; mismatched sort or
  malformed input → 422 typed error).
- Produces: `GET /v1/explore/agents` with query params:
  `sort` ∈ `trending|risk_adjusted|return_7d|return_30d|aum|drawdown|newest`
  (default `trending`), `mode` ∈ `paper|shadow|live`, `market`, `strategy`,
  `min_track_days: int`, `max_drawdown: str` (decimal), `deposits_open: bool`,
  `q` (name/ticker prefix, case-insensitive), `limit` (1–100, default 24),
  `cursor`. Response `ExplorePageOut {items: list[ExploreAgentCardOut],
  next_cursor: str | null, as_of: datetime}`.
- `ExploreAgentCardOut`: `agent_id, vault_id, name, slug, ticker, avatar_url,
  developer: {id, display_name}, mode, runtime_status, return_7d, return_30d,
  max_drawdown, aum, share_price, vault_age_seconds, strategy_category,
  capacity, capacity_remaining, performance_fee_bps, deposits_open,
  nav_status, sparkline: list[str]` (≤ 32 daily share-price closes, strings).
- Keyset ordering: `(sort_value DESC NULLS LAST, vault_id DESC)`; `newest` uses
  `created_at`; `drawdown` sorts ascending (lowest drawdown first).

- [ ] **Step 1: Failing tests** — cursor round-trip, tamper → 422; page 1 + cursor page 2 disjoint and ordered; each filter narrows; unpublished/private/archived agents never appear; `q` matches ticker; response contains no `owner_address`; query-count assertion (page render ≤ 3 SQL queries via SQLAlchemy event listener fixture); default sort is `trending` and differs from `return_7d` ordering on the two-vault fixture.

```python
def test_explore_page_is_keyset_stable(client, seeded_marketplace):
    p1 = client.get("/v1/explore/agents?limit=2").json()
    p2 = client.get(f"/v1/explore/agents?limit=2&cursor={p1['next_cursor']}").json()
    ids = [i["vault_id"] for i in p1["items"] + p2["items"]]
    assert len(ids) == len(set(ids)) == 4

def test_explore_never_exposes_owner_wallet(client, seeded_marketplace):
    body = client.get("/v1/explore/agents").text
    assert seeded_marketplace.owner_address not in body
```

- [ ] **Step 2: Verify FAIL**
- [ ] **Step 3: Implement cursor helper, schemas, endpoint** (single SELECT over `vault_marketplace_metrics` JOIN `strategy_agents` filtered `status != 'archived' AND published_at IS NOT NULL AND visibility = 'public'`; sparkline from a batched `IN (...)` daily-close query for the page's vault ids — one extra query, not per-row)
- [ ] **Step 4: Verify PASS; run full suite**
- [ ] **Step 5: Commit** `feat(v1): public cursor-paginated explore endpoint`

---

### Task A3: `GET /v1/explore/stats`

**Files:**
- Modify: `apps/api/app/v1/public_routes.py`, `schemas.py` (`ExploreStatsOut`)
- Modify: `apps/api/app/v1/vaults/marketplace_metrics.py` (aggregate in refresh; store in a single-row `marketplace_stats` companion or compute as one aggregate SELECT over the metrics table — choose the aggregate SELECT; it is one indexed scan)
- Test: `apps/api/app/tests/test_v1_public_stats.py`

**Interfaces:**
- Produces: `GET /v1/explore/stats` → `ExploreStatsOut {agent_count: int,
  total_paper_aum: str | null, investor_count: int, trades_24h: int,
  as_of: datetime}`. `total_paper_aum` is NULL if every vault is unavailable;
  vaults with `nav_status="unavailable"` are excluded from the sum, and the
  response carries `unpriced_vault_count: int` so the UI can caption it.

- [ ] Steps: failing tests (counts match fixture; unavailable vault excluded and counted in `unpriced_vault_count`; one SQL query) → FAIL → implement → PASS → full suite → commit `feat(v1): marketplace statistics endpoint`

---

### Task A4: Public agent detail — `GET /v1/public/agents/{agent_id}`

**Files:**
- Modify: `apps/api/app/v1/public_routes.py`, `schemas.py`
  (`PublicAgentDetailOut`, `PublicDeveloperRefOut`, `PublicRiskSummaryOut`)
- Test: `apps/api/app/tests/test_v1_public_agent_detail.py`

**Interfaces:**
- Produces: `PublicAgentDetailOut {agent: {id, name, slug, ticker, avatar_url,
  description, strategy_category, created_at}, developer: PublicDeveloperRefOut
  {id, display_name}, mode, runtime_status, vault: PublicVaultOut,
  performance: VaultPerformanceOut | null, risk: PublicRiskSummaryOut,
  investor_count, capacity_remaining: str | null, data_freshness:
  {latest_nav_at: datetime | null, nav_status}, close_only: bool,
  risk_state: str}`.
- `PublicRiskSummaryOut`: `max_drawdown, current_drawdown, average_leverage,
  peak_leverage, largest_position_pct, market_concentration_pct, worst_day` —
  all `str | null`; reuse `compute_performance` + owner risk-state projection
  fields that are public-safe.
- 404 (typed envelope) for unpublished, private, or archived agents — the
  response must not distinguish "private" from "absent".

- [ ] Steps: failing tests (published agent renders full projection; private/archived → identical 404 body; no owner wallet / investor rows in body; performance NULL when NAV unavailable with `nav_status` explaining it) → FAIL → implement (reuse `_public_vault_out` from `investor_routes.py:264` — move it to a shared module `apps/api/app/v1/vaults/public_projection.py` and import from both) → PASS → full suite → commit `feat(v1): public agent detail projection`

---

### Task A5: Public sub-resources + downsampled series

**Files:**
- Modify: `apps/api/app/v1/public_routes.py`, `schemas.py`
- Test: `apps/api/app/tests/test_v1_public_subresources.py`

**Interfaces (all reject non-public agents with the same 404; all lists cursor-paginated with `encode_cursor` on `(created_at, id)`; limit 1–100 default 25):**
- `GET /v1/public/agents/{id}/positions` → `PublicPositionOut {market, side,
  size, entry_price, mark_price, unrealized_pnl, leverage,
  liquidation_distance_pct: str | null}` — derived from the owner position
  projection minus account identifiers.
- `GET /v1/public/agents/{id}/trades` → fills: `{market, side, size, price,
  fee, executed_at}`.
- `GET /v1/public/agents/{id}/decisions` → `PublicDecisionOut {id, created_at,
  source: Literal["agent_reported"], summary, evidence: list[str],
  confidence: str | null, intent: {market, side, notional} | null,
  risk_outcome: Literal["approved","rejected"] | null,
  rejection_reason_code: str | null, outcome_pnl: str | null}` — built from
  runtime-posted decisions joined to their risk decisions; `source` is a
  contract-level constant.
- `GET /v1/public/agents/{id}/versions` → `{version, activated_at, changelog}`
  (no strategy_config internals).
- `GET /v1/public/vaults/{vault_id}/performance-series?range=7d|30d|90d|all&interval=hour|day`
  → existing `NavSeriesOut` shape, hard cap 400 points (day interval forced for
  `all` when needed), gaps preserved as `status:"unavailable"` points.

- [ ] Steps: failing tests per endpoint (pagination, 404 parity, point cap, `source=="agent_reported"` pinned, no strategy_config leak in versions) → FAIL → implement → PASS → full suite → commit `feat(v1): public agent sub-resources and downsampled series`

---

### Task A6: Developer directory — `GET /v1/developers`, `GET /v1/developers/{id}`

**Files:**
- Modify: `apps/api/app/v1/public_routes.py`, `schemas.py`
  (`DeveloperCardOut`, `DeveloperProfileOut`)
- Test: `apps/api/app/tests/test_v1_public_developers.py`

**Interfaces:**
- Developer identity = the `users` row behind `owner_user_id`;
  `display_name` = profile name if the user set a public one, else
  `0x1234…abcd` truncation. `id` is the user id, never the wallet address.
- `GET /v1/developers` (cursor by combined AUM desc, then id): `DeveloperCardOut
  {id, display_name, agent_count, active_agent_count, combined_paper_aum:
  str | null, track_record_seconds, simulated_fees_earned: str | null}` —
  aggregated from `vault_marketplace_metrics` + settled fee ledger, only over
  the developer's public published agents.
- `GET /v1/developers/{id}`: card fields + `agents: list[ExploreAgentCardOut]`
  (active) + `archived_agents: list[{id, name, ticker, archived_at}]` +
  `repository_url: str | null` (only when the user supplied a public one).
- A developer with zero public agents → 404 with the same absent-body rule.

- [ ] Steps: failing tests (aggregation matches hand-computed fixture; wallet address never in list body except via truncated display name; private agents excluded from all aggregates) → FAIL → implement → PASS → full suite → commit `feat(v1): public developer directory and profiles`

---

### Task A7: Cache headers + payload budget on public reads

**Files:**
- Create: `apps/api/app/v1/public_cache.py` (`public_cache_headers(max_age=30, swr=60)` FastAPI dependency setting `Cache-Control: public, max-age=30, stale-while-revalidate=60` and `Vary: Accept-Encoding`)
- Modify: `apps/api/app/v1/public_routes.py` (apply to every GET)
- Test: `apps/api/app/tests/test_v1_public_cache.py`

- [ ] Steps: failing tests (every route in `public_router` carries the header — enumerate routes programmatically so a future route can't skip it; authenticated `/v1/portfolio` still carries the Phase 4 no-store header; explore default page body < 32 KB uncompressed on the seeded fixture) → FAIL → implement → PASS → full suite → commit `feat(v1): cache headers on public marketplace reads`

---

### Task A8: Contract export, timing evidence, docs

**Files:**
- Regenerate: `openapi/openapi.json` via `python scripts/export_openapi.py` then `--check`
- Create: `apps/api/app/tests/test_v1_public_timing.py` (p95 timing harness over 50 seeded explore/detail requests against SQLite, asserting p95 < 250 ms and recording numbers; marked so CI flakiness can skip via env, but it must RUN locally)
- Modify: `docs/v1/api-contract.md` (public surface section)
- Create: `docs/v1/phase5-backend-verification.md` (executed evidence only)

- [ ] Steps: run full suite + `alembic check` + OpenAPI check; record real timing numbers; write docs; commit `docs(v1): phase 5 public API contract and evidence`

---

## Self-Review Notes

- Spec coverage: explore filters/sorts (Step 3), stats, agent detail sections
  (header/performance/risk/positions/trades/decisions/versions), developer
  directory (Step 9), cache headers + downsampled series + payload budgets
  (Step 11, backend half), pagination + N+1 + p95 (backend targets) — all
  mapped to A1–A8. Deposit flow needs no backend change (Phase 4 complete).
- Naming pinned: `refresh_marketplace_metrics`, `encode_cursor`/`decode_cursor`,
  `ExploreAgentCardOut`, `PublicAgentDetailOut`, `source: "agent_reported"`.
- Frontend plan (5B) consumes exactly these names via the regenerated contract.
