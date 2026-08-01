# Plan 4 — Completion Report

Funding, fees, eligibility, and notifications. All work is **code-complete and
locally verified with fixtures**. No real funding, provider integration, or fee
collection was executed. **Plan 5 has not been started.**

**Branch:** `live-trading/plan-4` from `32eeab7`. **11 commits, 59 files,
+6898/-2.** Alembic head `live05fundfee01` (single head; `down_revision =
live04sigemg01`).

## Completion-status taxonomy (as required)

| Level | Applies to |
|---|---|
| ✅ **Locally verified code** | Pure HWM/fee core; deposit state machine; fail-closed deposit intents + closed call builder + twelve-condition settlement; external-funding reconciliation; withdrawal readiness; creation-fee saga; immutable HWM accounting + collection-safety (defer-only); Decision A2 eligibility + wallet screening; email/push verification; incident dispatcher + webhook security; DB-backed readiness adapters; schema + migration up/down/re-up |
| 📦 **Provider/chain configuration** | The verified-contract registry model + evidence doc exist; production has **no `VERIFIED` entry** (deposits fail closed). Provider ports exist with fail-closed defaults; **no real provider bound**. |
| ▶️ **External verification completed** | *None from this sandbox.* |
| ⛔ **External verification still blocked** | Real RH testnet USDG deposit; real Lighter collateral credit; reorg/finality; provider webhook verification; real email/push delivery; wallet screening; fee-collection mechanism (after its architecture is approved). Plus all Plan 3 BLOCKED_REQUIRED gates. |

**Fee accounting is complete while collection remains `ACCRUED_UNPAID`** — there
is no approved collection mechanism, so no collection is performed.

## Decisions honored
A1 (live Lighter-authoritative ledger; V1 math reused, not V1 persistence);
A2 (conservative eligibility action mapping, no auto-flatten on a label);
A3 (fee collection strictly deferred; `ACCRUED_UNPAID` only; separate decision
report written; no adapter); A4 (provider-agnostic ports, fail-closed defaults,
no provider bound); A5 (cash-flow-adjusted HWM; withdrawals never reset it;
deposits never profit; no ordinary accounting reset).

## Verification performed (this sandbox)
- **Full backend suite (clean run):** `2483 passed, 2 skipped, 2 failed`, no
  errors (+112 tests over the 2371 baseline). The two failures are the documented
  pre-existing `test_v1_public_subresources.py` baseline failures — the only
  accepted failures, unrelated to Plan 4.
- **Plan 4 tests:** shared core 125 (+20 new); Plan 4 trading 115+
  (funding 27, fees 11, compliance 28, notifications 34, models 9, readiness 7).
- **Migration** `live05fundfee01` up → down → re-up on disposable SQLite: clean,
  single head. PostgreSQL up/down/re-up remains BLOCKED_REQUIRED.
- **Independent accounting + security review:** verdict changes-required →
  **all High and Medium findings fixed** (High: non-idempotent settlement double-
  crediting the ledger; Medium: illegal-transition swallowing / false SETTLED).
  Fixes verified by a new idempotency+persisted-state test. Remaining items are
  Low/nit and recorded below.
- **Audits:** no TODO/FIXME in Plan 4 code; no `float(` in money paths; no
  plaintext key/token/PII persistence (email/token stored as SHA-256 hashes,
  push as opaque endpoint refs, funding as tx hashes/addresses only); no signer
  is invoked anywhere in Plan 4 and the closed call builder cannot express a
  transfer/withdrawal.

## Key invariants (all enforced)
- A chain receipt alone never settles a deposit (twelve conditions incl. Lighter
  credit + clean reconciliation); a Lighter increase without a matching intent →
  `EXTERNAL_FUNDING` incident, never silently attributed.
- Deposits only add external collateral; they never change mandate, effective
  risk, ceilings, positions, or the HWM.
- No generic contract-call builder; only `approve`+`deposit` with `address`/
  `uint256` args; transfer/withdrawal unrepresentable; the API never signs.
- Deposit intents fail closed unless a `VERIFIED`, internally-consistent registry
  entry exists; testnet stays blocked (chain 46630 vs `layer1BasicInfo` 123456;
  testnet USDG has no bytecode on 46630 — see the unresolved-testnet decision).
- 20 USDG creation fee is exact; settling never activates a signer policy;
  failure-after-payment yields an immutable `REFUND_OWED` (never mislabeled).
- Performance fee = 10% above a cash-flow-adjusted HWM; deposits never profit;
  withdrawals never reset the HWM; losses recovered before another fee; obligations
  `ACCRUED_UNPAID`; collection only defers/blocks and never transfers/uses signer.
- Eligibility fails closed; production provider defaults `PROVIDER_UNAVAILABLE`;
  readiness production defaults remain the closed Plan 3 stubs (not weakened).
- Notifications: hashes-only secrets; dedup by material key; dispatcher never
  breaks the emergency path; webhook HMAC + freshness + replay + allowlist.

## Not done / deferred (disclosed)
- **HTTP routers / frontend contracts** for the new capabilities are **not
  wired** (`apps/api/app/main.py`, `apps/web`); the OpenAPI snapshot is
  unchanged. The services are complete and unit-tested; API/UI exposure is a
  thin follow-on. Production consumer activation remains **disabled**.
- **No provider selected** (A4) — a provider decision report is required before
  binding any eligibility/sanctions/email/push provider.
- **Fee-collection mechanism** undecided (A3) — obligations stay `ACCRUED_UNPAID`.
- Low/nit review items retained: positional deposit-ABI arg mapping (guarded by
  the verified registry + settlement re-check); dispatcher DB-integrity race on
  concurrent duplicate dispatch (sender-failure guarantee holds); email verify
  attempt-consumption edge; creation-fee `amount_base_units` nullable-with-CHECK
  cosmetic. None are correctness/security-blocking.

## Remaining limitations (must run in the external environment)
All Plan 3 BLOCKED_REQUIRED gates remain enforced and un-bypassable, plus the
Plan 4 external gates listed above and the testnet-deposit boundary (UNRESOLVED-A
through -F in the funding-contract evidence). None were executed here and none
may be bypassed by configuration or frontend flags.

Stopping here per instruction — **Plan 5 not begun.**
