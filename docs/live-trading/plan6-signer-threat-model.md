# Plan 6 — corrected signer threat model (Lighter API key)

Supersedes the earlier "API key is trade-only / cannot withdraw" framing, which was
**wrong**. Evidence: `docs/live-trading/plan6-lighter-sdk-evidence.md`.

## What the API key can actually do (measured)
The Lighter-native API key, held in the signer process, can sign — **with the API key
alone, no owner eth key** — at least: create/modify/cancel/cancel-all orders, **withdraw**
(tx_type 13, 80-byte Sig, no L1Sig), update leverage/margin, create subaccount, stake/
unstake, and pool operations. `transfer` and `change_api_key` require the owner eth key.

Per Lighter documentation, an API-key-signed **secure withdrawal is constrained to the
account's original L1 address** — so a compromised key likely **cannot redirect funds to an
attacker-owned address**. But that is the *only* mitigation, and it is venue-side.

## Explicit consequences of API-key compromise (record, do not minimise)
A compromised signer process / API key CAN:
- place harmful orders; cancel protective orders;
- modify leverage or margin where supported → force adverse risk;
- trigger liquidation losses;
- **withdraw collateral back to the owner address** (disruptive even if not theft);
- interrupt trading; cause fees and operational disruption.

## Boundary rules (enforced in Purp)
1. **Never** describe the API key as trade-only or "cannot withdraw."
2. **Never** rely solely on the closed Python interface — assume a compromised signer
   process can call *every* native SDK capability. The Python allowlist
   (`app/signer/lighter_boundary.py`) is necessary but not sufficient.
3. Isolate the signer: private-only networking, service-specific secret, no generic
   sign-bytes / generic-SDK endpoint, submission gated by an independent gateway that
   re-validates the transaction type against the order allowlist and rejects
   withdrawal/transfer/apikey/account/subaccount/staking/pool/generic types.
4. **Blast-radius limiting (item 4):** one dedicated account/subaccount + one API-key index
   + one API private key + capped collateral **per agent**; no key reuse across agents or
   across environments; no shared nonce stream. Until Robinhood-Lighter account/subaccount
   isolation is confirmed, keep **all collateral and submission disabled**.
5. Record honestly: container compromise may bypass application controls unless outbound
   submission is technically constrained (egress-allowlist the approved Lighter testnet
   hosts only).
