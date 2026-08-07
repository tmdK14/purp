# Plan 5 — Pre-Execution Report

**Status:** proposal for approval. **No Plan 5 implementation code has been
written.** Documentation only.

**Branch base:** Plan 4 approved head `03635b5`
([plan4-approval-of-record.md](plan4-approval-of-record.md)). All Plan 3/Plan 4
BLOCKED_REQUIRED external gates remain enforced and un-bypassable; production
consumer activation stays disabled; performance-fee obligations remain
`ACCRUED_UNPAID`. Plan 5 does not relax any gate.

**Two-layer scope.** Plan 4 services are not exposed over HTTP: a whole-tree scan
found **no HTTP router imports `app/trading/*`**. Plan 5 therefore has two layers:
(1) a new **versioned HTTP API** exposing the Plan 3/4 domain services; (2) the
**active consumer frontend** wired to those real APIs. The backend’s authoritative
state and readiness responses drive the UI; the frontend never infers state from
isolated booleans and never receives signer/KMS secrets.

---

## 1. Active frontend & deployment map (verified)

- **Monorepo, no root `package.json`, no JS workspace tooling.** Two active
  Next.js 14 (app-router) static-export apps; **no `src/` dir** (routes live under
  `app/`):
  - **`apps/web`** (`purp-web`) → **purp.win**, Cloudflare Pages project
    `purp-win`. The consumer trading/market-data site; **owns the shared
    `apps/web/lib/*`** (api client, types, wallet).
  - **`apps/app`** (`purp-app`) → **app.purp.win**, CF Pages `purp-app`. The
    **Agent Launchpad** (create/my-agents/network); has no `lib/` of its own —
    imports `@/lib/*` from `../web` via `apps/app/tsconfig.json` path mapping +
    `next.config.mjs` `externalDir`.
  - `contracts/robinhood-vaults` is Hardhat/Solidity — not a frontend.
- **Build/deploy:** `output: "export"` (static), deploy via `npm run pages:deploy`
  (`next build && wrangler pages deploy out`). `apps/*/wrangler.toml` are the real
  targets. A legacy `apps/web/Dockerfile` (SSR-style) is **stale** — not the
  deploy path. No Vercel/Netlify.
- **Env:** single `NEXT_PUBLIC_API_BASE_URL` read in `apps/web/lib/api.ts`;
  `.env.production` pins the Railway backend. Inlined at build.
- **Auth/wallet:** custom **EIP-191 `personal_sign`** flow (`apps/web/lib/wallet.ts`)
  → `/auth/nonce` → `/auth/verify` → opaque bearer token in `localStorage`. **No
  Privy, no SIWE library, no NextAuth, no dual-auth.** Raw `window.ethereum`; **no
  wagmi/viem/ethers**; **no chain-switching logic** exists yet. Backend:
  `app/api/routes_auth.py` + `app/services/auth.py` (nonce + `recover_message`).
- **API client/types:** hand-written `apps/web/lib/api.ts` + hand-written
  `apps/web/lib/types.ts` (811 lines). **No OpenAPI→TS codegen.** Snapshot
  `openapi/openapi.json` + `scripts/export_openapi.py` + CI drift gate
  (`.github/workflows/contracts.yml`) — not consumed by the frontend today.
- **Testing:** **none** (greenfield) — no Vitest/Jest/RTL/Playwright/MSW; CI does
  not build/test the frontends.
- **Paper/sim in UI (live):** `apps/app` is almost entirely paper (`create/page.tsx`
  hardcodes `mode:"paper"`, "Simulated USD"; Explore banner "simulated unless
  marked live"); `apps/web/app/(app)/vaults/detail/page.tsx` renders paper badges/
  ledger; shared `lib/types.ts`, `lib/launchpad.ts`, `lib/api.ts` carry
  `mode:"paper"|"shadow"|"live"`, `forward_paper`, paper labels.

### Plan 5 target & file plan
- **Active consumer application for the live-agent lifecycle = `apps/app`
  (app.purp.win)**, consuming a promoted shared client. **Decision P1 (approval):**
  promote the shared frontend layer into a real package **`packages/purp-client`**
  (generated types + typed fetch client) consumed by both apps, replacing the
  `apps/web/lib` cross-import.
- **Create:** `packages/purp-client/*`; `apps/app/app/(agent)/**` feature routes
  (creation, funding, activation, dashboard, timeline, strategy, risk, emergency,
  recovery, security, notifications); `apps/app/features/**`, `apps/app/hooks/**`;
  test config (`vitest.config.ts`, `playwright.config.ts`, `apps/app/test/**`);
  backend router package `apps/api/app/v1/live/**` + new `*Out` schemas.
- **Modify:** `apps/api/app/main.py` (register live routers — orchestrator-owned),
  `apps/api/app/v1/schemas.py`, `openapi/openapi.json` (regenerated),
  `apps/app/next.config.mjs`/`tsconfig.json`, `apps/web/lib/*` (paper removal),
  `.github/workflows/contracts.yml` (add frontend test/build).
- **Delete/archive:** paper-mode UI (see §6 inventory). **Generated:**
  `openapi/openapi.json`, `packages/purp-client` types, Playwright artifacts.
- The stale `apps/web/Dockerfile` and committed `.next/`/`out/`/`.wrangler/`
  artifacts are archived/ignored, not treated as deploy sources.

---

## 2. API exposure required before frontend wiring

New versioned router package **`app/v1/live/`** (owner-authenticated), returning
new Pydantic `*Out` schemas (never ORM). Money as decimal strings (existing
`app/v1/money.py` pattern). Each mutating route uses the existing
`Idempotency-Key` header (`app/v1/idempotency.py`) at the HTTP edge, reconciled
with each service’s internal deterministic key (**Decision P2:** HTTP idempotency
is the edge dedup; the domain key is authoritative for financial effect).

Route table (method · path · auth · idempotent · calls · env/mode). Auth column:
`owner` = `require_principal` + `_owned_agent`; `admin` = admin dependency;
`public` = none; `runtime` = runtime principal. All request/response bodies are
new `*Out`/`*In` schemas; typed errors use the existing `ErrorEnvelope`.

| Route | Auth | Idem | Service called | Env/mode |
|---|---|---|---|---|
| `POST /v1/live/agents` (draft) | owner | yes | LiveAgent create (DRAFT) | testnet+mainnet, write |
| `GET /v1/live/agents/{id}` | owner | – | agent-state aggregation (§C13) | read |
| `POST /v1/live/agents/{id}/strategy-versions` | owner | yes | immutable strategy version | write |
| `POST /v1/live/agents/{id}/backtests` · `GET .../backtests/{rid}` | owner | yes | historical backtest run/result | read-only result |
| `POST /v1/live/agents/{id}/mandates` | owner | yes | `RiskMandateVersion` create | write |
| `POST /v1/live/agents/{id}/risk-authorizations` | owner | yes | `EffectiveRiskAuthorization` (two-step) | write |
| `GET /v1/live/agents/{id}/provisioning` | owner | – | provisioning status | read |
| `GET /v1/live/registry` | owner | – | `funding.registry.verified_entry` | read; testnet blocked |
| `POST /v1/live/agents/{id}/deposit-intents` | owner | yes | `funding.deposit_intent.create_deposit_intent` | testnet-capable; fail-closed |
| `POST /v1/live/deposits/{intent}/track` | owner | yes | record submitted tx hash (`ChainTransaction`) | write |
| `GET /v1/live/deposits/{intent}` | owner | – | `funding.service` settlement status | read |
| `GET /v1/live/agents/{id}/withdrawal-readiness` | owner | – | `withdrawal_readiness.evaluate` | read |
| `POST /v1/live/agents/{id}/creation-fee` · `GET .../creation-fee` | owner | yes | `fees.creation_fee.*` | write/read |
| `GET /v1/live/agents/{id}/fee-obligations` | owner | – | `FeeEvent` (ACCRUED_UNPAID) | read |
| `GET /v1/live/eligibility` · `POST /v1/live/eligibility/refresh` | owner | refresh:yes | `compliance.EligibilityService` | read/write |
| `POST /v1/live/email/verify-request` · `POST /v1/live/email/verify` | owner | yes | `notifications.email_verification.*` | write |
| `POST /v1/live/push/subscriptions` · `POST .../push/test` | owner | yes | `notifications.push_verification.*` | write |
| `GET /v1/live/notification-readiness` | owner | – | `readiness.DbNotificationReadinessPort` | read |
| `GET /v1/live/agents/{id}/mainnet-readiness` | owner | – | mainnet-readiness aggregation (§9) | read |
| `POST /v1/live/agents/{id}/activation` | owner | yes | activation request (gated) | mainnet blocked until gates |
| `POST /v1/live/agents/{id}/halt` | owner | yes | halt request | always available |
| `GET /v1/live/agents/{id}/incidents` | owner | – | `HaltIncident`/`ReconciliationIncident` | read |
| `GET /v1/live/agents/{id}/recovery` · `POST .../recovery/action` | owner | action:yes | `recovery.RecoveryService` snapshot/action | read/write |
| `POST /v1/live/agents/{id}/credential-revocation` · `GET ...` | owner | yes | revocation lifecycle (credential path) | write/read |
| `GET /v1/live/agents/{id}/positions` `/balances` `/orders` `/fills` | owner | – | `models/execution.py` snapshots | read |
| `GET /v1/live/agents/{id}/reconciliation` | owner | – | `ReconciliationIncident` | read |
| `GET /v1/live/agents/{id}/timeline` | owner | – | execution-timeline aggregation (§12) | read |
| `POST /webhooks/{provider}` | provider-HMAC | replay-guard | `notifications.webhook.verify_webhook`, compliance/notification providers | server-to-server |

- **No domain models are returned directly** — every response is a projection
  `*Out` schema. **Emergency actions (halt, revocation, incident/exposure status)
  are ALSO reachable via the independent emergency gateway** (Plan 3, §15), not
  only this API.
- Any new route drifts `openapi/openapi.json`; the orchestrator re-runs
  `scripts/export_openapi.py` and recommits (the contract test enforces it).

---

## 3. API boundary & authorization

Per agent-scoped route, enforce ALL: (a) authenticated user **owns the agent**
(`_owned_agent` via `agent_id → StrategyAgent.owner`); (b) agent **owns the
subaccount** (`venue_account_index`); (c) **environment matches** the request and
the agent; (d) request **references current immutable versions** (strategy /
mandate / effective-risk / registry version) — stale version → typed reject;
(e) **cross-agent access rejected** (404/authorization error, never leak
existence); (f) **mainnet actions require the readiness gates** (§9); (g)
**emergency actions remain available when normal execution is disabled** (halt/
revocation are not gated by activation state).

- The **agent→user resolution** the readiness DB adapters need
  (`resolve_user(agent_id)`) is supplied by this boundary from
  `StrategyAgent.owner`. **Decision P3 (approval):** resolve owner + subaccount at
  the router; never trust client-supplied `user_id`/`subaccount_index`.
- **No browser request** can reach signer credentials, wrapped-credential refs,
  provider secrets, internal fencing tokens (`AgentWorkflowLock`), or raw venue
  payloads/SDK responses — these are never in any `*Out` schema (enforced by a
  schema allowlist test, §23).
- **The frontend must never call** the isolated signer, the emergency controller,
  internal KMS, Lighter authenticated signing APIs, or internal DB services. The
  **emergency gateway is the only independent emergency surface**.

---

## 4. Product states (backend-authoritative)

Backend `AgentState` (`app/trading/domain/states.py`): `DRAFT, BACKTEST_READY,
PROVISIONING, TESTNET_READY, MAINNET_READY, ACTIVE, PAUSING, EMERGENCY_EXIT,
EMERGENCY_EXIT_INCOMPLETE, HALTED, RECOVERING, REVOKED, ARCHIVED, ERROR`.

**`MAINNET_BLOCKED` is not a backend state** — it is a **readiness-derived
presentation** of a non-`MAINNET_READY` agent whose mainnet-readiness response has
unmet gates. **Decision P4 (approval):** the UI shows `MAINNET_BLOCKED` **only**
from the authoritative mainnet-readiness response (§9), never from local booleans.
(Alternatively, add `MAINNET_BLOCKED` to the backend enum — flagged for your
choice.)

For each state the report will specify visible actions / disabled actions /
required warnings / required evidence / polling source. Highlights:
- **DRAFT/BACKTEST_READY:** edit strategy, run backtest; no funding/activation;
  backtest labeled historical.
- **PROVISIONING:** read-only progress; retry on failure; creation-fee state
  visible; no activation.
- **TESTNET_READY:** testnet activation allowed (if gates pass); mainnet disabled.
- **MAINNET_BLOCKED:** each unmet gate shown separately; activation disabled.
- **MAINNET_READY:** activation confirmation flow (§10).
- **ACTIVE:** dashboard + timeline + kill switch persistently visible; strategy/
  risk edits; halt available.
- **PAUSING/EMERGENCY_EXIT/EMERGENCY_EXIT_INCOMPLETE:** kill-switch/emergency
  panel; never show HALTED while exposure remains.
- **HALTED:** shown only when flat; recovery controls.
- **RECOVERING:** five-minute stability timer visible; per-gate blockers.
- **REVOKED:** shown only after venue verification; lifecycle steps (§17).
- **ERROR/ARCHIVED:** read-only; support/audit.
The UI **derives no authoritative state from isolated booleans** — a single
aggregation endpoint (`GET /v1/live/agents/{id}`) returns the state + readiness +
evidence refs.

---

## 5. Agent creation flow

Staged flow: define strategy → run historical backtest → review limitations →
select markets → define risk mandate → choose testnet or request mainnet readiness
→ verify creation-fee requirements → confirm autonomous execution → confirm
emergency-close authority → provision resources → fund the dedicated subaccount →
complete readiness checks → activate when allowed.

- **Saved draft:** every step persists to the DRAFT agent (server-authoritative);
  abandoned flows resume from the last saved step.
- **Validation** server-side; **idempotency** via `Idempotency-Key` + domain keys;
  **provisioning retry** idempotent (creation-fee saga never double-charges);
  **fee failure** → `REFUND_OWED` obligation surfaced (never "refunded");
  **external-gate blockers** shown per gate.
- A **historical backtest is never labeled as expected future performance** —
  mandatory "historical, not indicative" labeling and a limitations panel gate the
  next step (§23 test).

---

## 6. Paper/simulation removal — frontend inventory

The active consumer application must contain no paper mode, paper balances,
simulated live fills, paper rankings, shadow execution, simulation fallback, fake
live PnL, or fake funding. **Removal inventory (exact):**
- `apps/app/app/create/page.tsx` — remove hardcoded `mode:"paper"`, "Running
  simulation", "Simulated USD", "No real funds" copy.
- `apps/app/app/page.tsx` (Explore) — remove "simulated unless marked live" banner
  and `mode:"paper"|"shadow"|"live"`.
- `apps/app/app/agent/page.tsx` — remove "Paper equity".
- `apps/web/app/(app)/vaults/detail/page.tsx` — remove paper badge/ledger/"paper
  only" copy (or gate the vaults product per Plan 6 coordination).
- Shared `apps/web/lib/types.ts` — remove `paper:boolean`, `mode:"paper"|"shadow"|
  "live"`, `status:"paper"|"guarded_live"`; `apps/web/lib/launchpad.ts` — remove
  `paper`/`forward_paper`/`historical simulation` labels; `apps/web/lib/api.ts` —
  remove `mode`/`forward_paper` params.
- **Historical backtests remain, clearly labeled historical.** **Decision P5
  (approval):** paper removal in the shared `lib` affects both apps — Plan 5
  removes paper from the agent product (`apps/app`) and the shared client; the
  `apps/web` vaults paper surface is coordinated with Plan 6 (flagged). A test
  asserts no paper strings ship in the agent bundle (§23).

---

## 7. Funding UI

Rendered entirely from the backend deposit-intent + verified-contract registry —
**the frontend builds no calldata**; it renders and submits only backend-generated
verified `FundingCall` data (approve + deposit). Displays: environment, required
chain, USDG token + address + decimals, verified destination contract, exact
amount (base units + human), gas requirement, approval requirement, deposit
status, final Lighter collateral status.

**Deposit button disabled when:** registry unverified; testnet-chain discrepancy
unresolved; wrong connected network; connected wallet ≠ intent `user_wallet`;
intent expired; a conflicting deposit is in progress. States shown: awaiting
wallet, wallet rejected, submitted, chain pending, chain confirmed, Lighter
pending, settled, failed, expired, reorged, manual review. **"Funded" is never
shown after chain confirmation alone** — only after `SETTLED` (Lighter credit +
clean reconciliation).

---

## 8. Creation-fee UI

Shows the **20 USDG** creation fee **separately** from trading collateral.
Distinct states: fee intent, payment submitted, payment confirmed, resource
provisioning, refund completed, **refund owed**. **`REFUND_OWED` is never labeled
refunded.** **Creation-fee settlement never implies the agent is live-ready** —
the readiness panel (§9) remains authoritative.

---

## 9. Mainnet readiness (one authoritative response)

A single backend endpoint `GET /v1/live/agents/{id}/mainnet-readiness` returns
every gate as a discrete blocker with status + evidence ref. Gates (≥): GCP signer
/ emergency-controller / emergency-gateway deployment; Cloud KMS configuration;
signing-domain verification; protected-order testnet evidence; PostgreSQL
migration verification; verified funding-contract registry; deposit functionality;
eligibility; email verification; push verification; signer policy; credential
registration; clean reconciliation; no UNKNOWN order; current strategy version;
current mandate version; effective-risk authorization; creation-fee state; legal/
compliance approval; platform launch gate.

The UI displays **each blocker separately** and **never enables activation from a
local feature flag** — activation is enabled only when the authoritative response
reports all gates satisfied. **This aggregation is greenfield** (no such function
exists today) and is orchestrator-owned.

---

## 10. Mainnet activation confirmation

Separate confirmations (not one generic checkbox) for: selected strategy version;
selected risk mandate; effective deployed risk; autonomous execution; ability to
lose trading collateral; **10% performance-fee obligation**; **20 USDG creation
fee**; emergency cancellation/closing authority; notification channels; eligibility
& jurisdiction declaration. Each confirmation **references the immutable backend
version IDs** (strategy_version_id, mandate_version_id, effective_risk_version) and
is submitted to `POST /v1/live/agents/{id}/activation`, which re-verifies the gates
server-side.

---

## 11. Dashboard (backend-authoritative)

Displays reconciled collateral, available collateral, positions, average entry
price, liquidation info (only when authoritative), open orders, fills, realized
PnL, **unrealized PnL clearly separated**, funding, venue fees, performance-fee
obligation, high-water mark, strategy version, mandate version, effective-risk
authorization, signer-policy status, reconciliation freshness, eligibility,
notification readiness, incidents. **No authoritative balance/exposure/fee/PnL is
computed in the browser** — all from `models/execution.py` snapshots + fee/HWM
reads. Unrealized PnL is labeled non-authoritative/indicative.

---

## 12. Execution timeline

Ordered event types: strategy decision → risk evaluation → order intent → signer
approval/rejection → venue submission → acknowledgement → partial fill → fill →
cancelled remainder → **UNKNOWN** → reconciliation result → incident → emergency
action → recovery → fee realization → notification delivery. Backed by
`OrderIntent`/`VenueOrder`/`VenueFill`/`RiskEvaluationRecord`/`SignerDecisionRecord`
/`ReconciliationIncident`/`FeeEvent`/notification rows, ordered by monotonic
timestamps. **UNKNOWN is shown as "execution outcome unknown; new exposure
blocked; reconciliation underway" — never simply "failed".**

---

## 13. Strategy & risk updates

- **Strategy edit while running** creates an immutable new version, active at the
  next decision cycle (not retroactive).
- **Risk reductions apply immediately.**
- **Risk increases are two-step:** (1) mandate approval; (2) separate
  additional-risk deployment authorization. The UI makes a **higher mandate alone
  visibly not deployed**. Shows: current approved limit, current effective limit,
  proposed approved limit, additional amount awaiting authorization, current
  exposure, and the consequences of an immediate reduction. Backed by
  `RiskMandateVersion` + `EffectiveRiskAuthorization` and the shared
  `purp_trading_core.mandate` effective-limit rule (never recomputed in the
  browser).

---

## 14. Kill switch & emergency UI

The kill switch is **persistently visible whenever exposure or unresolved
execution exists**. Distinguishes: pause requested, cancelling orders, reconciling,
emergency exit, emergency exit incomplete, flat and halted, signer unavailable,
venue unavailable, stale pricing, remaining exposure, current emergency slippage,
maximum approved slippage, next retry. **Never shows HALTED while exposure
remains.** Emergency handling continues even when notification delivery fails (the
dispatcher swallows sender failures). Data from halt profiles + emergency-exit
attempts + quorum state (read-only projections).

---

## 15. Emergency gateway UX (independent)

The independent emergency path **works without the main application** (separate
minimal page/CLI on the emergency-gateway domain). Exposes only: authenticated
halt, authenticated credential revocation, incident status, remaining exposure.
Specifies: authentication (token + mTLS to controller), replay protection
(one-time nonce), rate limiting (per principal), recovery/backup access codes,
minimal page or CLI, deployment domain, and user communication. **No general
trading controls.** Reuses the Plan 3 `services/emergency-gateway` surface.

---

## 16. Recovery UI

Manual and automatic recovery; **every failed recovery gate displayed
separately**. Automatic recovery **visibly requires five continuous healthy
minutes**; any new failure resets the timer (shown). **Security / credential /
integrity / compliance incidents display manual recovery only.** The UI **never
locally resumes an agent** — it requests recovery; the backend `RecoveryService`
decides. Backed by a persisted snapshot bridge (the service is in-memory today —
**Decision P6:** add a read-only recovery-status projection).

---

## 17. Credential revocation UI

Shows the exact lifecycle: policy disabling → new signatures blocked → open-order
cancellation → reconciliation → bounded flattening (only on confirmed exposure) →
venue credential replacement/revocation → pending user L1 authorization where
required → venue verification → completion. **`REVOKED` is not reported until venue
state verifies it** (stays REVOCATION_PENDING otherwise). The **signer policy
remains disabled during pending user action.** Backed by `CredentialLifecycleEvent`
+ signer-policy status.

---

## 18. Email, push & eligibility UI

Email verification request/completion (token expiry + replay errors); push
permission request + test; multiple devices; revoked subscriptions; delivery
degradation; eligibility decision, expiry, manual review, provider unavailable.
**The UI never reveals detailed sanctions-screening data** that could facilitate
evasion (only APPROVED/REJECTED/MANUAL_REVIEW/EXPIRED/PROVIDER_UNAVAILABLE + a
generic reason class). Backed by `notifications.*` + `compliance.*` services;
production defaults fail closed.

---

## 19. Notification center

Material events without one entry per emergency retry — **deduplicated by
`incident_id | event_type | material_state_version | channel`** (backend already
enforces this). Shows unread status, timestamps, delivery state, incident links.
**No raw provider errors/payloads** (sanitized reason codes only).

---

## 20. Authentication & wallet integration

- **Authoritative identity:** the existing custom **EIP-191 personal_sign** flow
  (nonce → verify → opaque bearer session). **No Privy/SIWE/dual-auth exists** —
  nothing to migrate; **Decision P7 (approval):** keep this single flow; do not
  introduce Privy/SIWE. Add explicit **chain-switching** and **wallet-mismatch**
  handling (absent today) needed for funding.
- **Wallet ownership** verified by signature recovery server-side; **agent
  ownership** via `StrategyAgent.owner`. Specify: session behavior (localStorage +
  cross-tab), chain switching (EIP-3326), wallet disconnection, multiple wallets,
  permanent wallet↔user binding, account recovery. **A wallet↔user binding is
  never silently migrated** (explicit, audited re-binding only).

---

## 21. Frontend architecture

Feature-sliced under `apps/app` (no single giant agent component). Directories:
`features/{creation,funding,activation,dashboard,timeline,strategy,risk,emergency,
recovery,security,notifications}`, each with components + `hooks/` + colocated
tests. **Server state uses a query library** (TanStack Query — **Decision P8**)
with the generated `packages/purp-client`. **No backend state-machine logic is
duplicated in frontend reducers** — the aggregation endpoints are authoritative;
the UI renders state + allowed actions from the response. Generated types come from
`openapi/openapi.json` via `openapi-typescript` (**Decision P9:** wire OpenAPI→TS
codegen into `packages/purp-client`, gated by the existing drift check).

---

## 22. Testing setup (greenfield)

Introduce: **Vitest** + **React Testing Library** (component/unit); **MSW** for
contract-faithful API mocks seeded from `openapi/openapi.json`; **Playwright**
(E2E); **axe** accessibility checks; a **generated-schema drift check** (fail CI if
`packages/purp-client` types drift from `openapi/openapi.json`). CI
(`.github/workflows/contracts.yml` or a new frontend workflow) builds + tests the
frontend. **Test-only venue/chain fixtures must never become a runtime simulation
mode** — fixtures live under `test/` and are tree-shaken out of production bundles
(asserted by a bundle scan, §25).

---

## 23. Required component tests

Paper UI absent (bundle string scan); historical-backtest labeling; wrong-network
deposit block; unverified-registry deposit block; wallet mismatch; chain-confirmed-
but-Lighter-pending; refund-owed wording; every readiness blocker rendered
separately; mainnet confirmation references immutable version IDs; UNKNOWN
execution display; partial fill + cancelled remainder; strategy-version activation
at next cycle; two-step risk increase (mandate ≠ deployed); immediate-reduction
warning; kill-switch visibility whenever exposure exists; incomplete exit not
labeled HALTED; recovery timer reset; manual-only incident; revocation pending user
action; verified email+push required for mainnet; eligibility fail-closed;
notification dedup; cross-agent route rejection; **no signer/KMS secrets in the
browser bundle**.

---

## 24. Required Playwright flows

(1) draft→backtest→mandate→provision; (2) creation fee→refund owed; (3) testnet
funding intent; (4) wrong chain; (5) chain confirmation→Lighter pending→settled;
(6) readiness blockers; (7) testnet activation when permitted; (8) authoritative
execution timeline; (9) strategy update; (10) two-step risk increase; (11)
immediate risk reduction; (12) user halt; (13) emergency exit incomplete; (14)
recovery; (15) credential revocation; (16) withdrawal-readiness blockers; (17)
independent emergency gateway; (18) email+push verification; (19) eligibility
expiration; (20) notification failure not blocking emergency handling. **No mainnet
transaction occurs in automated E2E** (testnet/fixtures only; deposits use the
fail-closed registry so real mainnet deposits are impossible).

---

## 25. Security review (planned)

Browser-bundle secret scan (no signer/KMS/provider secrets, no fencing tokens);
CSP review; XSS/unsafe-HTML review; **wallet-transaction verification** (the UI
submits only backend-generated verified calldata; a test proves no arbitrary
calldata is constructible client-side); CSRF/session review; authorization tests
(cross-agent, environment); replay/idempotency tests; emergency-route abuse tests;
clickjacking (X-Frame-Options/frame-ancestors); dependency/supply-chain scan;
analytics redaction; error-reporting redaction. Independent frontend security + UX
review before completion.

---

## 26. Rollout

Consumer routes stay hidden/disabled until their backend services and gates are
ready; **no partially-functional mainnet controls are exposed.** Order: (1)
internal component testing; (2) testnet read-only dashboard; (3) testnet funding UI
**after contract verification** (registry VERIFIED); (4) testnet agent lifecycle;
(5) emergency-path drill; (6) controlled internal mainnet dry run; (7) public
availability **only after Plan 6 gates**. Feature-gating is server-authoritative
(the readiness/aggregation responses), never a local flag.

---

## 27. Plan 5 end-state

Code-complete when: the active consumer app uses the real versioned APIs; no
paper/simulation interface remains (historical backtests remain, labeled); creation
/ funding / readiness / dashboard / risk / emergency / recovery / revocation /
withdrawal-readiness / email / push / eligibility / notifications are implemented;
testnet flows are usable when their verified gates allow; mainnet activation stays
blocked by unresolved launch gates; the frontend never receives signer/KMS secrets;
authoritative state comes from the backend; component + Playwright suites pass; the
production build succeeds; an independent frontend security + UX review completes;
no paper/simulation path returns.

---

## Decisions requiring approval before implementation

- **P1** Promote the shared frontend layer into `packages/purp-client` (generated
  types + typed client) consumed by both apps.
- **P2** HTTP `Idempotency-Key` is the edge dedup; each domain service’s internal
  key is authoritative for financial effect.
- **P3** Resolve owner + subaccount at the router from `StrategyAgent.owner` /
  `venue_account_index`; never trust client-supplied `user_id`/`subaccount_index`.
- **P4** `MAINNET_BLOCKED` is a readiness-derived presentation state from the
  authoritative response (or, if you prefer, add it to the backend enum).
- **P5** Plan 5 removes paper from the agent product (`apps/app`) + shared client;
  the `apps/web` vaults paper surface is coordinated with Plan 6.
- **P6** Add read-only recovery-status and reconciliation/quorum projections (the
  services are in-memory today) so the UI reads authoritative snapshots.
- **P7** Keep the single EIP-191 auth flow; do not introduce Privy/SIWE; add
  chain-switching + wallet-mismatch handling.
- **P8** Server state via TanStack Query; **P9** OpenAPI→TS codegen gated by the
  existing drift check.
- **New backend router package `app/v1/live/`**; the orchestrator owns
  `main.py` registration and the `openapi/openapi.json` re-export.

**Stop.** Awaiting approval of this pre-execution report. No Plan 5 implementation
code will be written until approved.
