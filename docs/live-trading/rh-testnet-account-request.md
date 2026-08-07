# Support Request: rh-testnet Account for Privy Server Wallet

> **DRAFT — operator to review and send.** This document is not sent automatically.

**To:** Lighter / Robinhood testnet support
**Subject:** Request to create a valueless rh-testnet account (onboarding blocked at account creation)

## Context

We are onboarding a staging/testnet trading agent against the Lighter Robinhood
testnet (`api.rh-testnet.lighter.xyz`, signing domain `chain_id 300`). We created
a Privy application-controlled server wallet with public address:

```
0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35
```

## Blocker

The Lighter read API reports no account for this address. Because no Lighter
account / account index exists, we cannot complete API-key (ChangePubKey)
registration or anything downstream.

```
GET /api/v1/accountsByL1Address?l1_address=0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35
-> HTTP 400
{"code":21100,"message":"account not found"}
```

The only funding path we could find that creates an account is Circle CCTP via
`POST /api/v1/createIntentAddress` over **mainnet** source chains (Arbitrum
`42161` / Base `8453` / Avalanche `43114`) — i.e. it consumes **real mainnet
USDC**. Our hard policy prohibits this: *"Real mainnet USDC must not be used for
staging or testnet onboarding."* We found no testnet USDC faucet exposed by the
API/SDK, and `GET /api/v1/fastbridge/info` currently returns `code 29500`.

## Request

Please do **one** of the following:

1. Create a valueless rh-testnet account for `0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35`.
2. Prefund it with valueless test collateral.
3. Provide a sandbox / test-USDC deposit path that does not consume real mainnet USDC.
4. Explain how a Lighter account index can be assigned without a real mainnet USDC deposit.

## Technical details

- **API endpoint base:** `https://api.rh-testnet.lighter.xyz`
- **Signing domain:** `chain_id 300`
- **Owner public address:** `0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35`
- **Exact account-lookup response:**
  `GET /api/v1/accountsByL1Address?l1_address=0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35`
  → `HTTP 400`, body `{"code":21100,"message":"account not found"}`
- **Policy constraint:** Real mainnet USDC is **prohibited** for this onboarding.

## What we will do once an account exists

Once a Lighter account index is assigned to the address above, we will register
the API key via ChangePubKey (owner-signed EIP-191, no funds moved), then rerun
our readiness checks against the testnet.
