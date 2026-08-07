# Runbook — GCP decommission finish + credential entry

## 1. GCP decommission — done vs. remaining

Done programmatically (authoritative Google API 200 responses):
- Removed **all** project IAM role bindings for `purp-deploy@purp-testnet-staging.iam.gserviceaccount.com`, including `roles/owner` (`setIamPolicy` → 200).
- **Deleted** the `purp-deploy` service account (`DELETE serviceAccounts/purp-deploy…` → 200).
- **Shredded** the local key `C:\purp-secrets\gcp-deploy.json` (overwritten + removed; token mint now fails → key is dead).
- Removed the GCS backend coupling from active config (`infra/envs/testnet-staging/backend.tf` deleted) and the GCP env lines from `C:\purp-secrets\env.sh`.
- Verified Terraform state before deletion: `resources=[]`, `outputs={}`, no secrets.
- The Google-created default compute SA (`227258043873-compute@developer…`) was **left untouched**.

Remaining (blocked — needs console, no Purp credential can reach GCP anymore because the
only SA was deleted):
- **Delete the empty state bucket `purp-tfstate-227258043873`.** It holds only a
  versioned copy of the empty state object (no secrets). Deleting the `purp-deploy` SA
  removed our only credential, so it must be deleted from the GCP Console:
  Cloud Storage → `purp-tfstate-227258043873` → Delete (confirm "delete all versions").
- Optional: disable the 11 enabled APIs (harmless while unused; no cost).

## 2. Where to enter each credential

Backend secrets — **protected Railway env vars on `purp-api` and `purp-worker`** (never
in frontend, Git, Terraform, docs, logs, or chat):
- `PRIVY_APP_ID`, `PRIVY_APP_SECRET`, `PRIVY_AUTHORIZATION_PRIVATE_KEY`,
  `PRIVY_AUTHORIZATION_KEY_ID` (have testnet values locally), optional
  `PRIVY_WEBHOOK_SECRET`.
- `RPC_URL` (Lighter testnet RPC — **currently missing**).
- Lighter testnet account index + api-key index (**missing** — needed only if/after the
  Lighter external-signature blocker is resolved).
- `DATABASE_URL` — auto-injected by the Railway PostgreSQL plugin.

Frontend (public, Cloudflare Pages → `purp-app` env vars): `NEXT_PUBLIC_PRIVY_APP_ID`.

Deploy/automation tokens (local shell / CI secrets, never committed):
- **`RAILWAY_API_TOKEN`** — a Railway **account or workspace** token (the current
  `RAILWAY_TOKEN` is unusable: not a project token, not an account token). Or run
  `railway login` interactively.
- `CLOUDFLARE_API_TOKEN` — present (used by `wrangler` for the emergency Worker).

After Railway access works: move the Privy backend secrets from `C:\purp-secrets\env.sh`
into Railway protected variables, verify by reading them back masked in the service, then
securely remove the now-unnecessary local plaintext copies.
