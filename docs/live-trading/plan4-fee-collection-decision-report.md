# Plan 4 — Fee-Collection Architecture Decision Report

**Status:** OPEN — awaiting approval. **No collection adapter may be implemented
until one option here is approved.** Until then, all performance-fee obligations
remain `ACCRUED_UNPAID`. The 20 USDG creation fee is **separate** and uses an
explicit user-signed payment flow (not covered by this report).

## Problem
Live re-verification (2026-08-01) and
[lighter-robinhood-verification.md §8.1](lighter-robinhood-verification.md)
confirm there is **no venue primitive** that lets Purp move performance fees from
a user's Lighter subaccount to a Purp recipient using a narrowly scoped
credential: transfers to a **different** L1 address require the **user's wallet
key**; a Purp-held API key can sign only secure withdrawals to the account's
**own** L1 address. Therefore Purp cannot autonomously collect fees, and the
Plan 3 signer must never sign a transfer/withdrawal.

## Evaluation criteria
custody · user consent · contract requirements · security · regulatory
implications · failed collection · refunds/corrections · margin safety · UX ·
implementation complexity.

## Options

### 1. User-signed fee settlement after realization
User signs a settlement transfer to Purp's recipient after a fee is realized.
- **Custody:** user holds funds until they sign. **Consent:** explicit, per
  settlement. **Contracts:** none new. **Security:** strong (no Purp transfer
  authority). **Regulatory:** cleanest (user authorizes each payment).
  **Failed collection:** obligation stays `ACCRUED_UNPAID`; withdrawal-block
  policy may apply. **Refunds:** straightforward reverse/settle. **Margin:** safe
  (user chooses timing). **UX:** requires a user action per settlement.
  **Complexity:** low–moderate.

### 2. Prepaid / deposit-time fee escrow
A portion of deposits is escrowed toward future fees.
- **Custody:** escrow (who holds?). **Consent:** at deposit time. **Contracts:**
  likely a new escrow contract. **Security:** escrow key management risk.
  **Regulatory:** custody/escrow implications; potential money-transmission
  questions. **Failed collection:** less likely but over/under-escrow accounting.
  **Refunds:** must return unused escrow. **Margin:** escrow must not count as
  usable collateral. **UX:** invisible but reduces deployable capital.
  **Complexity:** high (contract + accounting).

### 3. Separate user-authorized fee allowance / contract
User grants a bounded, revocable allowance/authorization to a fee contract.
- **Custody:** user until pull. **Consent:** explicit, bounded, revocable.
  **Contracts:** new allowance/fee contract (must be reviewed). **Security:**
  allowance scope + revocation critical. **Regulatory:** clearer than escrow;
  still needs review. **Failed collection:** revoked/expired allowance →
  `ACCRUED_UNPAID`. **Refunds:** compensating pulls. **Margin:** pull must
  respect buffers. **UX:** one-time grant. **Complexity:** high (contract).

### 4. Periodic invoice with withdrawal blocking
Invoice the obligation; block withdrawal until settled (where legally valid).
- **Custody:** user. **Consent:** terms-based; enforcement needs legal review.
  **Contracts:** none. **Security:** strong. **Regulatory:** withdrawal-blocking
  legality varies by jurisdiction (Bangladesh/global). **Failed collection:**
  obligation persists; blocked withdrawal. **Refunds:** ledger. **Margin:** safe.
  **UX:** users dislike blocked withdrawals. **Complexity:** low (plus the legal
  gate).

### 5. Officially supported Lighter fee / integrator mechanism
Use a native Lighter integrator/fee-share primitive if one exists.
- **Status:** **not confirmed to exist** for this deployment (UNRESOLVED). If it
  exists: lowest complexity, venue-custodied, strong. Must be verified against
  official Lighter docs/SDK before consideration.

### 6. On-chain Robinhood Chain collection contract
A purpose-built RH-chain contract mediates collection under user authorization.
- **Custody:** contract. **Consent:** explicit grant. **Contracts:** new,
  **requires separate security review and approval**. **Security:** highest
  surface. **Regulatory:** significant. **Failed collection:** contract logic.
  **Refunds:** contract logic. **Margin:** must respect buffers. **UX:** one
  grant. **Complexity:** highest (audit + deploy).

## Comparison summary
| Option | User custody until pay | New contract | Regulatory load | Complexity |
|---|---|---|---|---|
| 1 user-signed settlement | ✅ | no | low | low–med |
| 2 deposit escrow | partial | yes | med–high | high |
| 3 user allowance/contract | ✅ | yes | med | high |
| 4 invoice + withdrawal block | ✅ | no | legal-dependent | low+legal |
| 5 native Lighter mechanism | venue | no | low (if exists) | low (unconfirmed) |
| 6 RH collection contract | contract | yes | high | highest |

## Recommendation (for approval — not yet implemented)
Pursue **Option 1 (user-signed settlement)** as the primary path — it keeps
custody and consent with the user, adds no Purp transfer authority, and is the
cleanest regulatorily — optionally combined with **Option 4** withdrawal-blocking
**only** where product terms and legal review permit (default fail-safe/manual,
per Decision A / withdrawal-readiness policy). **Verify Option 5** against
official Lighter sources before committing; **defer Options 2/3/6** pending
dedicated contract security review.

## Constraints reaffirmed
Regardless of the chosen option, Plan 4 will **not** implement arbitrary
collateral transfer, withdrawal through the trading signer, a fake venue
fee-transfer capability, automatic collection to a Purp wallet, or an
unreviewed collection contract. Until an option is approved, obligations remain
`ACCRUED_UNPAID`, computed and preserved but never collected.
