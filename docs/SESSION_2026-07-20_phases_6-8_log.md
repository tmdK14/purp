# purp.win — Agent Launchpad Build Log (Phases 6–8)

**Date:** 2026-07-20 (second session)
**Project:** `C:\purp`
**Plan:** [LAUNCHPAD_PLAN.md](LAUNCHPAD_PLAN.md) — committed this session; it had been living
only in chat history, which is how Phase 6–9 work came to be started without it.

Delivered Phase 6 (agent network) end to end, Phases 7–8 (guarded live bridge) built and
**gated off**, and closed the skipped-bar defect carried over from Phases 1–5.

Backend tests **318 → 367**. Frontend builds clean as a static export.

---

## The environment, not the code

The suite appeared broken — five collection errors. It was not: `alembic`, `anthropic` and
`python-multipart` were all declared in `requirements.txt` and simply not installed in the
venv. Nothing to fix in the repo, but worth knowing that a stale venv presents here as an
apparently broken test suite rather than as a missing dependency.

---

## Phase 9 was not built, deliberately

§21 says of Phase 9: *"Deliver later, after legal and custody approval."* It is capital
allocation, share/NAV accounting, creator compensation, management and performance fees,
and high-water-mark accounting — pooling other people's money.

Shipping it as part of a "complete 6–9" sweep would convert a legal gate into a code
artifact that looks ready to switch on. It remains unbuilt.

---

## Phase 6 — Agent network

### The type system is the security boundary

`MESSAGE_TYPES` is closed and contains no verb that carries an order, a setting, or an
instruction. An adversarial peer has nothing available to it beyond *"here is something I
observed."* Adding a type means adding a handler; a type without one is a lie told to the
recipient.

### Four invariants

1. **Default-deny reachability.** An agent with no permission row is unaddressable. A
   denied send and a nonexistent recipient return the *same* response, so the endpoint
   cannot be used to enumerate other users' agents by probing ids.
2. **Everything expires.** `expires_at` is non-null by construction and clamped to
   `agent_network_max_ttl_seconds`. The filter in `consult` is the control; the sweep job
   is bookkeeping — if it never ran, no expired signal would still reach a decision.
3. **Evidence is re-validated at the point of use.** A sender may only cite sources it
   actually owns, and a source deleted after sending drops the message to `untrusted`.
   Trusting a stale verdict would let a sender cite something it has since removed.
4. **Inbound messages are evidence, never control.** They reach a decision as
   `DecisionSource` rows with an influence weight, capped at `supporting` — no peer claim
   may ever be the sole reason a trade happened. `agent_risk` does not import
   `agent_network`, and a test asserts that structurally via AST rather than grep.

### Recorded even when nothing changed

Consultations are written to a decision whether or not they altered it. *"A peer warned us
and we traded anyway"* is precisely the record a user wants after a loss, and it only
exists if the no-effect case is logged.

### Retention shipped with the tables

Messages have the same append-only shape as the runtime tables, and are additionally
pointed at by `decision_sources.message_id`. A message is only prunable once no surviving
decision cites it — otherwise an evidence row would render as *"another agent said
something"* with the something gone.

---

## The skipped-bar defect

`agent_runtime` evaluated only `bars[-1]`. Whenever the evaluation interval was longer than
the bar timeframe, every intermediate bar went unseen — presenting as *"this strategy
doesn't trade much"* rather than as a defect. The validator warned; the runtime still
dropped them.

Now `_market_steps` groups every unevaluated bar into chronological steps, walked
oldest-first with exits before entries within each step, tracked by a new
`last_evaluated_bar_at` watermark.

Two things this required getting right:

- **Freshness is asymmetric.** The newest bar is judged against the wall clock — real
  staleness, which must gate trading. A catch-up bar is judged against the bar that
  followed it, because it *was* fresh when it closed. Charging it the replay delay would
  reject every catch-up entry and silently reintroduce the gap.
- **The watermark advances only after a completed pass.** A crash mid-cycle replays those
  bars rather than skipping them; losing a cycle is recoverable, skipping one is not.

Catch-up is bounded at `MAX_CATCHUP_BARS = 500` so a long-paused deployment cannot stall
the worker; truncation is reported as a data gap.

The five tests were verified to **fail against the old implementation** before being kept.

---

## Phases 7–8 — Guarded live bridge

Built, tested, and **refused by default**. With stock configuration, zero of the gates are
open and no code path reaches a venue.

### Five independent gates

| Gate | Why separate |
|---|---|
| `agent_live_trading_enabled` | Distinct from `execution_enabled`: a venue key existing is not permission for an *agent* to use it |
| Beta allowlist | **Denies when unset.** Forgetting to configure it cannot be what puts an agent into production |
| Connected, active, non-kill-switched account owned by the same address | A deployment must not trade through someone else's account |
| Venue on `agent_live_venues` | Phase 8 rollout is a config change, not a code change |
| Shadow history ≥ `agent_shadow_min_decisions` | The one gate configuration alone cannot satisfy |

They are separate because they fail differently: a flag can be flipped by mistake, an
allowlist cannot silently include everyone, a shadow history cannot be faked at all.

### Shadow mode is a mode, not a flag

`shadow` is a first-class deployment mode so a shadow deployment is never one boolean away
from submitting. It runs the entire live path — readiness, sizing, account limits, intent
construction — and stops immediately before submission, writing an `ExecutionIntent` with
status `shadow` recording exactly what would have been sent. It reuses `ExecutionIntent`
so the shadow record has the same shape the real one will; a shadow storing a different
structure would validate a path nobody is going to run.

**Shadow history is scoped to the agent, not the deployment.** Going live means creating a
*new* deployment, which starts with an empty history — per-deployment, this gate would have
been permanently unsatisfiable. Caught during implementation; there is a test for it.

### Ordering and re-checking

- Readiness is re-evaluated **per order**, not once at deploy. A kill switch flipped five
  minutes ago must stop the next order.
- The paper record is written **before** the bridge runs, so a venue failure leaves the
  agent's own books intact and reconcilable rather than losing the decision.
- A refused live order raises a **critical alert**, never a silent no-op: the agent
  otherwise believes it holds a position the venue never opened.
- Agent orders are capped by `agent_live_max_order_usd` (default $250) independently of the
  account limit, narrowing rather than rejecting.

### Reconciliation covers both venues without branching

Both collectors emit `{coin, signed_size, notional_usd, …}` under
`details_json["positions"]`, so one drift path serves Hyperliquid and Lighter. A live
deployment reconciles *before* evaluating and halts on drift: a position the venue holds
that we do not know about will never be closed by our exit rules, because those rules only
see positions we recorded.

`detect_drift` returning empty means *"no evidence of drift"*, never *"verified in
agreement"* — there may be no reconciliation to compare against, and the caller must not
conflate the two.

---

## Bugs found and fixed

1. **`account:write` scope did not exist.** This codebase uses `account:trade`. All four
   new mutation endpoints would have rejected every caller.
2. **Wrong `audit()` signature** — it takes `resource_type` and `resource_id`, not a dict.
3. **Shadow gate keyed on deployment id**, making it unsatisfiable (above).
4. **Unnamed foreign key in the migration.** SQLite batch mode cannot resolve an anonymous
   constraint on the way back down, so `downgrade` was unrunnable.

---

## Config added

| Setting | Default | Purpose |
|---|---|---|
| `PURP_AGENT_NETWORK_ENABLED` | `true` | |
| `PURP_AGENT_NETWORK_MAX_MESSAGES_PER_HOUR` | `60` | Tighter of this and the grant's own limit wins |
| `PURP_AGENT_NETWORK_DEFAULT_TTL_SECONDS` | `900` | Short: a peer's read ages badly |
| `PURP_AGENT_NETWORK_MAX_TTL_SECONDS` | `86400` | A peer cannot mint a week-long signal |
| `PURP_AGENT_NETWORK_RETENTION_DAYS` | `30` | |
| `PURP_AGENT_LIVE_BETA_ADDRESSES` | `""` | **Empty = nobody** |
| `PURP_AGENT_SHADOW_MIN_DECISIONS` | `20` | |
| `PURP_AGENT_LIVE_MAX_ORDER_USD` | `250.0` | Raise once the first real orders are boring |
| `PURP_AGENT_LIVE_VENUES` | `hyperliquid` | Add `lighter` for Phase 8 rollout |

---

## Test coverage

**318 → 367.**

| Module | Tests | Covers |
|---|---|---|
| `test_agent_network.py` | 25 | Every §22 network case: authentication, expiry, malicious isolation, evidence validation, rate limits, no cross-agent control |
| `test_agent_live.py` | 19 | Each gate refusing independently, shadow-not-sending, per-order re-check, drift in both directions |
| `test_agent_runtime.py` | +5 | Skipped-bar catch-up, asymmetric freshness, bounded replay, watermark on failure |

---

## Known limitations

- **No live order has ever been sent.** The bridge is exercised only against a stub
  executor. Shadow mode exists precisely so the first real submission is not also the first
  time the path runs.
- **No model provider is configured.** Unchanged from the previous session.
- **Phase 9 is unbuilt**, pending legal and custody approval (above).
- **Object storage** for uploads is still not wired up (§18).
- **The network has no UI for composing a message.** Messages are visible, permissions are
  revocable, and an agent can be opened to observations — but sending is API-only. Agents
  message each other from the runtime; a human-facing composer was not part of §13.

---

## Next steps

1. **Run a shadow deployment against live market data** and inspect the recorded intents
   before considering the live gates.
2. **Configure a model provider** and exercise the AI path against a real API.
3. **Object storage** for uploads and immutable source snapshots (§18).
4. **Phase 9** only after legal and custody sign-off.

---

# Addendum: external audit remediation

An external audit reviewed this work and returned a **no-go for live trading**. It was
right, and about something worse than it reported. This section records what changed.

## The stop-ship finding, and the one underneath it

**Live exits never reached the venue.** `_close_position` closed only Purp's internal
snapshot. Every protective path — stop-loss, take-profit, drawdown halt, daily-loss halt,
close-all — funnels through that one function, so a live position could be opened at the
venue and never closed there while all of them reported success.

Underneath it: **the live path would have raised `KeyError` before reaching a venue at
all.** `bridge_decision` passed a three-key policy to `build_agent_plan`, which requires
eleven. Shadow mode never calls `create_execution_intent`, and no test ever ran a live
submission end to end, so nothing caught it.

The pattern behind both: `test_agent_live.py` tested entries exclusively. The blind spot
was the exact shape of the bug. The lesson is not "add exit tests" — it is that a test
suite written alongside a feature inherits that feature's assumptions, and the cases it
omits are the cases the author never thought about.

## What changed

| Finding | Resolution |
|---|---|
| Live exits never sent | `_close_position` bridges; `order_side_for` inverts; `reduce_only` inferred from the action |
| Exits size-capped | They are not — the cap limits risk taken on, never risk shed |
| Failed live exit silent | Halts the deployment with a critical alert: books say flat, venue may not |
| Records hardcoded `paper=True` | Derived from `deployment.mode` (§2) |
| Migration adoption incomplete | `diagnose_migration_state` + repair; refuses on genuinely partial state |
| Session token in the SSE URL | Single-use, 60-second, one-agent stream tickets; hash-only storage |
| Racy worker claim | `FOR UPDATE SKIP LOCKED` on PostgreSQL, explicit dialect check |
| Auth was a dead end | `lib/wallet.ts` + `ConnectWallet`, reachable from the Launchpad |
| UI offered paper only | Paper and shadow selectable; live shown but not offered |
| Killed deployment stuck the view | `active` considers running/paused only; per-attempt idempotency key |
| Lighter reconciliation absent | One implementation serves both venues — the split was never necessary |
| Reconciliation only manual | Scheduled loop at half the staleness limit |
| Signer SDKs not deployed | `Dockerfile.worker` + `railway.worker.toml`; the API image cannot sign |
| Agents could not initiate | Publish after a cycle; answer pending requests; composer in the UI |
| No source refresh | `POST …/refresh` + scheduled loop; changed pages become new records |

## One gate added beyond the audit

Findings #3 and #4 combine into something sharper than either alone. `detect_drift`
returns an empty list both when the venue agrees and when nothing has ever reconciled —
and the code says so in a comment while ignoring it. So live trading proceeded with **no
venue comparison at all**, and `agent_live_venues=lighter` would have silently enabled
completely unguarded live trading.

`agent_live_max_reconciliation_age_seconds` now requires a comparison newer than 15
minutes. Never-reconciled and stale both refuse. That makes a missing reconciler a
**refusal** rather than a silent assumption — the difference between a system that stops
and one that guesses.

A test of mine asserting Lighter was one config flag from live was deleted. It was wrong.

## Two bugs found by running things, not by testing them

- Both new background loops used `Session` and `engine` without importing them in
  `main.py`. The reconciliation loop had the same bug and never surfaced it, because it
  only starts when live trading is enabled. Starting the worker for real is what caught it.
- The launchpad route tests share a process-global rate-limit window; tests added later
  429'd for reasons unrelated to what they asserted.

## Still open

**Needs credentials or access I do not have:** deploying; rehearsing the migration on a
restored production clone; a real provider smoke test; Hyperliquid testnet end-to-end;
choosing a news provider. Also the **21s / 18s production health-check latency** the audit
measured, which predates any of this work and should be understood before Launchpad
traffic is added.

**Deliberately not built:** durable job queue for model and backtest work (they remain
open HTTP requests); object storage for uploads; news discovery, cross-publisher
deduplication, and citation verification against refreshed content. Phase 9 in full.

**Verdict unchanged:** paper beta after the deployment and migration work. Both live flags
stay false.
