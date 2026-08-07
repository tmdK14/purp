# Plan 6A.1 — Environment + secret-name registry (Group 2)

Names + consumers only — **no secret values.** Five environments (charter §8). Per-env
source: `TF` = Terraform-managed metadata; `SM` = value in Secret Manager (out-of-band);
`build` = injected at build/deploy; `n/a` = not set in that env.

## Non-secret configuration

| Variable | Consumer | local-dev | automated-tests | testnet-staging | prod/mainnet-disabled | Notes |
|---|---|---|---|---|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | apps/app, apps/web | localhost | mock | staging API origin | prod API origin | build-time; env-aware CSP `connect-src` |
| `NEXT_PUBLIC_ENVIRONMENT` | apps/app | testnet | testnet | testnet | **testnet (mainnet stays backend-gated)** | frontend never enables mainnet |
| `NEXT_PUBLIC_EMERGENCY_GATEWAY_URL` | apps/app | gateway dev | — | independent gateway origin | independent gateway origin | separate origin |
| `PURP_CORS_ORIGINS` | apps/api | localhost | — | staging web origins | prod web origins | |
| `PURP_ENABLED_VENUES` | apps/api | dev set | test set | testnet set | prod set | |
| `PURP_MAX_MARKETS_PER_VENUE` | apps/api | dev | test | staging | prod | |
| `PURP_SIGNER_CHAIN_ID` | signer | 0 (fail-closed) | 0 | **testnet chain id (official)** | mainnet id only at Gate 2 | from official source (§venue-facts) |
| `PURP_SIGNER_LIGHTER_URL` | signer | dev | — | testnet URL | mainnet only at Gate 2 | |

## Secret-valued (names only; values via out-of-band → Secret Manager)

| Secret name | Consumer SA | local-dev | automated-tests | testnet-staging | prod/mainnet-disabled | Rotation owner |
|---|---|---|---|---|---|---|
| `DATABASE_URL` / `PURP_DATABASE_URL` | api, worker | local pg | ephemeral pg | `SM` (staging DB) | `SM` (prod DB) | Ops |
| `PURP_SIGNER_KMS_KEY` (KMS key **name**, not material) | signer | fake KMS (dev) | fake | `TF`+`SM` (testnet key ref) | mainnet key only at Gate 2 | Security |
| venue signing key / Lighter API key (**VSK**) | signer child | dev stub | stub | `SM` (testnet) | mainnet VSK only at Gate 2 (HSM) | Security |
| `PURP_EMERGENCY_GATEWAY_TOKEN` | gateway | dev | — | `SM` | `SM` | Security |
| `PURP_METRICS_TOKEN` | api metrics | dev | — | `SM` | `SM` | Ops |
| provider creds: eligibility / screening / email / push | api | — | — | `SM` (sandbox, after selection approval) | `SM` (prod) | Compliance/Ops |

## Paper/shadow/mock flags — MUST be disabled in staging + production (finding)

`apps/api/app/config.py` still defines **backend** paper/shadow/mock flags (the Plan 5
removal was frontend-scoped). These must be **false/absent** in `testnet-staging` and
`prod/mainnet-disabled`, and are candidates for backend removal in a later plan:

| Flag | Required value (testnet-staging + prod) | Notes |
|---|---|---|
| `PURP_PAPER_TRADING_ENABLED` | **false / unset** | no paper trading in a live product |
| `PURP_PAPER_DEPOSITS_ENABLED` | **false / unset** | |
| `PURP_PAPER_WITHDRAWALS_ENABLED` | **false / unset** | |
| `PURP_SHADOW_MODE_ENABLED` | **false / unset** | |
| `PURP_ALLOW_MOCK_FALLBACK` | **false / unset** | no runtime mock fallback in staging/prod |
| `PURP_V1_PAPER_INITIAL_BALANCE` | **unset** | |
| `PURP_SKIP_TIMING` | **unset** | test-only |
| `PURP_CHANGE_WINDOW_SECONDS` | prod value | operational |

**Recommendation (out of 6A.1 scope to remove backend code, but recorded):** a policy check
in the deploy pipeline should FAIL if any `PURP_PAPER_*` / `PURP_SHADOW_MODE_ENABLED` /
`PURP_ALLOW_MOCK_FALLBACK` is truthy in staging/production; and the backend paper/shadow
estate should be scheduled for removal (a follow-up plan) so the flags cannot be enabled.

## Isolation rule

Each environment has separate DB, SAs, KMS keys, signer policy, secrets, provider creds,
API origin, gateway origin, contract-registry records, chain/venue bindings, monitoring
labels, and audit-log destinations. **Testnet secrets/keys never satisfy a mainnet gate;
no frontend flag, env var, DB edit, or admin route may independently enable mainnet.**
