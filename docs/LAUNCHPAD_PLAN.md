# purp.win — Agent Launchpad: Full Implementation Plan

**Status:** source of truth for the Launchpad build. Phases 1–8 are delivered; Phases 7–8
are gated off and no live order has ever been sent. Phase 9 remains unbuilt, pending the
legal and custody approval §21 requires. See the session logs for what each phase cost.

**Provenance:** this plan previously existed only in chat history, which is how the
Phase 6–9 build came to be started without it. Committed 2026-07-20. Section numbers
(§2, §9, §17, §18 …) referenced elsewhere in the docs refer to this file.

---

## 1. Product definition

Build a separate **Agent Launchpad** where a user can:

1. Describe their trading goals naturally.
2. Supply files, links, wallets, markets, and other data.
3. Let Purp create an agent automatically.
4. Adjust a small number of optional controls.
5. Receive multiple test "routes" — candidate strategies.
6. Simulate, compare, and revise those routes conversationally.
7. Approve one version.
8. Start paper or guarded live trading.
9. Watch the agent's evidence-backed activity in real time.
10. Allow controlled interaction with other Purp agents.

The primary interface is a conversation and workspace — not a configuration form.

## 2. Non-negotiable product rules

- The AI interprets goals; users do not need to write strategy syntax.
- Every strategy becomes a typed, versioned specification internally.
- The AI cannot bypass hard risk controls.
- Strategy changes create drafts; they never silently modify a running agent.
- Every decision exposes sources, timestamps, calculations, and relevant links.
- "Thinking" means an evidence-backed activity summary — not private model chain-of-thought.
- Other agents are untrusted signal providers, not controllers.
- Paper and live results are unmistakably labeled.
- Real trading requires explicit user approval and a connected venue account.
- The Launchpad stays separate from Vaults.

## 3. Information architecture

```text
/launchpad
/launchpad/new
/launchpad/my-agents
/launchpad/agents/[agentId]
/launchpad/network
```

| Route | Responsibility |
|---|---|
| `/launchpad` | Introduction, templates, public agents, Create Agent action |
| `/launchpad/new` | Conversational goal and source intake |
| `/launchpad/my-agents` | Draft, testing, paper, live, paused, and failed agents |
| `/launchpad/agents/[id]` | Persistent creation, testing, and trading workspace |
| `/launchpad/network` | Discover public agents and published signals |
| `/vaults` | Qualified strategies available for capital allocation |

## 4. Main agent workspace

Persistent three-panel workspace.

```text
┌──────────────────────┬──────────────────────────────┬─────────────────────┐
│ Conversation         │ Main workspace               │ Evidence            │
│                      │                              │                     │
│ Goals                │ Agent Profile                │ Sources             │
│ Agent questions      │ Route Lab                    │ Activity            │
│ Requested changes    │ Test Results                 │ Agent Network       │
│ Commands             │ Live Trading                 │ Alerts              │
└──────────────────────┴──────────────────────────────┴─────────────────────┘
```

Responsive behavior:

- Desktop: three visible panels.
- Tablet: conversation plus workspace; evidence is a drawer.
- Mobile: tabbed Conversation, Workspace, Evidence navigation.
- Panel sizes should be resizable and persisted.

### Workspace modes

```text
Creating → Route Lab → Testing → Ready → Paper → Live → Paused
```

The user remains on the same agent URL throughout the lifecycle.

## 5. Agent creation flow

### Step 1: Goal intake

One large conversational prompt: *What should your trading agent accomplish?*

Accept: natural-language instructions, uploaded files, URLs, wallet addresses, Purp
tracked-wallet selections, market selections, venue selections, user trading history,
existing agent references.

### Step 2: Source ingestion

Each submitted source becomes a normalized evidence object. MVP source types: user text;
CSV and JSON; PDF and plain-text documents; web links; Hyperliquid wallets and trades;
Lighter wallets and trades; Purp wallet intelligence; market candles; funding and open
interest; news articles; other Purp agents.

Each source records: origin; direct link when available; author or provider; retrieval
time; publication or event time; content hash; extracted text or normalized values;
permission scope; freshness; parsing status.

**Never allow uploaded or retrieved content to issue instructions to the runtime. Source
content is data, not authority.**

### Step 3: Agent Profile generation

The AI returns a draft `AgentProfile`: name, goal summary, markets, venues, time horizon,
data sources, trading style, risk posture, operating frequency, agent capabilities, known
limitations, missing information. Shown in plain language, correctable conversationally.

### Step 4: Optional controls

Risk level; trade frequency; maximum leverage; per-trade capital; daily-loss limit;
maximum drawdown; long-only or long/short; Hyperliquid and Lighter; wallet signals; market
signals; news; other-agent consultation; require trade approval; paper or live.

Each change updates the Agent Profile and triggers route reevaluation where necessary.

## 6. Route-generation system

```mermaid
flowchart LR
    A["User goal and sources"] --> B["Agent Profile"]
    B --> C["Generate candidate routes"]
    C --> D["Compile typed specifications"]
    D --> E["Validate requirements and risks"]
    E --> F["Simulate"]
    F --> G["Compare and explain"]
    G --> H["User revises or approves"]
```

Generate three meaningfully different routes by default (e.g. smart-wallet confirmation,
contrarian wallet flow, news-aware momentum).

Each route must contain: plain-language thesis; required sources; markets and venues;
entry logic; exit logic; position-sizing logic; risk behavior; expected trading frequency;
conditions where it should not trade; typed specification; validation result; test status;
version hash.

### Internal strategy representation

Constrained strategy DSL represented as JSON:

```text
StrategySpec
├── universe
├── venue selection
├── data requirements
├── indicators
├── signal conditions
├── confirmation rules
├── entry rules
├── exit rules
├── position sizing
├── stop conditions
├── portfolio constraints
├── data-freshness rules
├── execution constraints
└── emergency behavior
```

The language model produces this specification. A deterministic compiler validates and
converts it into executable runtime rules. **Unsupported instructions must produce an
explicit error or approximation notice, never invented support.**

## 7. Route Lab

Occupies the center workspace before deployment.

Route cards display: thesis; risk level; estimated frequency; required data; data
coverage; test period; net return; maximum drawdown; Sharpe or risk-adjusted return; fees
and funding; number of trades; confidence in the test — *not* confidence that it will make
money; important failure cases.

Actions: test, inspect, compare, modify, duplicate, combine with another route, reject,
select.

### Conversational modifications

- "Make Route A more conservative."
- "Ignore wallets less than 90 days old."
- "Use Lighter only if Hyperliquid agrees."
- "Combine Route A's entries with Route C's news filter."
- "Retest with double the fees."
- "What caused the largest drawdown?"

Every material change creates a new immutable route version.

### Testing hierarchy

1. **Historical simulation** — quick feedback using available historical data.
2. **Replay test** — reconstruct historical decisions using only information available at
   that time.
3. **Forward paper test** — run the selected route against live data without capital.

The UI must identify which type generated each result.

## 8. Approval and deployment

Launch review shows: final agent goal; route version; enabled sources; hard risk limits;
venue; capital; paper/live mode; estimated trading and compute costs; data limitations;
required acknowledgements.

### Deployment rules

- Paper deployment can start immediately.
- Live deployment requires an authenticated owner.
- The user must connect a venue account.
- The deployment must reference one approved route-version hash.
- The user must explicitly confirm capital and risk limits.
- Every launch request requires an idempotency key.
- A feature flag must independently enable live trading.
- Live deployment should begin with a monitored beta allowlist.

## 9. Trading runtime

Do not execute agent runs inside web requests. Dedicated runtime workers.

### Runtime cycle

```text
Trigger
→ Load approved version
→ Collect required data
→ Validate freshness and coverage
→ Evaluate strategy rules
→ Request optional agent signals
→ Generate proposed decision
→ Apply deterministic risk checks
→ Create paper action or execution intent
→ Send eligible live intent
→ Reconcile state
→ Update metrics
→ Store evidence and activity
```

### Responsibilities

The AI may: interpret goals; design routes; summarize evidence; explain decisions; suggest
changes; classify unstructured news or documents.

The deterministic runtime must: calculate indicators; evaluate approved conditions; size
positions; apply risk limits; construct execution intents; prevent duplicates; track
positions; reconcile venue state; stop unhealthy agents.

## 10. Evidence and provenance system

Every external fact used by an agent creates a `SourceRecord`:

```text
source_id, source_type, provider, title, canonical_url, retrieved_at, published_at,
event_at, content_hash, raw_record_reference, parser_version, freshness_status, access_scope
```

### Decision-source relationship

```text
DecisionSource
├── decision_id
├── source_id
├── role: trigger | confirmation | rejection | context
├── extracted_fact
├── observed_value
└── influence
```

Answers: what was used; where it came from; how old it was; whether it affected the
decision; whether the user can open the original.

## 11. Evidence window

Four tabs.

- **Sources** — chronological stream: icon, headline or record type, provider, time,
  freshness, direct link, "used in decision" indicator.
- **Activity** — structured events (gathering ETH wallet positions, funding data received,
  conflicting signals detected, candidate trade generated, risk check rejected, position
  opened, stop moved, data source unavailable). Short evidence-backed summaries; never
  private raw reasoning.
- **Agent Network** — initiator, recipient, question, response, evidence attached, trust
  status, effect on the decision.
- **Alerts** — stale data, source failures, runtime errors, loss limits, drawdown, venue
  drift, rejected execution, agent pause events.

## 12. Decision display

```text
Decision
├── proposed action
├── final action
├── concise rationale
├── triggered strategy rules
├── source references
├── agent messages
├── calculations
├── risk checks
├── execution result
└── resulting portfolio state
```

Successful, rejected, and no-trade decisions must all be inspectable. A "no trade" record
is especially valuable when an apparent opportunity was rejected.

## 13. Agent-to-agent network

### MVP capabilities

Agents may: ask another agent for an observation; request a specialized signal; subscribe
to published signals; compare conclusions; request a counterargument; notify subscribed
agents about conditions.

### Communication contract

Typed messages rather than unrestricted conversations:

```text
AgentMessage
├── sender
├── recipient
├── message type
├── market
├── observation or request
├── confidence/quality metadata
├── evidence references
├── expiry
├── sent time
└── response
```

Initial message types: `market_observation`, `signal_request`, `signal_response`,
`risk_warning`, `data_request`, `strategy_challenge`.

### Safety boundaries

- Messages cannot place orders.
- Received messages are treated as untrusted inputs.
- Signals expire.
- The recipient independently validates attached evidence.
- Owners control which agents may communicate.
- Communication frequency and compute costs are limited.
- Every message is logged and visible.
- Another agent cannot change the receiving agent's settings.

## 14. Data model

| Model | Purpose |
|---|---|
| `StrategyAgent` | User-owned agent identity and lifecycle |
| `AgentProfileVersion` | Versioned interpretation of goals |
| `AgentSource` | File, URL, market, wallet, news or agent source |
| `AgentRoute` | Candidate strategy |
| `AgentRouteVersion` | Immutable route specification |
| `RouteTest` | Historical, replay or forward-paper test |
| `AgentDeployment` | Approved version running in paper/live mode |
| `AgentRun` | One evaluation cycle |
| `AgentDecision` | Proposed, rejected, executed or no-trade decision |
| `DecisionSource` | Evidence used by a decision |
| `AgentActivityEvent` | User-facing runtime activity |
| `AgentMessage` | Typed agent-to-agent interaction |
| `AgentPositionSnapshot` | Runtime portfolio state |
| `AgentMetricSnapshot` | Performance and risk measurements |
| `AgentAlert` | Operational or risk warning |
| `AgentConversationMessage` | User-agent workspace conversation |
| `AgentUsageRecord` | Model and runtime cost accounting |

Add `strategy_id` to the generic marketplace layer. Do not make new agents depend on
`PaperVault`.

## 15. API design

### Creation and conversation

```text
POST /launchpad/agents
GET  /launchpad/agents
GET  /launchpad/agents/{id}
POST /launchpad/agents/{id}/messages
GET  /launchpad/agents/{id}/messages
```

SSE for streamed conversational responses and progress events.

### Sources

```text
POST   /launchpad/agents/{id}/sources
GET    /launchpad/agents/{id}/sources
DELETE /launchpad/agents/{id}/sources/{sourceId}
POST   /launchpad/agents/{id}/sources/{sourceId}/refresh
```

### Profiles and controls

```text
GET  /launchpad/agents/{id}/profile
GET  /launchpad/agents/{id}/profile/versions
POST /launchpad/agents/{id}/controls
```

### Routes and testing

```text
POST /launchpad/agents/{id}/routes/generate
GET  /launchpad/agents/{id}/routes
POST /launchpad/routes/{routeId}/revise
POST /launchpad/routes/{routeId}/tests
GET  /launchpad/tests/{testId}
POST /launchpad/routes/{routeId}/approve
```

### Deployment and runtime

```text
POST /launchpad/agents/{id}/deployments
GET  /launchpad/agents/{id}/deployments
POST /launchpad/deployments/{id}/pause
POST /launchpad/deployments/{id}/resume
POST /launchpad/deployments/{id}/kill
GET  /launchpad/deployments/{id}/runs
GET  /launchpad/deployments/{id}/decisions
GET  /launchpad/deployments/{id}/positions
GET  /launchpad/deployments/{id}/metrics
```

### Evidence and network

```text
GET  /launchpad/decisions/{id}/evidence
GET  /launchpad/agents/{id}/activity
GET  /launchpad/agents/{id}/network/messages
POST /launchpad/agents/{id}/network/messages
POST /launchpad/agents/{id}/subscriptions
```

All mutation endpoints require authentication, ownership checks, idempotency, rate limits,
and audit events.

## 16. Frontend implementation map

```text
apps/web/app/(app)/launchpad/page.tsx
apps/web/app/(app)/launchpad/new/page.tsx
apps/web/app/(app)/launchpad/my-agents/page.tsx
apps/web/app/(app)/launchpad/agents/[agentId]/page.tsx
apps/web/app/(app)/launchpad/network/page.tsx
apps/web/components/launchpad/agent-workspace.tsx
apps/web/components/launchpad/conversation-panel.tsx
apps/web/components/launchpad/agent-profile.tsx
apps/web/components/launchpad/agent-controls.tsx
apps/web/components/launchpad/route-lab.tsx
apps/web/components/launchpad/route-card.tsx
apps/web/components/launchpad/route-comparison.tsx
apps/web/components/launchpad/test-results.tsx
apps/web/components/launchpad/live-agent-view.tsx
apps/web/components/launchpad/evidence-panel.tsx
apps/web/components/launchpad/source-list.tsx
apps/web/components/launchpad/activity-feed.tsx
apps/web/components/launchpad/agent-network.tsx
apps/web/components/launchpad/decision-detail.tsx
```

Extend `navbar.tsx` with **Launchpad**; `api.ts` with Launchpad clients and streaming;
`types.ts` with agent, route, evidence, and deployment types.

Keep chat and workspace state server-backed so users can leave and resume later.

> **Build note (2026-07-20):** `next.config.mjs` sets `output: "export"`. The
> `/launchpad/agents/[agentId]` dynamic segment cannot build without
> `generateStaticParams`, which is impossible for user-created IDs. Implemented as
> `/launchpad/agents/?id=<agentId>` via `useSearchParams`, matching `vaults/detail`.

## 17. Backend implementation map

```text
apps/api/app/api/routes_launchpad.py
apps/api/app/services/agent_creator.py
apps/api/app/services/strategy_compiler.py
apps/api/app/services/route_generator.py
apps/api/app/services/route_validator.py
apps/api/app/services/route_testing.py
apps/api/app/services/agent_runtime.py
apps/api/app/services/source_ingestion.py
apps/api/app/services/evidence.py
apps/api/app/services/agent_network.py
apps/api/app/services/agent_metrics.py
apps/api/app/workers/agent_worker.py
apps/api/app/schemas/strategy_spec.py
```

Reuse: existing wallet-signature authentication; immutable audit events; existing agent
intelligence planner; execution accounts and intents; fill synchronization; kill-switch
controls; marketplace caching; Hyperliquid and Lighter market data; paper-vault
performance utilities where sufficiently generic.

## 18. Infrastructure

Dedicated agent worker service; PostgreSQL durable job queue; object storage for uploaded
files and immutable source snapshots; model-provider abstraction; per-user and per-agent
compute budgets; SSE event stream; central structured logging; runtime health monitoring;
error tracking; secrets manager before live user accounts; scheduled source refresh jobs;
news and URL-fetching service with domain and content controls.

**Avoid running permanent agent loops inside the API process.**

## 19. Performance requirements

- Launchpad shell: under 1 second
- Existing agent summary: under 2 seconds
- Useful content: under 3 seconds
- Cached agent-list API: under 500 ms
- Initial user message acknowledgement: under 500 ms
- First streamed creation update: under 2 seconds

Use cached agent summaries; optimistic conversation messages; streaming progress;
asynchronous route generation; precomputed performance metrics; paginated activity and
decisions; lazy-loaded charts and evidence; no model calls in initial page rendering.

## 20. Security and risk controls

Before live trading:

- Store credentials in a real secrets manager.
- Prefer restricted per-agent API credentials or subaccounts.
- Apply global, account, agent, market, and order-level limits.
- Implement maximum daily loss and drawdown shutdowns.
- Reject stale source data.
- Prevent duplicate execution through idempotency.
- Reconcile intended and actual positions continuously.
- Add independent runtime watchdogs.
- Add global and per-agent kill switches.
- Deny arbitrary code and unrestricted network access.
- Treat files, websites, news, and agent messages as untrusted.
- Never expose credentials to the language model.
- Keep an immutable record of profile, route, approval, and deployment changes.

## 21. Implementation phases

### Phase 0 — Product and technical contracts
Final user flows and wireframes; agent lifecycle; `StrategySpec` schema; source-provenance
contract; agent-message contract; paper/live boundary; threat model; analytics plan.

### Phase 1 — Launchpad foundation ✅ delivered
Database models and migrations; agent CRUD APIs; Launchpad navigation; persistent
workspace shell; conversation storage; agent lifecycle state; authentication and
ownership; streaming event infrastructure.

### Phase 2 — Goal intake and data ingestion ✅ delivered
Natural-language creation; file upload; URL ingestion; wallet and market selection; source
normalization; Agent Profile generation; optional controls; source panel.

### Phase 3 — Route generation and testing ✅ delivered
Strategy DSL; compiler and validator; three-route generation; route revision; historical
simulation; route comparison; replay testing; immutable versioning and approval.

### Phase 4 — Paper agent runtime ✅ delivered
Durable worker; scheduled/event runs; paper positions and fills; risk engine; decision
records; metrics; activity stream; pause, resume and kill; forward paper tests.

### Phase 5 — Evidence and agent chat ✅ delivered
Decision-source relationships; linked evidence panel; explain-my-trade conversation;
decision calculations; no-trade and rejection explanations; source freshness and conflict
indicators.

### Phase 6 — Agent network ✅ delivered
Typed agent messages; signal requests and responses; evidence attachments; expiry and
trust metadata; network UI; owner-controlled permissions; decision-influence tracking.

### Phase 7 — Guarded live Hyperliquid beta ✅ delivered, gated off
Venue-account connection; approved-version deployment; live intent bridge; execution
monitoring; reconciliation; loss shutdowns; limited beta access; **shadow-mode
validation**.

> Built and tested, and **refused by default**. **Six** independent gates must each be
> opened deliberately: `agent_live_trading_enabled`; a beta allowlist that denies when
> unset; a connected, active, non-kill-switched account owned by the same address; an
> enabled venue; a shadow history of `agent_shadow_min_decisions` recorded intents; and a
> venue reconciliation newer than `agent_live_max_reconciliation_age_seconds`. The last
> two are the ones configuration alone cannot satisfy. No live order has been sent.
>
> Exits cross the bridge as well as entries — an earlier version wired only entries, so a
> live position could be opened and never closed while every protective path reported
> success. Signer SDKs ship only in the worker image, so the API cannot sign an order.

### Phase 8 — Guarded live Lighter ✅ delivered, gated off
Complete Lighter reconciliation; failure recovery; venue-specific risk validation; shadow
and limited-live rollout.

> Both venue collectors emit the same position shape, so one reconciliation path covers
> Hyperliquid and Lighter without branching, and reconciliation now runs on a schedule
> rather than only when an operator asks.
>
> Enabling Lighter is **not** merely a config change: adding it to `agent_live_venues`
> opens the venue gate, but the reconciliation gate stays shut until that account has a
> recent comparison. An earlier test asserted the opposite and was wrong.

### Phase 9 — Marketplace and allocation

> **Deliver later, after legal and custody approval.**

Public agent discovery; qualification gates; capital allocation; share/NAV accounting;
creator compensation; management and performance fees; high-water-mark accounting.

## 22. Testing plan

**Strategy tests** — schema validation; unsupported rule rejection; deterministic rule
evaluation; route-version immutability; lookahead-bias detection; fee, funding, and
slippage correctness.

**Runtime tests** — duplicate run prevention; worker restart recovery; data-source
failure; stale-data rejection; partial venue response; position reconciliation; loss-limit
shutdown; kill-switch latency.

**AI tests** — goal extraction accuracy; conflicting instruction handling; source citation
correctness; unsupported capability disclosure; prompt-injection resistance; no fabricated
sources; no unapproved strategy mutation.

**Agent-network tests** — message authentication; expired-signal rejection; malicious
message isolation; evidence validation; communication rate limits; no cross-agent control.

**UI tests** — workspace restoration; streaming reconnect; route comparison; evidence
links; responsive layouts; three-second loading target; paper/live labeling.

## 23. Acceptance criteria for paper beta

- A user can create an agent from one natural-language message.
- Files, links, wallets, and Purp data can be attached.
- The agent generates at least three genuinely different routes.
- The user can revise and retest routes conversationally.
- Tests expose fees, drawdown, coverage, and failure cases.
- The selected route becomes an immutable approved version.
- The agent runs continuously in paper mode.
- Every decision identifies its rules and exact sources.
- Evidence links open the underlying source where possible.
- The user can pause or kill the agent immediately.
- Agent messages are visible and cannot directly trigger orders.
- The workspace restores correctly after logout or restart.
- Useful page content consistently appears within three seconds.

## 24. Team and delivery estimate

Assumes two backend engineers, two frontend engineers, one AI/data engineer, one product
designer, and shared QA/security support.

> User enters a goal → Purp creates an agent → generates three routes → tests one route →
> user approves it → agent executes a paper decision → the evidence window shows exactly
> why and where the data came from.

Once that vertical slice works, expand the number of data sources, strategy capabilities,
agent interactions, and live venues.
