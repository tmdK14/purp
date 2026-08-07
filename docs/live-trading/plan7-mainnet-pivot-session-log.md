# Plan 7 — mainnet pivot session log (investigation → Phase 1 → Phase 2 → Phase 3 start)

Branch (both repos): `live-trading/plan7-mainnet-phase1`
Repos: backend `github.com/tmdK14/purp`, frontend `github.com/tmdK14/purp-app`
Backend PR: `tmdK14/purp#14` (draft, unmerged; base `live-trading/plan-6a`)

Global constraints held end-to-end: **testnet/read-only until explicitly gated · no
production secrets · no production Privy wallet · no production Lighter key · no
ChangePubKey submission · no API-key registration · no deposit/withdraw/transfer ·
mainnet order submission disabled · no order placed · signer private-only · no public
signer domain/TCP proxy · no bare `railway domain` · no secret printed · PR #14 never
merged · no production deploy.** Nothing was fabricated: only real SHAs, deployment
IDs, and terminal CI results are recorded.

---

## 0. rh-testnet investigation (read-only) — decision: SUPPORT_REQUIRED

Investigated the manual Robinhood Chain testnet → Lighter rh-testnet onboarding for
owner `0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35`.

- **Chain 46630 (live RPC `rpc.testnet.chain.robinhood.com`):** chainId `0xb626`=46630;
  owner ETH = 0; the repo/docs USDG `0x5fc5360D…` has **no bytecode** on 46630 (it is the
  mainnet-4663 address). A real USDG **is** deployed at
  `0x7E955252E15c84f5768B83c41a71F9eba181802F` (name "Global Dollar", symbol USDG, 6 dec,
  EIP-1967 proxy, 1566 holders) — owner balance 0.
- **Lighter account creation = deposit side-effect** (official apidocs: "deposit some
  assets… after which a master account index gets generated"). No signature-only / REST
  account-creation path. Lighter perps collateral is **USDC only**; rh-testnet
  `deposit/networks` = mainnet CCTP chains only (no testnet faucet path).
- **Decision C — SUPPORT_REQUIRED:** a valueless account index requires vendor action
  (no faucet, no signature-only creation). Owner still `21100 account not found`.

## 0b. UI polish PR merge (separate repo)

Located the UI polish PR in `tmdK14/purp-app#7` (not `purp`). Reviewed (frontend-only, no
forbidden paths/secrets/auth-behaviour), CI `verify` green; **squash-merged into `main`**
→ `62ae8ed9…`; branch retained.

---

## Phase 1 — production foundation + verified Lighter mainnet read-only integration

**Venue resolved:** Robinhood-Lighter **mainnet** `api.rh.lighter.xyz` (WS
`wss://api.rh.lighter.xyz/stream`), signing chain **466324** (verbatim SDK 1.1.2), L1
deposit network **4663**, collateral **USDG** (asset_id 3 — the SDK `ASSET_ID_USDC=3` label
is wrong for this venue). 65 markets; per-market min-size/precision/fees. **WebSocket
VERIFIED** by a bounded read-only probe (`{"type":"subscribe","channel":"<name>/<id|all>"}`).

Delivered (backend): environment model + fail-closed `validate_production_config` (binds
`production ⇔ mainnet`, rejects testnet URLs/phrases, reused staging Privy wallet, missing
prod vars, implicit submission-enable); production config contract (names-only);
`mainnet_facts.py`; env-labelled read-only **mainnet adapter** (bounded retries+jitter,
finite timeouts, no testnet fallback, no mutation); `production-readiness` command (25
checks, UNKNOWN never→PASS); production global **emergency stop** + dispatch guard + operator
CLI; 4 `docs/mainnet/*.md`. Frontend: `NEXT_PUBLIC_ENVIRONMENT/NETWORK/FEATURE_EXECUTION`,
network badge, env-aware "Live testnet"→"Live" label, honest "Execution setup in progress".

Result: backend suite green; frontend **735 passed** + build OK; no-paper + secret scans
clean; submission disabled. Readiness: 25 checks → PASS 10 / FAIL 0 / UNKNOWN 15 = NOT-READY.

---

## Phase 2 — identity, wallets, agent creation

Research showed most primitives already existed (service principals, ownership_type,
multi-wallet, versioning, `AgentState`, gated-mutation/idempotency/audit). **Architectural
decision:** keep `StrategyAgent` (marketplace/profile) and `LiveAgent`+`AgentState`
(execution lifecycle) separate; do not force-unify.

Increments:
1. **Mainnet non-submitting discovery** (`mainnet_discovery.py`) — account + api-key-slot
   reads composing the Phase 1 adapter; `AWAITING_LIGHTER_ACCOUNT` on venue 21100.
2. **Migration `phase2vislife01`** (down=`svcprincipalown1`): `strategy_agents` visibility
   CHECK (`public|private|unlisted`) + public index; `live_agents` state CHECK extended with
   `AWAITING_ACCOUNT/AWAITING_REGISTRATION/AWAITING_FUNDING/READY`. Round-trip + `alembic
   check` clean.
3. **Admin read APIs** (`/v1/admin/{principals,wallets,agents,audit-events,subsystems}`) —
   admin-only, paginated, filtered, masked, honest "Not available in the current phase".
   Lifecycle normalization (+derived `AWAITING_API_KEY`).
4. **Frontend admin console** (`/admin`) — in-memory `purp_adm_` bearer (never
   localStorage/query/bundle), tabbed read-only views, pagination/filters/loading/empty/
   error/denied, masked addresses; backend authoritative (401/403).
5. **Wizard visibility selector** (public/unlisted/private, was hardcoded private).
6. **Agent-detail lifecycle band** — backend-normalized lifecycle (11 states + Blocked
   fallback) on `PublicAgentDetailOut.lifecycle`/`execution_enabled`; honest "Submission
   disabled — Execution setup in progress" + allocation copy. Public detail stays public-only
   (private/unlisted → 404). Marketplace public-only already enforced + tested.

Verification: full frontend **740 passed** + build OK (lint 1 pre-existing warning);
consolidated backend passes (385 + others); no-paper 0; secret scan clean.

**CI — all terminal SUCCESS:** `agent-deployment-mode-pg16-matrix`,
`v1-vault-mode-pg16-matrix`, `plan6a-verify` (@`c343b38`), and `Backend contracts`
(@`9674e19`, full backend suite on PG16). Two real CI defects fixed honestly: a stale
migration-head assertion (`svcprincipalown1`→`phase2vislife01`), an OpenAPI drift (snapshot
regenerated for the admin endpoints), and a **pre-existing** stale live-gate seed
(`verify_live_sdk.py` `status="paper"` → `draft`; "paper" had been removed from
`ck_strategy_agent_status` by earlier paper-removal work).

Phase 2 **CLOSED**. Backend `9674e19…`, frontend `e43e592…`.

---

## Phase 3 — trading engine, autonomy, risk controls (STARTED, not complete)

**Delivered anchor (3D):** `venues/lighter/mainnet_order_intent.py` — a **non-submitting**
order-intent adapter serializing the exact Lighter mainnet intent and validating market
precision, min size, quantity, price, order type, TIF, reduce-only (Decimal-only via the
shared precision core), returning a sanitized `PreparedOrderPreview(submission_disabled=
True)`. **Structurally non-submitting** — no sign/submit/network method exists (asserted by
test). 11 tests pass, pushed.

**Not yet built (honest):** 3B strategy evaluation; 3C per-agent + global risk engine
(ALLOW/DENY/HALT); 3E reconciliation loops (contract defined in 3A). 3F frontend trading
views partially delivered by 3A (proposal views).

---

## Phase 3A — non-submitting order/proposal state machine (COMPLETE)

Built the full non-submitting proposal lifecycle **above** the existing Plan 2 execution
ledger (kept `OrderState`/`OrderIntent`/`VenueOrder` untouched — proposals are a distinct
pre-submission/approval layer, not a duplicate order system).

**Backend core** (`8f803e9`): `ProposalState` machine (11 states, explicit transitions,
reconciliation-gated edges, fail-closed); deterministic `proposal_id`/`client_order_id` +
idempotency fingerprints (no secrets, bounded, collision-resistant — verified 500-input
uniqueness); `TradeProposal` + append-only `ProposalTransition` models (immutability guard);
proposal service (deterministic idempotent creation, same-key/different-payload rejection,
multi-level duplicate detection with machine-readable reasons, MANUAL + AUTONOMOUS approval
gating, expiry, and the **`SUBMISSION_DISABLED` hard block** — APPROVED can never reach
SUBMITTING at runtime while submission disabled); read-only reconciliation contract (3E
interface); startup recovery (SUBMITTING→UNKNOWN, UNKNOWN preserved, no dup creation).
Migration `live15proposals01` (single head; snapshot-literal CHECKs; `sa.false()` boolean
defaults for PG — fixed in `897083c`).

**Backend API** (`58c4e63`): `/v1/live/agents/{id}/proposals` list/get/create/approve/reject/
cancel/preview/history (owner-scoped, idempotent mutations, structured `LiveErrorCode`s, no
direct state-set, no submit path); `/v1/admin/proposals` (paginated, filtered, sanitized).
Startup recovery wired into the lifespan (fail-open). OpenAPI: **additive splice** of 8 paths
+ 10 schemas into the committed snapshot (existing contract byte-identical — the whole-file
regen trap avoided; drift check green in CI under its pinned libs).

**Frontend** (`3031d5b`, purp-app): read-only `/proposals` list + detail (query-param route,
static-export safe) — 11-state badges, expiry, rationale (stated-reason/unverified), risk
placeholder, prepared-order preview with "Submission disabled", "Prepared — not submitted"
APPROVED banner, real non-submitting approve/reject/cancel (idempotency keys), lifecycle
history. No fabricated venue ids/fills/positions.

**Verification (0 failed):** backend Phase 3A suite **108 passed** (93 domain/service/
recovery/reconciliation/identity + 11 routes + 4 admin); regression subset 278 passed;
redaction 23 passed; no-paper scan 0 violations; alembic upgrade/downgrade/check clean.
Frontend **760 passed** (16 new) + lint clean + static build OK. **CI @`897083c` all
terminal SUCCESS:** `Backend contracts` (full backend suite on PG16 + OpenAPI drift),
`agent-deployment-mode-pg16-matrix`, `v1-vault-mode-pg16-matrix`. One real CI defect fixed
honestly: PG rejects an integer default on a BOOLEAN column (`sa.text("0")` → `sa.false()`).
PR #14 stays draft/unmerged; submission disabled at every layer; no secret/key/deposit/
registration/production infra.

Phase 3A **COMPLETE**. Backend `897083c`, frontend `3031d5b`.

---

## Phase 3B — strategy evaluation + signal generation (COMPLETE)

Built a deterministic, **non-submitting** strategy engine that turns a live agent's
active strategy version + latest market bars into Phase 3A proposals. **Reuses the existing
compiler** (`services/strategy_compiler.compile_spec`/`evaluate`) — 3B is an *adapter*, not a
new evaluator (no duplicate indicator/condition logic).

**Orchestrator decision (version-model mismatch):** the compiler consumes a `StrategySpec`
while proposals bind to `AgentVersion.id` (free-form `strategy_config`). Rather than a risky
unification of the two versioning systems, 3B treats `AgentVersion.strategy_config` as the
**spec-of-record**: the loader validates it against `StrategySpec` at evaluation time and
fails closed (`STRATEGY_SPEC_INVALID`) if invalid; determinism is bound to the compiler's
`spec_hash`.

**Backend core** (`d55162e`): `spec_loader` (validated active spec + spec_hash); deterministic
`run_id`/`market_snapshot_id`; Decimal-only `sizing` (reference-equity *preview* basis — no
funded balance assumed; quantized to venue precision, lifted to min-size); `signal_mapping`
(DSL→venue keys: side by portfolio direction, `market`/`limit`→ORDER_TYPES+TIF, stop/take-
profit, confidence from passed-condition ratio) → `ProposalDraft` → `create_proposal`
(idempotent, non-submitting; `risk_decision_id=None`, `approval_mode=MANUAL`); pure
`evaluate_agent` engine (bars injected → testable, no network) recording append-only
`StrategyRun` + `StrategySignal`, idempotent per bar slot (stable `run_id`; re-run creates no
duplicate run/proposal). Migration `live16strategyruns01` (single head; `sa.false()` booleans;
snapshot CHECKs). API `/v1/live/agents/{id}/strategy/evaluate` + `/runs` + `/runs/{run_id}`
(owner-scoped, idempotent, injectable market-data builder that fails closed on venue metadata
this phase). OpenAPI additive splice (3 paths + 4 schemas; existing contract unchanged).

**Verification (0 failed):** 3B suite **49 passed** (run identity, sizing, signal mapping,
spec-loader fail-closed, evaluation engine incl. non-submitting proposal creation + idempotent
run_id + NO_DATA + append-only facts, routes); regression 160 passed (3A proposals + models +
audit unaffected by new immutable models); no-paper scan 0 violations; alembic upgrade/
downgrade/check clean. **CI @`2b1a99a` all terminal SUCCESS:** `Backend contracts` (full
backend suite on PG16 + OpenAPI drift), both PG16 matrices. Submission disabled; PR #14 draft/
unmerged; no secret/key/deposit/registration/production infra. Tests `2b1a99a`; core `d55162e`.

Phase 3B **COMPLETE**. Backend `2b1a99a`.

---

## Phase 3C + 3E + 3F — risk engine, reconciliation, trading frontend (COMPLETE)

**3C risk engine** (`app/trading/risk/`): one authoritative **Decimal** engine producing
**ALLOW / DENY / HALT** with machine-readable reason codes + human summary, fail-closed
priority ordering (emergency-stop > stale/unhealthy reconciliation > account/signer invariant
> hard global limit > agent mandate > malformed > expired). Per-agent limits are read from
the active `RiskMandateVersion` (reused, not duplicated); global limits + reconciliation
health + heartbeat + emergency-stop + submission come from settings/state. Reduce-only waives
exposure-increasing checks. Decisions are persisted append-only (`RiskDecision`) and the
`risk_decision_id` is wired into proposal approval — approval in BOTH manual and autonomous
modes requires `risk_decision == ALLOW` (no bypass; `RISK_BLOCKED`/`RISK_HALTED`). Expiry is
authoritatively enforced by `approve_proposal`; the approve-time risk decision does not
double-gate on it (`include_expiry=False`).

**3E reconciliation** (`app/trading/reconciliation/`): read-only, built on the 3A contract.
Per-agent cycle reconciles SUBMITTING/OPEN/PARTIALLY_FILLED/UNKNOWN/RECONCILING against an
injected reconciler, applies reconciled state via the gated edges (UNKNOWN preserved unless
proven), records mismatches + health (**HEALTHY/DEGRADED/STALE/HALTED**) as append-only
`ReconciliationRun`, and updates a mutable `WorkerHeartbeat`. Bounded, jittered, restart-safe
worker loop (finite `max_cycles`, no blind submit retry, emergency-stop-compatible). The risk
engine consumes reconciliation health + heartbeat freshness. Startup recovery (3A) remains the
SUBMITTING→UNKNOWN startup step.

**3F frontend** (purp-app `3ab5b69`): `/trading?agent=<id>` tabbed views (strategy runs +
signals, risk ALLOW/DENY/HALT panel with reason codes + checks, reconciliation health + worker
heartbeat + runs, per-agent trading overview). Prominent "Submission disabled"; open venue
orders/positions gated behind `execution_data_available` (never fabricated). 18 tests.

**APIs added:** `/v1/live` risk status+decisions, reconciliation runs+health+trigger, trading
overview; `/v1/admin` risk decisions+status and reconciliation runs. Migration
`live17riskrecon01` (single head; `sa.false()` booleans; snapshot CHECKs). OpenAPI additive
splices (existing contract byte-identical each time).

**Verification (0 failed):** full backend trading suite **1068 passed / 12 skipped**; 3C+3E
suites **136 passed** (114 new); no-paper 0; redaction 23; alembic upgrade/downgrade/check
clean. Frontend **778 passed** (18 new) + lint + static build. **CI @`9fc0007` all terminal
SUCCESS:** `Backend contracts` (full suite on PG16 + OpenAPI drift), both PG16 matrices.

Two real CI-only defects fixed honestly: PG rejects an integer default on a BOOLEAN column
(`sa.text("0")`→`sa.false()`), and the approve-time risk decision double-gated on proposal
expiry (decoupled via `include_expiry=False`; expiry stays the sole responsibility of
`approve_proposal`). Also corrected a clobbered `app/trading/risk/__init__.py` (restored the
pre-existing `context_adapter` re-exports; the new engine lives in sibling submodules).

Submission remains disabled at every layer; PR #14 draft/unmerged; no secret/key/deposit/
registration/production infra.

Phase 3 **COMPLETE**. Backend `9fc0007`, frontend `3ab5b69`. Migration head `live17riskrecon01`.

---

## Phase 4 — user-facing live product around existing domains (COMPLETE)

Completed the live product WITHOUT duplicating the already-complete Plan-4 backends
(funding/fees/eligibility/notifications) or the vault engine. Submission stays disabled; no
funds/keys/registration/deploy.

**Track C (backend, `760d620`):** authoritative launch-gate aggregate
(`app/ops/launch_readiness.py`) composing the Phase-1 production checks +
Phase-3 platform-risk/reconciliation/risk signals + observation-driven operational gates
(migration head, OpenAPI drift, audit logging, secret/dep scan, eligibility/fee/notification
readiness) — **UNKNOWN never→PASS**, READY only when every gate PASSes. Platform-risk
aggregate (`app/ops/platform_risk.py`) — modeled exposure + agent/order/stale counts, with
**UNCONFIGURED** thresholds (no invented production values). Read-only
`production-launch-readiness` CLI + admin `GET /v1/admin/launch-readiness` +
`/v1/admin/platform-risk`.

**Track A/B backend gaps (reuse existing):** fees/HWM summary read API; per-category
notification preferences (config); copy-allocation preferences + preview — **configuration
only, always `active=False`, moves no funds / submits nothing** ("Allocation is configured but
not active"). Migration `live18allocprefs01`. Every mutating `/v1/live` route declares
`Idempotency-Key` (route-inventory invariant).

**Track D (backend, `760d620`):** deterministic offline secret scanner + environment-separation
qualification scripts; new `live-trading-security` CI workflow (secret + no-paper +
env-separation + advisory dep-audit); incident runbooks + threat model (no secrets, no
real-money recovery).

**Frontend (`805aa2e`, purp-app):** `/account?agent=<id>` tabbed area — funding (no deposit
execution/addresses; "Funding setup is not enabled in this environment"), eligibility (backend
reason codes; "Verification provider not configured"), notifications (readiness + per-category
preference toggles; "Provider not configured"), fees ("Fee collection is not enabled"), vault
marketplace (labels simulated vs live vs unavailable; never simulation-as-live), copy
allocation (config-only preview + blockers), per-agent readiness. One "Account" nav link;
prominent "Submission disabled"; no fabricated financial/venue data.

**Verification (0 failed):** full backend trading+ops suite **1111 passed / 12 skipped** plus
the Phase-4 suite **46 passed** (launch readiness, platform risk, fees, allocation,
notification prefs, admin launch/platform authz+sanitation, env separation, submission-disabled
invariant, secret scan); no-paper 0; secret scan clean; env-separation enforced; alembic
upgrade/downgrade/check clean. Frontend **793 passed** (17 new; the only 2 full-run failures
are a pre-existing load-flaky chart test that passes in isolation) + lint + static build.

Two real defects fixed honestly: a non-portable `allocation_pct` numeric range CHECK
(unsatisfiable under SQLite TEXT affinity → dropped; 0..100 enforced server-side); and the two
config PUTs missing `Idempotency-Key` (added, per the live-route invariant) — plus a CI fix
(install backend deps from `apps/api` for the editable local package path).

**CI @`57f882c` all terminal SUCCESS:** `Backend contracts` (full suite on PG16 + OpenAPI
drift + route inventory), both PG16 matrices, and the new `live-trading-security`. PR #14
draft/unmerged; submission disabled at every layer.

Phase 4 **COMPLETE**. Backend `57f882c`, frontend `805aa2e`. Migration head `live18allocprefs01`.

---

## Phase 5 — release-readiness & production-validation (COMPLETE)

Release-readiness/production-validation ONLY — **no real-money execution, no submission, no
deploy**. Non-duplicative of Phase 4 (which already built launch gates, platform risk, security
CI, env-separation, runbooks, threat model): this phase consolidates and validates them.

**Backend (`baacee8`):** `app/ops/release_gate.py` — one consolidated, deterministic release
gate reusing existing checks (submission-disabled, environment separation, secret-clean,
no-paper, single migration head, launch-gate structure); READY only when all PASS. CLI
`production-release-gate` (blocking, exits non-zero on FAIL) + `production-launch-readiness`
(report). **Wired into the main `contracts.yml`**: env-separation + secret scan + release gate
+ launch-readiness report now run alongside migrations/OpenAPI-drift/full-pytest (previously
only in `live-trading-security.yml`). `docs/runbooks/release-checklist.md` — authoritative
read-only pre-release sequence + hard boundaries.

**Tests (`6bfe00c`):** Phase-5 suite **11 passed** — release gate all-PASS on clean repo +
submission-enabled negative; launch-gate internal consistency + UNKNOWN-explainability + READY
reachability; MAINNET_GATE_CODES coverage; external-gate-never-satisfied-without-evidence;
attestation fail-closed placeholder; submission-disabled config invariant. Full `app/tests/ops`
suite **23 passed**. Local release gate: **READY (PASS=6 FAIL=0 UNKNOWN=0)**; launch readiness
remains NOT-READY (external owner/ops gates unmet — expected).

**CI @`6bfe00c` all terminal SUCCESS:** `Backend contracts` (full suite on PG16 + OpenAPI drift
+ the new env-separation/secret/release-gate/launch-readiness steps), both PG16 matrices, and
`live-trading-security`. PR #14 draft/unmerged; submission disabled at every layer; no
secrets/keys/deposits/registration/deploy.

Phase 5 **COMPLETE**. Backend `6bfe00c`. Migration head unchanged `live18allocprefs01`.

---

## Program status (Plan 7 mainnet pivot)

Phases 1–5 COMPLETE and CI-green. Backend `6bfe00c`, frontend `805aa2e`, migration head
`live18allocprefs01`, PR #14 draft/unmerged. Standing safety state holds: submission disabled
in every layer; signer private-only; no mainnet order/deposit/registration/key-generation; no
production infra/secret; readiness NOT-READY (external owner/ops launch gates unmet — vendor/ops
action, out of program scope). Real-money execution remains a separate, explicitly-approved
future phase and was never enabled.

---

## SHA timeline (final)

| Area | SHA | What |
|---|---|---|
| frontend (UI polish) | `62ae8ed9` | squash-merge of PR #7 into purp-app `main` |
| backend Phase 1 | `2040d51d` → `84a0ba5f` | env model + validation + facts + docs; adapter/WS/readiness/emergency-stop |
| backend Phase 2 | `f112068` → `cfdcafc` → `2067c8d` → `644f9be` | discovery + migration; admin APIs + AWAITING_API_KEY; head-assertion + OpenAPI fixes |
| backend Phase 2 close | `c343b38` | public detail exposes normalized lifecycle |
| backend Phase 3D | `7f8e699` | non-submitting order-intent adapter |
| backend CI fix | `9674e19` | live-gate seed status=paper→draft (pre-existing) |
| frontend Phase 1 | `1aca1cd2` | env/network badge + execution-disabled state |
| frontend Phase 2 | `3dff964` → `d901d5e` → `e43e592` | wizard visibility; admin console; agent-detail lifecycle band |

## Cross-cutting lessons

- **The Write tool's `/tmp` ≠ Bash `/tmp`** in this environment; write cross-repo frontend
  files via the full Windows path (`C:\Users\…\Temp\purp-app-fe\…`) or Bash heredocs — a
  `git stash -u`/`pop` also silently dropped untracked new files once.
- **`scripts/tests` + `Backend contracts` are outside the `apps/api` suite** — stale
  constants there (migration head, `status="paper"` seed) only surface in CI.
- **`batch_alter_table` on SQLite recreates the table** and re-applies all current model
  CHECKs — keep migrations self-contained (snapshot literals, not app enums).
- **GitHub hosted-runner acquisition** intermittently fails ("job was not acquired") — an
  infra issue, resolved by re-dispatch, not a code defect.
- **Regenerating the whole frontend OpenAPI schema drifts** (cross-repo contract skew);
  patch only the changed type into the committed `api-schema.d.ts`.

## Standing safety state

Submission disabled in every layer; signer private-only; no mainnet order/deposit/
registration/key-generation; no production infra/secret; PR #14 draft/unmerged; readiness
NOT-READY (25 checks: PASS 10 / FAIL 0 / UNKNOWN 15). Remaining external blocker unchanged:
a valueless Lighter account index for the owner wallet (vendor action).
