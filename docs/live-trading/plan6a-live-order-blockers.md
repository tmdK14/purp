# Plan 6A — live testnet order: corrected item classification

Status 2026-08-04 (UTC), branch `live-trading/plan-6a`. Supersedes the earlier
"external blocker" framing. **All venue/protocol facts are now verified from
official sources** (official `lighter-sdk` endpoint profile + live official REST
endpoints) — see `plan6a-phase3-verified-facts.md`. No vendor-only fact remains.

Each remaining item is classified per one of: **verified public fact**,
**operator action**, **secret credential**, **vendor-only fact**, or
**implementation gap**.

## Verified public facts (was: "blockers") — RESOLVED
- RH testnet chain id `46630` (`eth_chainId`).
- RH‑Lighter **signing domain / chain_id = 300** — official SDK `1.1.2`
  `ROBINHOOD_TESTNET` profile (`api_url` matches live REST). Lock SDK `1.1.2`
  (wheel sha256 `3e24211a…`; native linux-amd64 signer sha256 `e18ff6ba…`).
- Testnet API base `https://api.rh-testnet.lighter.xyz`; markets ETH `0` / SOL
  `2`; decimals, min sizes; nonce/account/apikeys/orderbook endpoints.
- Collateral **USDG** `0x581f62c0…` (6 dp); deposit contract (ZkLighter)
  `0x8413Cd5B…`; faucet `0xE831a22E…`; gas = native ETH.

## Operator actions (require the human operator; not code, not a missing fact)
1. **Faucet claim** — obtain valueless testnet ETH (gas) + testnet USDG from the
   RH faucet / FaucetContract `0xE831a22E…`. (The task explicitly calls the
   faucet an operator action.)
2. **Authorize API-key registration** — approve running the (implemented)
   registration flow with the owner wallet, on testnet.
3. **Deposit collateral** — approve + execute the (implemented) deposit of the
   smallest practical USDG amount.
4. **Set signer secrets** — place `LIGHTER_API_PRIVATE_KEY` +
   `PURP_SIGNER_INTERNAL_TOKEN` in the signer's Railway private variables, and
   flip `PURP_LIGHTER_VENUE_FACTS_VERIFIED` / `PURP_LIGHTER_SUBMISSION_ENABLED`.

## Secret credentials (must never be pasted in chat; provisioned by operator)
5. **Privy-controlled owner wallet** private key — held by Privy; used only via
   the owner-wallet signing port to sign the registration. Never exported.
6. **Lighter API private key** — generated inside and stored only in the private
   signer service. Never in api/worker/frontend/db/redis/logs/git/docs.

## Vendor-only facts
**None remaining.** All required protocol facts were obtained from official SDK
source + official public endpoints.

## Implementation gaps (independent engineering — in progress this session)
7. **API→signer submission dispatch** — authenticated Railway-private request
   from api/worker → signer `/v1/order` → SDK signer → venue submit → typed ack
   → DB state machine → reconciliation. (Section 7.)
8. **Credential-ready registration adapter** — owner-wallet `change_api_key`
   flow, key generated in signer, public key registered, verified via `apikeys`,
   rotation/revocation, withdrawal denied. Mocked + KAT tests. (Section 8.)
9. **Deposit-read adapter** — read collateral/allowance/deposit status from the
   verified USDG + ZkLighter facts.
10. **Credential readiness command** — sanitized readiness report, nonzero on any
    missing prerequisite. (Section 9.)
11. **SDK lock to 1.1.2** across signer requirements + wiring `chain_id=300`.

Once items 7–11 land, the ONLY remaining requirements are operator actions
(1–4) and operator-held credentials (5–6). No vendor facts, no simulation.
