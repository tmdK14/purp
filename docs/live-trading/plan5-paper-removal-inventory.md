# Plan 5 — Paper/Simulation Frontend Removal Inventory

The active consumer frontend (`apps/app`, the agent Launchpad) is currently a
**paper/simulation** product. Removing paper is therefore not a deletion but a
rebuild of these surfaces around the real `/v1/live` API. This inventory is the
authoritative removal checklist; a "no paper UI" test (see §Tests) enforces it.

> Test-only fixtures under `apps/app/test/**` legitimately reference "paper"/
> "simulation" (MSW comments) and are exempt — they must never become a runtime
> simulation mode. The removal scan ignores `apps/app/test/**`.

## apps/app (agent Launchpad — primary)
| File | Paper surface to remove/replace |
|---|---|
| `app/create/page.tsx` | `mode:"paper"`, "Running simulation", "strategy simulation", "paper runtime", "paper performance / No real funds" copy → replace with the staged live-agent creation flow (draft → strategy version → historical backtest → mandate → readiness → activation) |
| `app/page.tsx` (Explore) | `mode:"paper"|"shadow"|"live"`, "All performance shown here is simulated…", "Past paper performance…" banner → remove; show live agents only (or clearly-labeled historical backtests) |
| `components/agent-workspace.tsx` | the entire paper/shadow deploy selector (`mode:"paper"|"shadow"`, "Start paper trading", "Start shadow mode", simulated-fills copy) → replace with provisioning/activation gated by backend readiness |
| `components/decision-detail.tsx` | `decision.paper` badge → remove |
| `components/live-agent-view.tsx` | paper-mode branches → replace with authoritative dashboard projections |

## apps/web (consumer site — coordinated)
| File | Paper surface |
|---|---|
| `app/(app)/vaults/detail/page.tsx` | paper badge/ledger, "Deposits closed · paper only", "Paper fills marked at the tick price" → remove the vaults paper surface from consumer navigation or convert to a clearly-labeled historical, read-only research view |
| `lib/types.ts` | `paper:boolean`, `mode:"paper"|"shadow"|"live"`, `status:"paper"|"guarded_live"` → remove from shared types |
| `lib/launchpad.ts` | label maps `paper:"Paper trading"`, `forward_paper:"Forward paper test"`, `historical:"Historical simulation"` → remove paper/forward labels (keep a truthful "Historical backtest" label) |
| `lib/api.ts` | `deployAgent(mode?:"paper"|"shadow"|"live")`, `testRoute:"forward_paper"` → remove paper/shadow/forward params (the live surface is `@purp/client`) |
| `components/feed-table.tsx`, `components/market-table.tsx` | verify: any paper-performance columns/cards presented as current → remove or relabel historical |

## Also remove
- navigation entries that route to paper-only surfaces;
- any runtime mock data / environment switches that select paper execution;
- marketing copy presenting paper/shadow performance as current;
- rankings/performance cards that present paper performance as live.

## Historical backtests (retained, relabeled)
Historical backtests may remain **only** with prominent labels: historical data;
not live trading; not predictive; not a guarantee of future results. The backend
`LiveBacktestOut` already carries these truthful flags (`is_historical`,
`based_on_past_data`, `not_live_execution`, `not_a_prediction`, `not_a_guarantee`).

## Tests (to add during removal)
- `apps/app`: a Vitest source/bundle scan asserting no `mode:"paper"|"shadow"`,
  "simulation", "paper trading", or "No real funds" strings ship in the agent
  bundle (excluding `test/**`).
- `apps/web`: the same scan for the agent-related shared `lib` + any consumer
  paper surface retained as historical must carry the required labels.
- The post-build `scripts/scan-bundle-secrets.mjs` already guards secrets; a
  companion `scan:no-paper` script enforces this inventory in CI.

## Status
Inventory complete. Removal + replacement is executed as part of the live-agent
feature build (creation, dashboard, etc.), because these files ARE the paper
product. Not yet executed.
