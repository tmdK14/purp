# Plan 5 — Paper / simulated-live removal (executed)

This records the approved removal of paper-trading and simulated-live runtime
references from the Purp frontend apps (`apps/app`, `apps/web`). Live features
are rebuilt separately, after this removal, and are out of scope here.

## Gates (all passing)

- `node scripts/scan-no-paper.mjs` → exit 0 (no prohibited paper/simulated-live
  runtime references).
- `cd apps/app && npx tsc --noEmit` → exit 0.
- `cd apps/web && npx tsc --noEmit` → exit 0.

## Routes converted to intentional "unavailable — rebuilding for live" states

The legacy paper Launchpad routes now render a short, truthful "unavailable"
page. The routes are kept (not deleted) so old URLs resolve to an intentional
state instead of a 404. All three-panel workspace / explore / create / public
detail logic and their paper copy were removed from these entry points.

- `apps/app/app/create/page.tsx` — was: agent creation form deploying with
  `mode: "paper"`, "Running simulation", "Paper" preview, "paper performance /
  No real funds" copy. Now: static "Agent creation is unavailable" page.
- `apps/app/app/page.tsx` (Explore) — was: public listing with
  `mode: "paper" | "shadow" | "live"`, `mode: "paper"` vault rows,
  "All performance shown here is simulated…", "Past paper performance…", and
  "{mode} sandbox" labels. Now: static "Explore is unavailable" page.
- `apps/app/app/agent/page.tsx` — was: public agent detail using
  `agent.mode` ("{mode} managed sandbox") and a "Paper equity" metric.
  Now: static "Agent profiles are unavailable" page.
- `apps/app/app/agents/page.tsx` — was: the workspace host that deployed/ran
  agents. Now: static "The workspace is unavailable" page.

## Components — paper branches stripped (kept for the future live rebuild)

- `apps/app/components/agent-workspace.tsx` — removed the paper/shadow deploy
  selector (`useState<"paper" | "shadow">`, the `ModeOption` picker, "Start
  paper trading" / "Start shadow mode", the "Live · not available" gate copy).
  `DeployPanel.onDeploy` is now `(idempotencyKey: string) => void` and deploys
  without a mode argument. The header mode badge no longer branches on
  paper/shadow; it shows a single "Live · real capital at risk" pill only when a
  deployment is active.
- `apps/app/components/live-agent-view.tsx` — removed the paper banner branch
  and every `deployment.mode === "paper"` comparison ("Paper trading — no
  capital at risk", "simulated" subtext, `Equity ({deployment.mode})`). The
  banner is now live-only.
- `apps/app/components/decision-detail.tsx` — removed the `decision.paper`
  "Paper" badge.

## Shared lib (`apps/web/lib`) — fields / unions removed

- `apps/web/lib/types.ts`
  - `StrategyMarketplace`: removed `paper: boolean`; status union
    `"paper" | "guarded_live" | "paused" | "closed"` → `"guarded_live" |
    "paused" | "closed"`.
  - `AgentStatus`: removed `"paper"`.
  - `AgentControls`: removed `mode?: "paper" | "live"`.
  - `TestType`: `"historical" | "replay" | "forward_paper"` →
    `"historical" | "replay"`.
  - `ExploreAgent`: removed `mode: "paper" | "shadow" | "live"`.
  - `AgentPosition`: removed `paper: boolean`.
  - `AgentDeployment`: `mode: "paper" | "shadow" | "live"` → `mode: "live"`.
  - `AgentDecision`: removed `paper: boolean`.
- `apps/web/lib/launchpad.ts`
  - `STATUS_LABEL` / `STATUS_TONE`: removed the `paper` entry.
  - `TEST_LABEL`: removed `forward_paper`; `historical` relabelled
    "Historical simulation" → "Historical backtest"; `replay` → "Replay
    backtest".
  - `TEST_BLURB`: removed `forward_paper`; blurbs reworded to "historical",
    "not live", "not predictive".
- `apps/web/lib/api.ts`
  - `deployAgent` body `mode?: "paper" | "shadow" | "live"` → `mode?: "live"`.

## Consumer reframed to historical, read-only research

- `apps/web/app/(app)/vaults/detail/page.tsx` — the consensus vault detail no
  longer presents paper forward performance as live:
  - status badge now shows a fixed "Historical" label (removed `s.paper`).
  - the "Deposits closed · paper only" banner → "Historical research · not live
    trading · not predictive · not a guarantee of future results".
  - trade-ledger caption "Paper fills marked at the tick price…" → "Historical
    fills marked at the tick price · realized PnL vs. average entry · not live
    and not predictive".
  - two internal comments reworded from "paper trade(s)" to "historical".

## Files inspected and left unchanged (no paper references found)

- `apps/web/components/feed-table.tsx`, `apps/web/components/market-table.tsx`,
  `apps/web/app/(app)/vaults/page.tsx` — no paper-performance columns/cards.
- `apps/app/app/my-agents/page.tsx`, `apps/app/app/new/page.tsx`,
  `apps/app/app/network/page.tsx` — no references to the removed fields.

## Out of scope / untouched

- `apps/api/**`, `packages/**`, `services/**`, `alembic/**`, `openapi/**`.
- `apps/app/lib/live/**`, `apps/app/lib/purp.ts`, `apps/app/features/**`,
  `apps/app/app/providers.tsx`, `apps/app/app/layout.tsx`, `apps/app/test/**`.
- `scripts/scan-no-paper.mjs` (the gate itself).
- The generated client schema (`packages/purp-client/src/generated/schema.ts`)
  still contains a `paper_balances` accounting enum; it is API-generated and
  outside the scanned frontend surface.

## Integration note

The existing live-trading tests (`apps/app/test/**`, ~15 tests) and live code
(`apps/app/lib/live/**`, `apps/app/features/**`) were verified by inspection to
reference none of the removed paper fields. They could not be executed inside
the isolated worktree because that worktree predates the built `@purp/client`
package and vitest aliasing; the coordinator should run
`cd apps/app && npx vitest run` on the integrated tree to confirm.
