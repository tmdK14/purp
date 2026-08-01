# Plan 4 — Pre-Execution Report

**Status:** proposal for approval. **No Plan 4 implementation code has been
written.** This report is documentation only.

**Branch base:** Plan 3 approved head `0823549` (see
[plan3-approval-of-record.md](plan3-approval-of-record.md)). All Plan 3
BLOCKED_REQUIRED external gates remain enforced and un-bypassable; production
consumer activation remains disabled. Plan 4 does **not** relax any of them.

**Scope:** Robinhood Chain USDG funding; withdrawal-readiness enforcement; the
20 USDG agent creation fee; per-agent high-water-mark performance-fee
accounting; safe fee collection or deferral; eligibility & compliance gates;
verified email and push readiness; incident notification delivery.

**Design position (resolves the researcher's open question):** Plan 4 funding
and fees operate on the **live, Lighter-authoritative ledger** (`live_*` tables,
`BalanceSnapshot`/`PositionSnapshot`/`VenueFill` from Plan 2 reconciliation), NOT
on the retired V1 paper-vault accounting. The V1 vault modules
(`app/v1/vaults/fees.py`, `nav.py`, `app/v1/money.py`, `app/v1/idempotency.py`,
`app/v1/vaults/system_keys.py`) are reused as **algorithm and utility
references** only; new persistence follows the `live_*` + immutability-guard
convention. No paper/simulation path is reintroduced.

---

## 1. Repository impact

New code is added under `apps/api/app/trading/` (live side), mirroring Plan 1–3
conventions. Exact locations:

### Create (modules)
| Concern | Path |
|---|---|
| Funding models | `apps/api/app/trading/models/funding.py` (new; `live_*` tables) |
| Fee/accounting models | `apps/api/app/trading/models/fees.py` (new) |
| Eligibility/readiness models | `apps/api/app/trading/models/compliance.py` (new) |
| Notification models | `apps/api/app/trading/models/notifications.py` (new) |
| Deposit-intent generation | `apps/api/app/trading/funding/deposit_intent.py` |
| Chain receipt verification | `apps/api/app/trading/funding/chain_receipt.py` |
| Lighter collateral reconciliation (funding) | `apps/api/app/trading/funding/collateral_recon.py` (composes `trading/reconciliation/`) |
| Deposit lifecycle service | `apps/api/app/trading/funding/service.py` |
| Withdrawal-readiness service | `apps/api/app/trading/funding/withdrawal_readiness.py` |
| Withdrawal-intent preparation | `apps/api/app/trading/funding/withdrawal_intent.py` |
| Creation-fee provisioning saga | `apps/api/app/trading/fees/creation_fee_saga.py` |
| Fee ledger (append-only) | `apps/api/app/trading/fees/ledger.py` |
| High-water-mark calculator | `apps/api/app/trading/fees/hwm.py` |
| Collection/deferral service | `apps/api/app/trading/fees/collection.py` |
| Eligibility service | `apps/api/app/trading/compliance/eligibility.py` |
| Wallet screening | `apps/api/app/trading/compliance/wallet_screening.py` |
| Email verification | `apps/api/app/trading/notifications/email_verification.py` |
| Push verification | `apps/api/app/trading/notifications/push_verification.py` |
| Incident notification dispatcher | `apps/api/app/trading/notifications/dispatcher.py` |
| Provider adapters (ports + adapters) | `apps/api/app/trading/notifications/providers/` and `apps/api/app/trading/compliance/providers/` |
| Chain RPC read client | `apps/api/app/venues/robinhood_chain/client.py` (new venue-read package; read-only EVM RPC) |
| Funding config (pinned addresses per env) | `apps/api/app/trading/funding/registry.py` (compile-time pinned, verified in tests; NOT a runtime override) |
| Pure fee math (Decimal) | `packages/purp_trading_core/purp_trading_core/fees.py` (shared, pure) |
| Deposit/withdrawal state machines | `packages/purp_trading_core/purp_trading_core/funding_states.py` (pure) |

### Modify
| File | Change |
|---|---|
| `apps/api/app/trading/models/immutability.py` | add every new append-only model to `IMMUTABLE_MODELS` |
| `apps/api/app/trading/readiness.py` | implement real `EligibilityPort`/`NotificationReadinessPort` backed by the new services (defaults stay fail-closed) |
| `apps/api/app/main.py` | register new `v1` routers; start funding-reconciliation / notification-dispatch loops in lifespan |
| `apps/api/app/v1/` (new `*_routes.py`) | funding, withdrawal-readiness, creation-fee, eligibility, email/push verification, incident-status routers |
| `apps/api/app/v1/schemas.py` (or new `schemas` module) | request/response contracts |
| `openapi/openapi.json` | regenerate via `scripts/export_openapi.py` (enforced by `test_openapi_contract.py`) |
| `apps/web/lib/api.ts`, `apps/web/lib/types.ts` | client contracts for deposit-intent, withdrawal-readiness, creation-fee, eligibility, email/push, incidents |
| `apps/api/requirements*.txt` | add provider SDKs + an EVM RPC/ABI decode lib (e.g. `web3`/`eth-abi`) — read-only use |

### Retire
- Nothing is deleted. The V1 paper-vault write paths remain frozen/read-only;
  Plan 4 must not write to `paper_balances*`. No new dependency on the frozen
  paper path is introduced.

### Migrations
- One new Alembic revision `apps/api/alembic/versions/YYYYMMDD_HHMM_live05_funding_fees.py`,
  `revision='live05fundfee01'`, **`down_revision='live04sigemg01'`** (current
  single head — confirmed). Tested up/down/re-up on SQLite locally; PostgreSQL
  up/down/re-up is an external BLOCKED_REQUIRED gate (see §19).

### Operational jobs & runbooks
- Jobs: `apps/api/app/jobs/funding_reconcile.py`, `fee_accrual.py`,
  `notification_dispatch.py` (loops registered in `main.py` lifespan, fenced by
  `trading/coordination/agent_lock.py`).
- Runbooks (docs/runbooks/): `deposit-stuck.md`, `deposit-reorg.md`,
  `creation-fee-refund.md`, `fee-collection-blocked.md`,
  `eligibility-provider-outage.md`, `notification-outage.md`,
  `withdrawal-readiness.md`. Baseline doc: `docs/live-trading/plan4-baseline.md`.

---

## 2. Robinhood Chain funding contract — verification

**Verification method & provenance key.** Each fact is tagged:
**[LIVE]** = independently retrieved from the live chain/API on **2026-08-01**
from this environment; **[OFFICIAL]** = official Lighter/Robinhood documentation
(recorded in [lighter-robinhood-verification.md](lighter-robinhood-verification.md));
**[PINNED-SDK]** = behavior of the pinned `lighter-sdk==1.1.1`; **[INFERRED]** =
derived, not directly proven; **[UNRESOLVED]** = must be verified in Plan 4
before the dependent code is trusted. **Repository configuration was NOT used as
proof.**

### Confirmed [LIVE] 2026-08-01

| Item | Mainnet | Testnet |
|---|---|---|
| RH chain id (RPC `eth_chainId`) | **4663** (`0x1237`) | **46630** (`0xb626`) |
| Lighter API host | `api.rh.lighter.xyz` | `api.rh-testnet.lighter.xyz` |
| `layer1BasicInfo.chainId` | **4663** | **123456** ⚠ (see UNRESOLVED-A) |
| ZkLighter contract | `0x94bAB9693Ba2f6358507eFfcbd372b0660AFfF9d` | `0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8` |
| USDG contract (API field `USDCContract`) | `0x5fc5360D0400a0Fd4f2af552ADD042D716F1d168` | `0x581f62c0901d4dce2553cb6140dBb4CeE533d834` |
| Faucet contract | (none returned) | `0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0` |

- **USDG token [LIVE]:** on mainnet, `decimals() = 6`, `symbol() = "USDG"`,
  contract has bytecode (proxy). **Token decimals = 6.** The API field name is
  `USDCContract` on both deployments — **adapters must not infer the symbol from
  the field name** (pin the address, verify `symbol()`/`decimals()` on-chain).
- **20 USDG in base units [LIVE-derived]:** `20 × 10^6 = 20_000_000`.
- **ZkLighter mainnet [LIVE]:** contract has bytecode; RH chain is a live
  Arbitrum-Nitro L2 (client `nitro/v3.x`), block height ~24.9M, native gas
  ~0.02 gwei.
- **Deposit interface [OFFICIAL]:** ERC-20 `approve(spender=ZkLighter, amount)`
  then a `deposit`-family call on the ZkLighter contract, **signed by the user's
  own wallet on the host chain**. Exact selectors/ABI = **UNRESOLVED-B**.
- **Withdrawals [OFFICIAL]:** "secure withdrawals" go **only to the account's own
  L1 address** and can be signed by an API key; fast withdrawals / transfers to
  other L1 addresses **require the user's Ethereum wallet key**. Reinforces the
  Plan 3 signer prohibition on signing withdrawal/transfer tx types.
- **Read APIs [OFFICIAL]** present on the RH deployment: `account`,
  `accountsByL1Address`, `deposit_history`, `withdraw_history`,
  `transfer_history`, `nextNonce`, `orderBookDetails` (precision), `assetDetails`.
- **SDK [PINNED-SDK]:** `lighter-sdk==1.1.1`, base URL is a constructor param; no
  existing deposit/withdraw source in the repo (greenfield).

### UNRESOLVED — must be verified before dependent code is trusted
- **UNRESOLVED-A (testnet deposit L1):** the testnet USDG address has **no
  bytecode on the RH testnet RPC (chain 46630)** [LIVE], while testnet
  `layer1BasicInfo.chainId = 123456`. The RH-testnet Lighter's deposit contracts
  are therefore anchored to a **different L1 (chain 123456)** than the RH testnet
  application chain. The correct testnet deposit RPC endpoint, chain id, USDG
  `decimals()`/`symbol()`, and faucet chain **must be resolved** before testnet
  deposit-intent construction. Blocks the testnet deposit gate (§19).
- **UNRESOLVED-B (deposit ABI):** exact `approve`/`deposit` selectors, argument
  order/units, and the deposit event/log signature — verify against the deployed
  ZkLighter ABI (proxy; resolve implementation) + pinned SDK.
- **UNRESOLVED-C:** minimum deposit / withdrawal amounts, `assetDetails`
  precision, and per-market collateral rules.
- **UNRESOLVED-D:** deposit finality assumptions (Nitro soft finality vs L1
  settlement; reorg depth) and Lighter's crediting latency/semantics after an L1
  deposit confirms.
- **UNRESOLVED-E:** gas-token identity/symbol on RH chain (native gas confirmed
  by non-zero `eth_gasPrice`; symbol not proven), and whether the user needs a
  separate gas balance to deposit.
- **UNRESOLVED-F:** contract upgradeability/address-discovery policy — whether
  `layer1BasicInfo` is the authoritative discovery source and how upgrades are
  signaled; pin addresses per env and re-verify on deploy.

These UNRESOLVED items are **research/verification tasks in the report**, not
code — they are listed again as external gates in §19.

---

## 3. Funding boundary

**Public API MAY:** create an *unsigned* deposit intent; return exact chain id,
ZkLighter + USDG addresses, amount (base units), and encoded call data for
`approve`+`deposit`; track a user-submitted tx hash; reconcile chain settlement
against Lighter collateral.

**Public API MUST NOT:** sign the user's wallet transaction; receive the user's
private key or seed; construct arbitrary contract calls (only `approve` to the
ZkLighter spender and the pinned `deposit` call are representable — a closed
call-builder, mirroring Plan 3's closed signer union); silently change the
deposit amount; treat a chain receipt alone as completed Lighter funding.

**A deposit is SETTLED only when all hold:** (1) the intended tx is confirmed on
Robinhood Chain; (2) token, amount, sender, recipient, and contract match the
intent; (3) finality requirements (UNRESOLVED-D) are satisfied; (4) Lighter
reports the corresponding collateral increase for the agent's subaccount; (5)
reconciliation is clean. The trading signer is never involved in funding.

---

## 4. Deposit lifecycle

State machine (pure, in `funding_states.py`; persisted append-only with a
current-state pointer):

`CREATED → AWAITING_WALLET → USER_SIGNED → SUBMITTED → CHAIN_CONFIRMED →
LIGHTER_PENDING → SETTLED`, plus terminal/branch states `FAILED`, `EXPIRED`,
`REORGED`, `MANUAL_REVIEW`.

- **Idempotency:** one intent per `(agent_id, subaccount, intent_nonce)`; chain
  confirmation keyed by canonical tx hash; Lighter credit keyed by
  `(subaccount, deposit_event_id)`. Reuses `v1/idempotency.py` +
  `vaults/system_keys.py` key-builder pattern.
- **Replay prevention:** a tx hash may settle at most one intent; a second intent
  referencing the same hash → `MANUAL_REVIEW`.
- **Transaction replacement:** a replaced/sped-up tx (same nonce, new hash) is
  reconciled by matching intent parameters; unmatched value → `MANUAL_REVIEW`.
- **Reorg:** a `CHAIN_CONFIRMED`/`SETTLED` deposit whose tx disappears past the
  finality depth → `REORGED`, collateral effect reversed by a compensating
  ledger entry (never edit history).
- **Duplicate deposit detection:** value received without a matching intent →
  `MANUAL_REVIEW` (credited to reconciliation, never auto-attributed).
- **Cross-agent isolation:** every intent/tx/credit is bound to one
  `(agent_id, subaccount_index)`; no shared mutable state.

**Deposits while an agent is active MUST NOT:** increase risk ceilings; create
additional-risk authorization; immediately resize positions; trigger automatic
deployment of new capital. A settled deposit only updates the collateral ledger;
risk authority remains governed exclusively by the Plan 3 mandate/effective-limit
two-step increase.

---

## 5. Withdrawal readiness

Withdrawal *preparation* requires ALL: agent halted; confirmed flat position; no
active orders; no UNKNOWN orders; clean and recent reconciliation; signer policy
disabled; no emergency exit in progress; no unresolved incident; no unresolved
or valid accrued fee; correct agent/subaccount ownership; eligibility state
permitting withdrawal where legally required.

- The readiness service returns a per-condition checklist; **any** failing
  condition blocks preparation (fail closed).
- The withdrawal flow remains **user-authorized and user-signed** where required;
  the API only prepares an intent (secure withdrawal to the account's own L1
  address).
- **The trading credential must never sign a withdrawal** — enforced by the Plan
  3 closed signer union (withdrawal/transfer tx types are unrepresentable) and
  re-asserted here as a compensating control.

---

## 6. Creation fee

Fee = **exactly 20 USDG (20_000_000 base units)**. Provisioning saga (idempotent,
compensating):

`fee_intent → user authorization/payment → confirmed settlement → subaccount
provisioning → credential/policy provisioning request → activation-readiness →
finalize_fee`.

- **Failure after payment:** automatic refund when technically possible; else an
  **immutable refund obligation** + operational alert; partially-created
  resources disabled; idempotent retry never double-charges (keyed by fee-intent
  id).
- **Hard rule:** settling the creation fee **does not** activate a signer policy.
  All Plan 3 gates and the external BLOCKED_REQUIRED gates still apply; the agent
  reaches at most an "activation-pending" state, never live signing.

---

## 7. Performance-fee definition

Fee = **10% of fee-eligible net realized profit above the per-agent high-water
mark**. Decimal-only (`PreciseNumeric` / `money.py`, scale 18).

Let, per agent subaccount, over the accounting window since the last settled
high-water mark `HWM_prev`:

```
realized_pnl        = Σ realized trading PnL from authoritative fills
funding_pnl         = Σ funding payments received (− paid)
venue_fees          = − Σ maker/taker + venue trading fees
other_trading_costs = − Σ other venue costs
adjustments         = Σ approved external corrections (signed)

net_realized        = realized_pnl + funding_pnl + venue_fees
                      + other_trading_costs + adjustments

cumulative_basis    = net_realized measured on a capital base that
                      EXCLUDES deposits and withdrawals as P&L
                      (deposits/withdrawals move the basis, never profit)

profit_above_hwm    = max(0, cumulative_basis − HWM_prev)
fee_eligible_profit = profit_above_hwm            # gross of this fee
performance_fee     = q(fee_eligible_profit × 0.10)   # Decimal quantize
HWM_new             = max(HWM_prev, cumulative_basis) # only on realization
```

Coverage of the enumerated cases:
- **Deposits:** never profit; increase the basis reference, not `net_realized`.
- **Withdrawals:** reduce basis; **do not** erase prior losses and **do not**
  reset the HWM (unless a separately approved accounting rule says so — none
  assumed here).
- **Creation fee / prior performance fees / refunds / corrections:** carried as
  explicit signed ledger entries; corrections are compensating entries.
- **Externally changed balances / account resets / archival / credential
  replacement:** reconciled into `adjustments` with an authoritative reference;
  never silently absorbed.
- **Partial fills / position transfers (if supported):** accrue only from
  authoritative fills/positions.
- **Loss then recovery:** no fee until `cumulative_basis` exceeds `HWM_prev`
  again (HWM is sticky).

Algorithm reference: `app/v1/vaults/fees.py` (paper HWM engine) — reused as math,
re-implemented against the live ledger in `packages/purp_trading_core/fees.py`.

---

## 8. Realization events

Profit becomes fee-eligible only at **defined realization events**, never from
current unrealized equity. Realization = a reconciled reduction/close of exposure
producing authoritative realized PnL (plus periodic settled funding). Each fee
calculation must reference: authoritative fills; reconciled positions; funding
records; venue fees; strategy & mandate versions; prior HWM; external cash-flow
adjustments; reconciliation reference; **accounting-ruleset version**.
Corrections create compensating entries; settled ledger history is never edited
(immutability guard).

---

## 9. Fee-collection blocker — decision report required (no implementation)

**Confirmed unresolved architecture decision.** Live re-verification and
[lighter-robinhood-verification.md §8.1](lighter-robinhood-verification.md)
confirm there is **no clearly supported venue primitive** allowing Purp to
transfer performance fees from the user's Lighter subaccount to a Purp recipient
with a narrowly scoped credential (transfers to a different L1 address require
the user's wallet key). **This report does not choose a mechanism and proposes no
transfer-through-signer.** Before any collection implementation, a separate
decision report will compare at least:

1. user-signed fee settlement after realization;
2. prepaid / deposit-time fee escrow;
3. separate user-authorized fee allowance or contract;
4. periodic invoice with withdrawal blocking;
5. any officially supported Lighter fee / integrator mechanism;
6. an on-chain Robinhood Chain collection contract.

Each option assessed on: custody; user consent; contract requirements; security;
regulatory implications; failed collection; refunds/corrections; margin safety;
UX; implementation complexity. **Until approved, fees can only be computed and
held as `ACCRUED_UNPAID`.** No arbitrary collateral transfer through the signer
will be built.

---

## 10. Safe collection & deferral

Collection must **never**: create liquidation risk; reduce collateral below the
required margin buffer; interfere with emergency flattening; run while
reconciliation is dirty; run while an order is UNKNOWN; run before all
realization inputs are authoritative.

When collection is unsafe/unavailable: create `ACCRUED_UNPAID`; preserve the
exact obligation (Decimal); block withdrawal where legally/contractually valid;
retry **only** through the approved mechanism (§9); never use the trading signer
as a transfer mechanism. Emergency/reconciliation workflows always preempt
collection (§16).

---

## 11. Eligibility

Automated checks on minimal data: age declaration; IP jurisdiction; wallet
sanctions/risk screening; Lighter availability/account eligibility; consistency
checks; manual-review state; policy version; provider-evidence reference.

States: `APPROVED`, `REJECTED`, `UNKNOWN`, `MANUAL_REVIEW`, `EXPIRED`,
`PROVIDER_UNAVAILABLE`. **Anything other than current `APPROVED` blocks** mainnet
activation, reactivation, and additional-risk authorization (wired through
`trading/readiness.py`, default fail-closed).

Action mapping (proposed, for approval):
- **Requires flattening + halt:** confirmed sanctions hit / jurisdiction became
  prohibited on an active agent.
- **Requires halt only (no forced flatten):** eligibility `EXPIRED` or
  `PROVIDER_UNAVAILABLE` while otherwise healthy — blocks new exposure and
  reactivation; existing healthy exposure is not force-flattened (consistent with
  Plan 3 notification-degradation semantics).
- **Blocks new activity only:** `UNKNOWN`/`MANUAL_REVIEW` at onboarding — no
  activation, no forced action on nonexistent exposure.

No unnecessary identity documents are stored (see §12/§15).

---

## 12. Providers & privacy

For **each** proposed provider (eligibility/sanctions, wallet screening, email,
push, notification), the implementation-gated provider matrix will state: exact
data sent; retention; regional availability; webhook authenticity (signed
webhooks/HMAC); retry behavior; cost model; outage behavior; account-age/
business-verification requirements; test-environment availability. Candidate
categories to be evaluated (selection deferred, documented before adoption):
sanctions/wallet-risk screening API; email delivery + verification; web-push/
device-push service. **No provider is selected in this report.** Selection
requires the documented privacy/operational assessment and approval.

---

## 13. Email & push verification

Mainnet readiness requires: verified email; a successfully tested push
subscription/device; current readiness records; no unresolved delivery
degradation. Design: verification-token storage (hashed, not plaintext); expiry;
replay protection (single-use tokens + nonce); rate limiting; device
replacement; revoked push subscriptions; bounced email; provider outage; user
opt-out; multiple devices; testnet override only via explicit test
fixtures/isolated-testnet config. **Production defaults remain fail closed**
(`ClosedNotificationReadinessPort`).

---

## 14. Incident notifications

Deliver: incident opened; material state update; emergency-exit incomplete;
remaining-exposure changed; signer/venue recovery; credential-revocation status;
recovery available; incident resolved.

- **Deduplication key:** `incident_id + event_type + material_state_version +
  channel` — **not** one notification per retry attempt.
- **Notification failure must never stop emergency handling** (the dispatcher is
  downstream of, and cannot block, the emergency controller).
- Persist delivery attempts, provider references, sanitized errors, final status
  (append-only).

Sources: Plan 3 `HaltIncident`, `EmergencyExitAttempt`, `RecoveryDecision`,
`RevocationRecord`, `ReconciliationIncident`.

---

## 15. Database & migrations

One new revision `live05fundfee01` (`down_revision='live04sigemg01'`). New
`live_*` tables (append-only where noted; `PreciseNumeric` for all money):

| Table | Notes |
|---|---|
| `live_deposit_intents` | append-only; unsigned intent + pinned chain/token/amount/calldata |
| `live_chain_transactions` | observed tx hashes, confirmations, reorg status |
| `live_deposit_reconciliations` | chain↔Lighter match results |
| `live_withdrawal_readiness_checks` | per-condition snapshot |
| `live_withdrawal_intents` | user-signed, own-L1-address only |
| `live_creation_fee_events` | saga steps, append-only |
| `live_refund_obligations` | immutable obligations |
| `live_fee_ledger_entries` | append-only signed accounting entries |
| `live_hwm_state` | current HWM pointer (version-stamped; history append-only) |
| `live_fee_events` | realization-linked fee computations |
| `live_fee_collection_attempts` | append-only |
| `live_fee_corrections` | compensating entries |
| `live_eligibility_decisions` | append-only; provider-evidence ref, no raw docs |
| `live_wallet_screening_decisions` | append-only; screening ref only |
| `live_email_verifications` | hashed tokens, expiry |
| `live_push_subscriptions` | device/subscription refs |
| `live_notification_events` | dedup-keyed |
| `live_notification_delivery_attempts` | append-only; sanitized errors |

Constraints: unique deposit-intent nonce per subaccount; one-tx-hash-settles-one-
intent; unique fee-event per realization; append-only via `IMMUTABLE_MODELS`;
environment separation (testnet/mainnet by DB/schema, per Plan 3).

**Never store:** private keys; wallet signatures beyond necessary tx references;
unredacted provider payloads; unnecessary identity documents. **Applied
migrations are never edited.**

---

## 16. Idempotency & concurrency

Idempotency scopes (all via `v1/idempotency.py` pattern): deposit creation
`(agent, subaccount, intent_nonce)`; chain confirmation `(tx_hash)`; Lighter
credit `(subaccount, deposit_event_id)`; creation fee `(fee_intent_id)`; refund
`(refund_obligation_id)`; realization event `(subaccount, realization_id)`; fee
event `(realization_id)`; collection attempt `(fee_event_id, attempt_no)`;
eligibility request `(agent, policy_version, provider_ref)`; email verification
`(token_id)`; push test `(subscription_id, challenge_id)`; notification delivery
`(dedup_key)`.

Financial state changes run under fenced/serialized workflows
(`trading/coordination/agent_lock.py`). **Emergency and reconciliation workflows
have strict priority over fee collection.**

---

## 17. Test plan (all local, fixture-driven; no live funding)

Required tests (under `apps/api/app/tests/trading/…` and
`packages/purp_trading_core/tests/`): exact chain/contract selection;
wrong-chain / wrong-token / wrong-recipient / changed-amount rejection; duplicate
tx; replaced tx; reorg after confirmation; chain-confirmed-but-Lighter-not-
credited; Lighter-credited-without-intent; deposit does not increase risk limits;
active-agent deposit does not resize position; withdrawal blocked by **every**
readiness condition; duplicate creation fee does not double-charge; failed
provisioning creates a refund obligation; deposit excluded from profit; loss
recovery before fees; funding + venue fees included correctly; partial
realization; fee correction; unsafe margin defers collection; UNKNOWN blocks
collection; reconciliation mismatch blocks collection; provider outage fails
eligibility closed; sanctions rejection; jurisdiction rejection; email token
replay; push subscription revocation; notification deduplication; notification
retry; emergency flow continues despite notification failure; cross-agent
isolation; testnet/mainnet separation; **no arbitrary transfer through signer**;
**no paper/simulation fallback**.

---

## 18. Rollback

**Safe defaults (all fail-closed):** deposits disabled; withdrawals unavailable;
creation-fee charging disabled; fee collection disabled; eligibility not
approved; email/push readiness false; mainnet activation unavailable.

Rollback handling for: DB revisions (down-migration tested; append-only tables
retained for audit, feature-flagged off); partially confirmed deposits (remain in
their lifecycle state → reconciler/`MANUAL_REVIEW`); chain reorg (compensating
reversal); failed Lighter crediting (`LIGHTER_PENDING`→`MANUAL_REVIEW`); partial
agent provisioning (resources disabled, refund obligation); paid creation fee
(refund or immutable obligation); incorrect fee event (compensating correction,
never edit); failed collection (`ACCRUED_UNPAID`); provider outage (fail closed);
notification outage (queue + dedup, never block emergencies).

---

## 19. External verification (BLOCKED_REQUIRED — not executable here)

Plan 4 implements and tests locally with fixtures only. The following require the
isolated external environment and must NOT be claimed as passed from this
sandbox; they extend the Plan 3 gate register:

1. Resolve **UNRESOLVED-A** (testnet deposit L1 endpoint/chain/USDG decimals/faucet).
2. Resolve **UNRESOLVED-B/C/D/E/F** (deposit ABI, minimums, finality/reorg depth,
   gas token, upgrade/discovery) against the deployed contracts.
3. Robinhood Chain **testnet USDG deposit** (real, user-signed).
4. **Lighter collateral credit** for that deposit.
5. Reorg / finality-assumption verification.
6. Withdrawal-preparation verification (secure withdrawal to own L1 address).
7. Provider **webhook authenticity** verification.
8. Real **email delivery**.
9. Real **push delivery**.
10. **Wallet screening** provider integration.
11. **Fee-collection mechanism** — only after its architecture (§9) is approved.

All Plan 3 BLOCKED_REQUIRED gates remain in force and un-bypassable.

---

## 20. Plan 4 required end state

Plan 4 is code-complete only when: user-signed USDG deposit intents exist; chain
+ Lighter reconciliation exist; deposits do not alter risk authority; withdrawal
readiness is strictly enforced; the 20 USDG creation-fee saga exists; immutable
HWM accounting exists; performance-fee obligations calculate correctly; fee
collection uses an explicitly approved mechanism **or** remains safely
`ACCRUED_UNPAID`; eligibility fails closed; verified email and push readiness
exist; incident notification delivery + deduplication exist; no arbitrary
transfer is added to the signer; production consumer activation remains disabled;
external GCP and testnet signing blockers remain enforced; no paper/simulation
path returns.

---

## Proposed decisions requiring approval before implementation

1. **A1 — Ledger authority:** Plan 4 funding/fees operate on the live
   Lighter-authoritative ledger (`live_*`), reusing V1 math but not V1
   persistence. *(Recommended.)*
2. **A2 — Eligibility action mapping** (§11: which changes flatten vs halt-only
   vs block-new). *(Approve or amend.)*
3. **A3 — Fee-collection mechanism** deferred to a separate decision report
   (§9); until approved, fees are `ACCRUED_UNPAID` only.
4. **A4 — Provider selection** deferred to the documented privacy/ops matrix
   (§12); none chosen now.
5. **A5 — Withdrawal/HWM interaction:** withdrawals do **not** reset the HWM
   (no exception rule assumed). *(Approve or specify an exception.)*

**Stop.** Awaiting approval of this pre-execution report. No Plan 4
implementation code will be written until approved.
