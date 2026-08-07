# Plan 6 — Wallet custody + signing: Privy replaces GCP (architecture decision)

**Decision:** the wallet-custody + signing layer is **Privy Wallet Infrastructure**, not
GCP KMS/envelope/Confidential-VM/isolated-signer. Privy holds the venue key and signs;
Purp never holds a raw venue private key.

## Removed as required dependencies (custody/signing only)
GCP KMS + Secret Manager for the venue key; envelope (KEK/DEK) encryption; the isolated
signer deployment + its service accounts + signer-specific networking + Confidential-VM
analysis; the GCP signer/KMS Terraform modules. (Secret Manager/Railway env may still hold
the *Privy backend secrets* — not a venue key.)

## Unchanged (kept exactly)
Railway/API hosting; PostgreSQL; Cloudflare frontends; execution ledger; idempotency;
fencing; UNKNOWN reconciliation; readiness; emergency halt; emergency gateway; Lighter
submission + reconciliation; funding settlement; exposure controls; the closed
order/cancel/cancel-all operation set; "no arbitrary transfer/withdrawal".

## Target
1. Privy auth + embedded wallets for users.
2. One Privy-managed wallet per trading agent (application-controlled agent wallets v1).
3. Server-side access via **Privy authorization signatures** (backend authorization key).
4. **Privy policies** cap every trading wallet (allow Lighter order/cancel on allowlisted
   markets, capped notional/leverage/frequency, testnet during verification; deny export,
   transfers, withdrawals, arbitrary calls, ownership/policy changes, unrestricted signers,
   mainnet-from-testnet).
5. `PrivyLighterSigner` implements the existing `SignerPort` (`apps/api/app/signer/port.py`).
6. Privy raw `secp256k1`/hash signing for Lighter payloads — **only after the compatibility
   proof** (`plan6-privy-lighter-compat.md`). Lighter submission + reconciliation stay outside Privy.
7. Separate **testnet** and **mainnet** Privy apps/credentials/wallets/policies.

## Secrets (never in browser/git/docs/logs/TF state)
Backend: `PRIVY_APP_ID`, `PRIVY_APP_SECRET`, `PRIVY_AUTHORIZATION_PRIVATE_KEY` (+ its key id/
public key), `PRIVY_WEBHOOK_SECRET` (if webhooks). Frontend-safe: `NEXT_PUBLIC_PRIVY_APP_ID`.

## Wallet resolution
Always by DB binding (agent_id + environment), **never by address alone** — see
`agent_privy_wallets` (`AgentPrivyWallet`).

## Fail-closed
No Privy creds / no active binding / unverified Lighter codec ⇒ `SignerUnavailable`
(preserves the Plan 2 fail-closed default). No key export path exists.
