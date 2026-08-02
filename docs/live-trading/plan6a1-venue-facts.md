# Plan 6A.1 — RH-Lighter venue-fact investigation (official sources only)

**Rule:** only authoritative/official sources count. Do **not** rely on old Elliot
documentation, unofficial Discord, screenshots, user-generated posts, locally inferred
chain IDs, or fixture values. Any fact below marked `UNVERIFIED` **cannot clear a gate**.

## Current internal references (NOT authoritative for RH-Lighter)

- `docs/live-trading/lighter-api-contract.md` records that the pinned SDK targets the
  **elliot.ai** signing domain and that **whether the identical signer/binary is valid for
  the Robinhood-Chain Lighter signing domain must be confirmed on testnet** — i.e. this is
  an open question, not a fact.
- `docs/live-trading/lighter-robinhood-verification.md` notes an **unresolved testnet
  chain/contract discrepancy**.
- These are internal notes, **not** official RH/Lighter confirmation.

## Fact table (to be filled from official sources)

| Fact | Value | Official source | Retrieved (UTC) | Environment | Confidence | Conflicting sources | Sufficient to clear a gate? |
|---|---|---|---|---|---|---|---|
| Testnet chain ID | `UNVERIFIED` | (pending official) | — | testnet | none | elliot vs RH-Chain unresolved | **No** |
| Testnet RPC | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| Signing domain | `UNVERIFIED` (elliot.ai assumed by SDK; RH-Chain validity unconfirmed) | — | — | testnet | none | internal note flags discrepancy | **No** |
| Signature format | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| Signing-domain registration procedure | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| API account / subaccount behavior | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| Testnet signer credential delivery | `UNVERIFIED` (out-of-band procedure) | — | — | testnet | none | — | **No** |
| USDG token address | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| USDG decimals | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| Spender | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| Deposit contract | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| Deployed bytecode / code hash | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| Supported deposit process | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| Withdrawal process | `UNVERIFIED` | — | — | testnet | none | — | **No** |
| SDK + elliot signing domain valid for RH-Lighter? | `UNVERIFIED` | — | — | testnet | none | internal note = open question | **No** |

**Status:** no RH-Lighter fact is currently established from an official source. The
funding + signing gates therefore **remain blocked**; `CONTRACT_REGISTRY_UNVERIFIED` stands.
No mock/fork/fixture may substitute for these (charter §13 hard stop).

---

## Escalation request — send to RH / Lighter support (ready to send)

> **Subject:** Robinhood-Chain Lighter — official testnet integration facts for a
> fail-closed autonomous-trading integration
>
> We are integrating against Robinhood-Chain Lighter with a fail-closed signer and need
> **authoritative** answers to enable a testnet-only qualification (no mainnet activity
> until separately gated). Please confirm, for **testnet** first and **mainnet** separately:
>
> 1. Authoritative **testnet chain ID** and **RPC endpoint(s)**.
> 2. The **signing domain** to use for Robinhood-Chain Lighter (is the existing
>    elliot.ai signing domain valid, or is there a distinct RH-Chain domain?).
> 3. The exact **signature format** (algorithm, curve, digest, canonical serialization,
>    domain separation, recovery-ID) and whether the current Lighter Python SDK
>    (`SignerClient`) is valid for Robinhood-Chain Lighter.
> 4. **Signing-domain registration/verification** procedure.
> 5. **API account + subaccount** behavior and any per-account limits.
> 6. **USDG** token contract address, **decimals**, the **approve() spender**, the
>    **deposit contract**, and the **deployed bytecode/code hash** for each — from an
>    official source.
> 7. The **supported deposit process** (approve + deposit calldata) and the
>    **withdrawal process**.
> 8. Whether an **external signing provider / KMS-produced signature / signer callback** is
>    supported (i.e. can signing avoid holding the raw private key in process memory?).
>
> We will not submit any order or deposit until these are confirmed from an official source.
> Please also confirm the **mainnet** equivalents separately so we can gate mainnet work.

Owner: Security (role placeholder — BLOCKED_REQUIRED until named).
