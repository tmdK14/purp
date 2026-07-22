# purp.win

**Everything perps. Discover. Compare. Execute.**

Purp ranks perpetual-futures markets across a dozen venues by *objective trading
conditions*, tells you which venue is cleanest to act on, and forward-records
agent-run paper vaults that mirror the consensus of skilled on-chain traders.

It is a **market-intelligence, routing and execution layer** — **not** a
price-prediction tool, and **not** financial advice.

Live: <https://purp.win>

## The site today

| Route | What it is |
|---|---|
| `/` | Landing — near-black hero, one pink glow, links into the app |
| `/feed` | **Hot Right Now** — ranked opportunity cards/table with bucket tabs |
| `/screener` | Full dense screener for power users (filters + sorting) |
| `/markets/detail?id=…` | Market breakdown: intelligence, venue routing, order ticket, charts |
| `/vaults` | **Agent Vaults** — the paper-vault index |
| `/vaults/detail?id=…` | One vault: position, candles, drivers, forward record |
| `/execution` | Built and routable, hidden from the nav for now |
| `/pre-ipo` | Legacy URL; redirects to `/feed?bucket=pre_ipo` |

**Feed buckets:** Hot · Movers · Cleanest · OI Expansion · Crowded Longs ·
Crowded Shorts · High Risk · Pre-IPO.

Pre-IPO is not a ranking bucket — it swaps the dataset to the private-company
asset class (trade.xyz HIP-3, Coinbase Intl, Bitget, Kraken Futures, each
filtered to a curated allowlist) and ranks by raw activity. It never mixes with
the crypto feed.

Responsive throughout: cards on mobile (the dense table doesn't even mount),
table on desktop. Dark trading-terminal styling; copy stays descriptive (hot /
clean / crowded / OI expansion) — never buy/sell/long-now.

## Scoring

Every market gets two headline scores, computed **cross-sectionally** (percentile
ranked against the whole collected universe, so BTC and a microcap alt are scored
fairly):

| Score | Meaning | Driven by |
|-------|---------|-----------|
| **Market Quality** | How clean / tradable the market is | tight spread, deep book, healthy volume, stable mark/index, neutral funding, data reliability |
| **Opportunity / Interest** | Whether something interesting is happening *now* | OI expansion, volume spikes, funding distortion, basis divergence, volatility expansion |

- **Liquidity** = 40% spread (inverse) + 30% depth±10bps + 20% depth±50bps + 10% book balance
- **Quality** = 30% liquidity + 20% activity + 15% structure + 15% funding + 10% (calm) volatility + 10% data reliability
- **Interest** = 25% OI expansion + 20% volume expansion + 15% funding distortion + 15% basis distortion + 10% volatility expansion
- **Feed rank** = `0.70·interest + 0.20·quality + 0.10·data_reliability`, with
  penalties (low quality, wide spread, missing metrics) and exclusions (dead
  markets; extreme thin liquidity only surfaces under *High Risk*).

Missing components are dropped and remaining weights renormalized, so partial
data never crashes the app or unfairly tanks a score.

Because percentile scores move whenever *other* markets move, the published score
is **EMA-smoothed** across passes (`PURP_SCORE_SMOOTHING_ALPHA`, default 0.3) —
raw percentiles read as random flicker and erode trust.

Change signals (OI change, volume change) are measured over a **fixed 1h
horizon**, not the collection cadence. A market without that much history reports
*no change* rather than a mislabeled 30-second delta.

`basis_bps = (mark - index)/index * 10000` · `spread_bps = (ask - bid)/mid * 10000` ·
`annualized_funding = rate * (24/interval_h) * 365`

## Routing: which venue to trade it on

The market-detail page puts routing intelligence **above** the charts: the
intelligence summary, the single best venue by **Execution Score**, the full
same-asset venue comparison, and a pre-trade execution preview
(slippage/funding/liquidity/crowding notes plus honest warnings).

```
35% liquidity · 20% spread · 15% depth · 10% funding sanity · 10% quality · 10% data reliability
```

with heavy penalties for **stale data** (frozen data never routes a live trade),
mild for **missing order book**, and for **extreme funding**. Spread and depth are
ranked *relative to the other venues for that asset*, since that is the routing
question.

Every venue option carries a **confidence flag**: when the score rests on thin
data the UI says *"Verify before routing"* instead of presenting the number as
authoritative. Trade links are **verified** deep links where the venue publishes a
stable market-URL format; venues without one fall back to *"Open venue"* rather
than a fabricated link. Same-asset markets group by a canonical base asset
(`hyperliquid:SOL-PERP`, `bybit:SOLUSDT`, `okx:SOL-USDT-SWAP` → `SOL`).

## Agent Vaults

A vault mirrors the **consensus positioning of a curated cohort of skilled
Hyperliquid and Lighter accounts**, sized and bounded by Purp. Every six hours
Purp rebuilds a 76-account candidate roster from Hyperliquid's public leaderboard
and Lighter's public recent-trade/account feeds; every ~30 minutes it reads public
positions, fills, cash flows, and equity, scores each account on a forward-only
copyability metric, and keeps only qualified accounts in the cohort. For each coin
the cohort holds, eligible accounts cast a direction vote weighted by skill and conviction;
those votes combine into one allocation in `[-1, +1]`. Enough independent agreement
and the vault takes the allocation, otherwise it sits in cash. It is then marked
to market on the venue with the cheapest modeled execution, net of funding and
trading costs.

Nothing about direction is hand-set. The cohort decides long or short in real
time — the vault is **agentic by design**.

> **Status: paper only.** Every shipped vault is `status = "paper"`. It forward-
> records a simulated NAV against a buy-and-hold baseline and **accepts no
> deposits and places no real orders.** The execution engine exists and is
> tested; nothing currently turns a vault allocation into an order.

Full reference: [`docs/VAULTS.md`](docs/VAULTS.md).

## Venues

Each venue is a `BasePerpAdapter` plugin that normalizes its API into one internal
shape (`NormalizedSnapshot`). The rest of the system never sees venue-specific
payloads, so adding a venue is one new adapter — no changes to scoring, storage,
or the UI.

**Enabled by default:** `bybit`, `hyperliquid`, `dydx`, `aster`, `lighter`,
`variational`, `trade-xyz`, `coinbase-intl`, `bitget`, `kraken-futures`.

**Implemented but off:** `binance` (our proxy blocks financial targets by
category, so it only ever 403s) and `drift` (its data API WAF-blocks datacenter
IPs). Re-enable either via `PURP_ENABLED_VENUES` once a capable proxy is
configured.

**Trust guard:** when a venue returns no live data, Purp **skips it**. Synthetic
fallback prices are dev-only and must be opted into with
`PURP_ALLOW_MOCK_FALLBACK=true`; they must never be enabled in production.
Delisted/halted markets deactivate after `PURP_INACTIVE_MARKET_AFTER_HOURS` and
reactivate automatically on relisting.

## Architecture

```
purp/
  apps/
    api/                  FastAPI backend (Python)
      app/
        main.py           app + /health + /health/venues + /jobs/*
        config.py         env-driven settings (PURP_* vars)
        database.py       SQLModel engine (SQLite locally, Postgres in prod)
        models.py         venues, markets, *_snapshots, scores, alerts, wallets,
                          vaults, execution intents, strategy listings
        api/              markets · venues · assets · alerts · agent · auth ·
                          wallets · execution · marketplace
        collectors/       one adapter per venue (the router layer)
        services/         metrics, scoring, opportunities, explanations,
                          normalizer, asset_normalizer, execution_scoring,
                          venue_comparison, trade_links, order_intent,
                          wallet_scoring, vault_selection, vault_candles,
                          retention, auth, marketplace
        jobs/             collection, wallet intelligence, execution sync, janitor
        tests/            metric, scoring, routing, vault + execution tests
    web/                  Next.js 14 + TypeScript + Tailwind (static export)
      app/                landing + (app)/ feed · screener · markets · vaults
      components/         feed cards/table, regime strip, venue comparison,
                          order intent panel, charts, navbar, shimmer button
      lib/                api client + types + formatters
  packages/shared/        shared constants (tags, score tiers, venue roadmap)
  contracts/robinhood-vaults/   testnet-first, unaudited queued-vault scaffold
  docs/                   VAULTS.md · OPERATIONS.md · session logs
```

## Data flow

```
collectors (10 venues)
   -> normalizer (derive basis, spread, imbalance; write snapshots)
   -> scoring (percentile-rank the universe; EMA-smooth; reweight if data missing)
   -> explanations (reason strings + status tags + deduped alerts)
   -> Postgres (SQLite locally)
   -> FastAPI (cached reads) -> Next.js
```

Two collection cadences: a **fast pass** every
`PURP_FAST_COLLECT_INTERVAL_SECONDS` (30s — bulk tickers only: price, funding, OI,
volume) and a **full pass** every `PURP_COLLECT_INTERVAL_SECONDS` (300s — adds
per-symbol order books and rescoring). The feed silently re-pulls every 30s.

## Prerequisites

- Python 3.11+ (tested on 3.14)
- Node.js 18+ (tested on 24)

## Run the backend

```bash
cd apps/api
python -m venv .venv
# Windows: .\.venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

uvicorn app.main:app --reload --port 8000
```

- Health: <http://localhost:8000/health> · per-venue: `/health/venues`
- API docs: <http://localhost:8000/docs>

The versioned agent-vault foundation is exposed below `/v1`; runtime-facing
contracts live below `/v1/runtime`. Phase 1 is paper/shadow only: restricted and
public live trading remain disabled by default. Schema changes are owned by
Alembic, so deployed environments must run `python -m alembic upgrade head`
from `apps/api` before starting a new release.

The checked-in API contract is `openapi/openapi.json`. Regenerate it after API
changes, or verify that it is current in CI:

```bash
python scripts/export_openapi.py
python scripts/export_openapi.py --check
```

Tables auto-create on startup (SQLite file `purp.db` by default), and collection
**auto-runs on boot** (`PURP_AUTO_COLLECT=true`), so the screener populates
itself. To force a pass:

```bash
curl -X POST http://localhost:8000/jobs/collect            # background (UI "Refresh data")
python -m app.jobs.collect_snapshots                       # CLI, one pass
python -m app.jobs.collect_snapshots --loop 60             # CLI, every 60s
```

History-dependent metrics (OI change, volume change, realized volatility, charts)
improve as snapshots accumulate; before then the UI says *"Not enough historical
data yet"* rather than inventing a number.

## Run the frontend

```bash
cd apps/web
npm install
npm run dev
```

Open <http://localhost:3000>. Set `NEXT_PUBLIC_API_BASE_URL` if the backend isn't
on `localhost:8000`.

## Tests

```bash
cd apps/api
pytest -q
```

The suite includes OpenAPI drift, migration upgrade/downgrade/upgrade,
fixed-precision financial schema, lifecycle transition, feature flag,
idempotency, and secret-storage checks.

## Deployment

**Frontend → Cloudflare Pages.** The web app is a static export
(`output: "export"` → `apps/web/out/`), served as plain static assets with all
data fetched client-side. The `purp-win` Pages project is **Git-connected**:
every push to `main` builds and deploys in Cloudflare's CI.

Dashboard settings (Workers & Pages → the `purp-win` project):

- Repository `tmdK14/purp`, production branch `main`
- Framework preset: Next.js (Static HTML Export) · Root directory `apps/web`
- Build command `npm run pages:build` · Output directory `out`
- Env (Production + Preview): `NEXT_PUBLIC_API_BASE_URL`, `NODE_VERSION`

> ⚠️ **Footgun:** `NEXT_PUBLIC_*` is inlined at build time. If it's *unset* the
> bundle silently falls back to `http://localhost:8000`, and the deployed site
> then fetches from each *visitor's own* machine — which Chrome surfaces as a
> scary Private Network Access prompt, and no data loads.
> [`apps/web/.env.production`](apps/web/.env.production) pins the production API
> URL precisely to prevent this. After any build, sanity-check with
> `grep -rl localhost:8000 out` (should be empty).

Manual deploys are only for out-of-band hotfixes:

- `npm run pages:build` — static build into `out/`
- `npm run pages:preview` — serve the build via `wrangler pages dev out`
- `npm run pages:deploy` — build + `wrangler pages deploy out`

**Backend → Railway** (FastAPI + Postgres + a persistent volume). Cloudflare Pages
cannot run it. Railway injects `DATABASE_URL`, which the config adopts
automatically when `PURP_DATABASE_URL` is unset.

**CORS:** production origins (`purp.win` + subdomains, `purp-win.pages.dev` +
preview subdomains) are matched by `PURP_CORS_ORIGIN_REGEX` and work without any
env var set. Add extra exact origins via `PURP_CORS_ORIGINS`.

## Storage & retention

Railway bills storage used, and a full volume is the failure mode that has
actually taken the feed down — deceptively, since every venue reports healthy and
the UI keeps serving stale rows behind a "Delayed" badge. A **janitor** runs at
startup before the first write and every `PURP_RETENTION_INTERVAL_SECONDS`,
independently of collection (a failing collector must never stop retention).

| What | Default | Why |
|---|---|---|
| `PURP_SNAPSHOT_RETENTION_DAYS` | `2` | ~10x the deepest chart read |
| `PURP_SNAPSHOT_RETENTION_PER_MARKET` | `1500` | the cap that actually binds at 30s cadence |
| `PURP_ALERT_RETENTION_HOURS` | `12` | alerts are derived + re-emitted; only ~100 rows are read |
| `PURP_ALERT_DEDUPE_SECONDS` | `3600` | a standing tag fires once, not every pass |
| `PURP_WALLET_HISTORY_DAYS` | `120` | scoring saturates at 90 days |
| `PURP_VACUUM_AFTER_PRUNE` | `true` | on Postgres a DELETE only marks tuples dead |

Runbook for a stale feed: [`docs/OPERATIONS.md`](docs/OPERATIONS.md).

## Performance

- **Set-based reads** — "latest snapshot/orderbook/score per market" loads in a
  handful of window queries instead of an N+1 over thousands of markets (cold
  `/markets` went ~4.5s → ~0.5s).
- **In-memory row cache** — refreshed right after each collection, so `/markets`,
  `/markets/opportunities` and `/markets/regime` serve from RAM.
- **Vault detail cached 30s** with a warm-keeping refresh, after batching the
  driver queries that made it a 20s load.
- **SQLite tuned** for local dev — WAL + `synchronous=NORMAL` + composite
  `(market_id, timestamp)` indexes.

> Tick-level realtime (exchange websockets into a live store) is the next step;
> today's freshness is collection cadence + instant cached reads.

## Environment variables

See [`.env.example`](.env.example) for the full annotated list. Backend vars are
prefixed `PURP_`. The most load-bearing:

| Var | Default | Purpose |
|-----|---------|---------|
| `PURP_DATABASE_URL` | `sqlite:///./purp.db` | DB URL (Railway's `DATABASE_URL` adopted if unset) |
| `PURP_ENABLED_VENUES` | 10 venues (above) | enabled connector slugs |
| `PURP_MAX_MARKETS_PER_VENUE` | `0` (unlimited) | markets per venue per pass |
| `PURP_ORDERBOOK_TOP_N` | `250` | books fetched only for the top-N most liquid pairs |
| `PURP_ALLOW_MOCK_FALLBACK` | `false` | dev-only synthetic data; never in production |
| `PURP_ADMIN_TOKEN` | *(unset)* | required for admin `/jobs/*`; unset disables them |
| `PURP_EXECUTION_ENABLED` | `false` | live order sending is an explicit opt-in |
| `PURP_AGENT_KEY_PEPPER` | *(unset)* | HMAC pepper for runtime credential digests; required for runtime auth |
| `PURP_AGENT_KEY_PEPPER_VERSION` | `1` | current pepper version; previous versions stay verifiable during rotation |
| `PURP_RUNTIME_REQUIRE_REDIS` | `false` | multi-worker runtime traffic refuses to start without distributed rate limiting |
| `PURP_RUNTIME_PROTOCOL_SUPPORTED` | `2.0` | readiness-staleness baseline only — **does not** configure which protocol versions authenticate |
| `PURP_RUNTIME_SDK_SUPPORTED` | `0.2.0` | readiness-staleness baseline only — **does not** configure which SDK versions authenticate |
| `PURP_HTTP_PROXY` | *(unset)* | outbound proxy for venue-blocked cloud IPs |
| `PURP_WALLET_DISCOVERY_INTERVAL_SECONDS` | `21600` | refresh the live Hyperliquid/Lighter roster every six hours |
| `PURP_WALLET_DISCOVERY_LIMIT` | `76` | total active discovered accounts (60 Hyperliquid + 16 Lighter by default) |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8000` | backend URL for the browser |

## API

**Markets & routing**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/health`, `/health/venues` | service + per-venue collection status, janitor state |
| GET | `/venues` | configured venues |
| GET | `/markets/opportunities` | ranked feed (`bucket`, `limit`, `asset_class`) |
| GET | `/markets/regime` | regime summary (scanned, hot, crowded, thin, OI expansion) |
| GET | `/markets` | full screener (`venue`, `asset`, `min_quality`, `min_interest`, `market_type`, `hide_dead`, `sort_by`) |
| GET | `/markets/top` | top ranked markets |
| GET | `/markets/{id}` | detail (`id` = numeric or `venue:symbol`, e.g. `bybit:SOLUSDT`) |
| GET | `/markets/{id}/metrics` · `/score` · `/funding` · `/open-interest` · `/orderbook` | time series |
| GET | `/markets/best-venues` | best venue per base asset across the universe |
| GET | `/markets/{id}/venue-comparison` | same-asset venues ranked by Execution Score |
| GET | `/markets/{id}/execution-preview` | pre-trade intelligence panel |
| POST | `/markets/{id}/order-preview` | order-ticket preview (no order is placed) |
| GET | `/assets/{base_asset}/venues` | every venue carrying a base asset, ranked |
| GET | `/trade-links/{id}` | resolve a market's external venue link |
| GET | `/alerts` | recent market alerts |

**Agent contract**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/agent/capabilities` | typed autonomous-client contract + safety invariants |
| GET | `/agent/markets` | machine-readable feed with execution confidence + warnings |
| POST | `/agent/markets/{id}/plan` | deterministic sizing + policy validation; never places an order |

**Wallet intelligence & vaults**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/wallets/leaderboard` | forward-observed wallet skill leaderboard |
| POST | `/wallets/observations` · `/wallets/{id}/score` | *(admin)* record an observation, rescore |
| POST | `/cohorts` | *(admin)* define a wallet cohort |
| GET | `/paper-vaults` | public paper-vault state and performance |
| POST | `/paper-vaults` · `/paper-vaults/{id}/tick` | *(admin)* create, mark and rebalance without lookahead |
| GET | `/marketplace/strategies` · `/{id}` · `/{id}/detail` · `/{id}/candles` | strategy cards, returns vs benchmark, drawdown, OHLC |
| POST | `/marketplace/strategies` | *(admin)* publish with an explicit fee schedule |

**Auth & execution**

| Method | Path | Description |
|--------|------|-------------|
| POST | `/auth/nonce` · `/auth/verify` · GET `/auth/me` | wallet-signature sessions (only token hashes stored) |
| POST | `/execution/accounts` | *(admin)* register a pre-approved account by env-var key reference |
| GET | `/execution/accounts` · `/execution/intents` · `/intents/{id}/fills` | auditable execution history |
| POST | `/execution/intents/{id}/sync` | reconcile against public venue state |

**V1 agent vaults — owner (wallet-authenticated)**

| Method | Path | Description |
|--------|------|-------------|
| POST | `/v1/agents` | transactionally create the agent + version 1 + paper vault + risk limits + draft deployment |
| GET · PATCH | `/v1/agents/{id}` | read / edit the agent identity |
| GET · POST | `/v1/agents/{id}/versions` · POST `/versions/{vid}/activate` | immutable-after-activation versions |
| GET · POST | `/v1/agents/{id}/deployments` · POST `/pause` · `/resume` | deployment lifecycle |
| POST · GET | `/v1/agents/{id}/keys` | issue a show-once runtime credential; list metadata only |
| POST | `/v1/agents/{id}/keys/{kid}/rotate` · `/revoke` | rotate (revokes the predecessor) or revoke |
| POST | `/v1/agents/{id}/api-keys…` | **deprecated** Phase 1 adapter, retained through `0.2.x` |
| GET | `/v1/agents/{id}/readiness-runs` · `/{run_id}` | immutable readiness history + derived `CURRENT`/`STALE` validity |
| POST · GET | `/v1/agents/{id}/stream-ticket` · `/events` | one-minute single-use SSE ticket, then the event stream |
| POST · GET | `/v1/agents/{id}/vaults` · `/v1/vaults/{id}` · `/state` · PUT `/risk-limits` | paper vault + platform-owned risk limits |

**V1 custom runtime (agent-key authenticated, paper only)**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/v1/runtime/capabilities` | protocol/SDK compatibility, effective scopes, `execution_enabled: false` |
| GET | `/v1/runtime/context` | agent, deployment, vault, NAV, positions, risk limits, flags, close-only/stop |
| POST | `/v1/runtime/heartbeat` | boot ID + monotonic sequence health; drives `running → degraded → disconnected` |
| GET | `/v1/runtime/market-data` · `/positions` · `/risk-limits` | normalized cached reads, bounded to vault-allowed markets |
| POST | `/v1/runtime/decisions` · `/logs` | untrusted, bounded, redacted agent claims and log batches |
| POST | `/v1/runtime/trade-intents` | schema-validated **structural record**; creates no order and no risk decision |
| POST | `/v1/runtime/readiness-runs` · `/{run_id}/finalize` | server-attested readiness evidence; the runtime never decides the outcome |

Runtime keys have the syntax `purp_(test|live)_<11 base64url chars>_<43 base64url
chars>`, are shown once, are stored only as a prefix plus an HMAC-SHA-256 digest
under a versioned pepper, have immutable scopes, and are permanently bound to one
deployment. Wallet and runtime authentication are separate systems — neither
principal substitutes for the other. Every runtime request sends
`X-Purp-Protocol-Version`, `X-Purp-SDK-Version`, `X-Purp-Runtime-Version`, and
`X-Purp-Agent-Version`; compatibility is pair-exact (`2.0`/`0.2.0` supported,
`1.0`/`0.2.0` deprecated, everything else HTTP 426). That pair table is
hardcoded in `apps/api/app/v1/compatibility.py` and is not configurable:
`PURP_RUNTIME_PROTOCOL_SUPPORTED` and `PURP_RUNTIME_SDK_SUPPORTED` are read only
by readiness staleness evaluation (`apps/api/app/v1/readiness.py`), where a run
whose recorded versions differ from the configured values is marked `STALE` with
a `protocol_policy_changed` or `sdk_policy_changed` reason. Changing them does
not admit or reject any runtime. Full contract:
[`docs/v1/runtime-protocol.md`](docs/v1/runtime-protocol.md).

**Jobs**

| Method | Path | Description |
|--------|------|-------------|
| POST | `/jobs/collect` | fire-and-forget collection (UI "Refresh data"; cooldown-guarded) |
| GET | `/jobs/collect/status` | background collection status + last result |
| POST | `/jobs/collect-once` | *(admin)* synchronous collection + scoring pass |
| POST | `/jobs/retention-once` · `/jobs/vacuum-full` · GET `/jobs/storage` | *(admin)* janitor + storage visibility |
| POST | `/jobs/wallet-intelligence-once` · `/jobs/execution-sync-once` | *(admin)* force a loop pass |

Live order sending stays disabled unless `PURP_EXECUTION_ENABLED=true`. Optional
Hyperliquid/Lighter signer dependencies live in
`apps/api/requirements-execution.txt`; Lighter accounts additionally need their
account index and API-key index. Keys are never persisted — accounts store only
the *name* of a `PURP_EXECUTION_KEY_*` environment variable.

## Known limitations

- **No Binance, no Drift** in the live universe (proxy / WAF blocks — see Venues).
- **Aggressor / taker-flow** weight is not populated; it is reweighted out.
- **Warm-up:** change metrics and charts are partial until enough snapshots exist.
- **Vaults are paper.** No deposits, no real orders, no custody.
- **The custom runtime is paper-only.** A `/v1/runtime/trade-intents` submission
  is a structural record; it never creates a risk decision, order, fill,
  position, money movement, or public performance.
- Percentile scoring is relative to the *currently collected* universe.
- The `contracts/robinhood-vaults/` scaffold is **testnet-first and unaudited**,
  and is never deployed by the application automatically.

## Next

1. Tick-level realtime via exchange websockets.
2. Real taker-flow to populate the missing interest component.
3. Rolling baselines (z-scores vs each market's own history) alongside
   cross-sectional percentiles.
4. Bridging vault allocations to the execution engine (the one remaining gap).
5. Alerts delivery (websocket / webhook) and a saved-watchlist view.
6. Per-venue slippage curves from full-depth book walks.

---

*Language note: purp.win describes markets as "active", "crowded", "clean",
"thin", "basis divergence", "OI expansion" — never "buy", "short", "guaranteed",
or "prediction". It is a ranking and intelligence layer, not advice.*
