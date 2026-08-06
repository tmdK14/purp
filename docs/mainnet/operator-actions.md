# Operator actions required (Plan 7, Phase 1)

These are **operator dashboard / secret actions** the agent cannot and must not
perform. Per the execution rules, the agent stops for each of these. None has
been performed. No secret is printed here.

## Railway (production environment — not created)

1. Create a **separate production Railway environment** (distinct from staging).
2. Provision **separate production PostgreSQL** and **Redis** services.
3. Deploy a **separate private signer service** with **private networking only**
   — no public domain, no TCP proxy. (Never run bare `railway domain`.)
4. Deploy API + worker (worker = same image, `Dockerfile.worker`) into the
   production environment.

## Secrets (set via dashboard / CLI stdin — never echoed)

5. New **production signer KEK** (`PURP_SIGNER_MASTER_KEK`) — distinct from
   staging; production custody volume + `PURP_SIGNER_CUSTODY_DIR`.
6. New **internal signer token** (`PURP_SIGNER_INTERNAL_TOKEN`) — rotated, not
   the staging token; identical on API + signer.
7. **Production Privy application** — `PURP_PROD_PRIVY_APP_ID` /
   `PURP_PROD_PRIVY_APP_SECRET`, authorization key + key id, and (Phase 5) a
   **new production server wallet** (`PURP_PROD_PRIVY_WALLET_ID` /
   `PURP_PROD_PRIVY_WALLET_ADDRESS`) — must **not** reuse the staging wallet
   `vbiny9l26yv62moct73vsxe6` / `0xD32b2AEF…7b35` (rejected fail-closed).
8. `PURP_DATABASE_URL` (production Postgres), `PURP_METRICS_TOKEN`,
   `PURP_MAINNET_API_URL`, `PURP_MAINNET_WS_URL` on API + worker.

## Kept OFF until a separate, explicit approval

9. `PURP_LIVE_SUBMISSION_ENABLED` / `PURP_LIGHTER_SUBMISSION_ENABLED` — **false**.
10. `PURP_LIGHTER_VENUE_FACTS_VERIFIED` — only after final mainnet facts sign-off.
11. Mainnet account discovery → durable key generation → ChangePubKey
    registration → deposit/collateral → order submission — each is a later phase
    behind its own approval; **no real-money action** without a new explicit
    production approval.

## Frontend (Cloudflare Pages)

12. Set production `NEXT_PUBLIC_API_BASE_URL`, `NEXT_PUBLIC_ENVIRONMENT`,
    `NEXT_PUBLIC_NETWORK`, `NEXT_PUBLIC_PRIVY_APP_ID` (public app id),
    execution feature flag off.

## Confirmation

Submission remains **disabled**. No production infra, secret, account,
registration, deposit, or order exists. Staging/testnet infrastructure is
untouched.
