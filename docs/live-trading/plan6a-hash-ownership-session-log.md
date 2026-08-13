# Plan 6A — durable custody → CCTP bridge → application-controlled ownership session log

Branch: `live-trading/plan-6a` · Repo: `github.com/tmdK14/purp` · Env: `purp-staging` / `staging`
Dates: 2026-08-05 → 2026-08-06

A record of one long orchestrated agent session continuing from the verified
fail-closed staging deployment at `7057d78` / facts `fd8d1f4`. Global constraints
held throughout: **testnet only · no mainnet / no real-money · no paper substituted ·
no frontend deploy · no secret ever printed · every irreversible/operator action
gated · fail-closed by default.**

Orchestration model (CLAUDE.md): planner–worker. The orchestrator owned planning,
central contracts/schema/migrations, all Railway operations, security-sensitive
crypto/auth, and verification; researchers did read-only mapping; workers did
bounded implementation. Recurring lesson: **delegated worktrees start on stale
bases and are edit-isolated from the shared checkout** — integrate deltas by hand
(CR-strip to LF), never blind-copy; several workers could not run at all and their
output was re-implemented directly.

---

## SHA / deployment timeline

| SHA | Increment | Deploy (signer / api / worker) |
|---|---|---|
| `7057d78` | prior deployed application artifact | (already live) |
| `fd8d1f4` | prior authoritative-facts + custody design (research) | — |
| `857157d` | L1 durable envelope custody + L2 external ChangePubKey signing seam (submission disabled) | `31b2ceac` / `85800b1f` / (worker later) |
| `b891d28` | authoritative readiness restore + CCTP bridge plan + Privy config + registration preview | signer/api/worker aligned |
| `1a3d963` | operator-only Privy owner-wallet creation (gated, no export) | signer `31b2ceac`→…/ api / worker |
| `5e31195` | first-class APPLICATION_CONTROLLED ownership + AWAITING_LIGHTER_ACCOUNT (migration `svcprincipalown1`) | (superseded by ec3efa7) |
| `ec3efa7` | CI fix: agent-deployment PG16 matrix single-head assertion | signer `645894c9` / api `95f070e7` / worker `7c22d1f2` |
| `d1e9ff3` | prepared-command-hash binding for the two mutating ownership commands | signer `2086fa0b` / api `9e5fec4a` / worker `45d76dca` |
| `bc527e0` | CI fix: guard-suite real-repo migration-head assertion → `svcprincipalown1` (test-only) | not redeployed (app code identical to d1e9ff3) |

Deployed staging SHA at session end: **`d1e9ff3a`** (app code); CI green on `bc527e0`.

---

## Increment A — L1 durable custody + L2 external ChangePubKey signing seam (`857157d`)

**Topology gate = BLOCKED_EXTERNAL** (re-confirmed by independent audit + offline
facts validator `RESULT: VALID`): no RPC for settlement chain `123456`, absent
bytecode for collateral/deposit/faucet on `46630`, unknown deposit selector/ABI,
unverified spender, unknown min-deposit, unresolved faucet. → Levels 3–5 stopped;
Levels 1–2 delivered.

- **L1 custody** (`services/purp-lighter-signer/app/custody.py`): AES-256-GCM
  **envelope** — fresh per-record DEK encrypts the API private key; DEK wrapped by a
  signer-only master KEK; slot coordinates bound as GCM **AAD**; atomic+exclusive
  `os.link` write + fsync; format version + rotation metadata; swappable to KMS
  without API/worker contract change. Fails closed on missing volume/KEK, wrong KEK,
  corruption, duplicate; KEK never exposed (only a 12-hex `kek_id`). Wired into
  `generate-api-key` (idempotent; race-loser replays) + a sanitized readiness block.
  **Real cross-process persistence tests** (fresh `sys.executable` interpreters model
  restart/redeploy) prove recovery; wrong KEK fails closed.
- **L2 registration seam** (`apps/api/app/signer/lighter_changepubkey.py`): extract
  ChangePubKey `messageToSign` via native FFI → EIP-191 digest → external raw-hash
  sign (Privy `secp256k1_sign`) → v-normalize {27,28} → reinsert `L1Sig` → serialize.
  The **L1 owner private key never enters the process.** `PrivyChangePubKeyOwnerWallet`
  wraps `PrivyClientPort.sign_hash`. **Byte-for-byte known-answer test vs official
  SDK 1.1.2 passes.** Submission stays `DisabledRegistrationSubmitBackend`.
- Independent security review: **no BLOCKER/HIGH**. A regression (signer module
  imported under the API `app` package) was caught by the full suite and fixed with a
  file-path fallback + `sys.modules` registration (needed for `dataclass(slots=True)`).
- Verified: signer 80 passed/10 skipped; backend 2933 passed; guards + facts VALID.
- **Operator Railway actions (this session, explicitly approved Option A):** created a
  signer-only volume `purp-lighter-signer-volume` @ `/data/custody`; set
  `PURP_SIGNER_MASTER_KEK` via stdin (never printed) + `PURP_SIGNER_DURABLE_CUSTODY=true`
  + `PURP_SIGNER_CUSTODY_DIR`; API/worker confirmed KEK-free. **Deployed persistence
  proof on the live signer**: temp record → restart → identical fingerprint recovered;
  ciphertext on disk, no plaintext; temp record removed.
- **Self-corrected incident:** a bare `railway domain` call created a public signer
  domain; deleted immediately (`railway domain list` thereafter → none). Use `list`
  subcommands for read-only checks.

## Increment B — authoritative readiness restore + verified CCTP bridge (`b891d28`)

- **§1 readiness** (28-check gate, run inside private networking): all engineering
  checks PASS, 0 UNKNOWN; the one gap was `build_provenance` (worker stale SHA), fixed
  at deploy by realigning all three services to one SHA.
- **Bridge gate = `BRIDGE_PATH_VERIFIED`** (the previously-missed official Bridge API):
  `deposit/networks` → **Arbitrum 42161 / Base 8453 / Avalanche 43114 (MAINNET)**;
  deposits are **Circle CCTP** via `createIntentAddress` (form: chain_id, from_addr,
  amount), reconciled via `deposit/latest?l1_address=`. Non-mutating probes only.
  **Decision-critical:** these are mainnet chains — a real deposit consumes **REAL
  mainnet USDC**; there is no testnet faucet. Funding therefore stays blocked by policy.
- Wired the CCTP **bridge deposit-plan** (`app/onboarding/bridge.py` +
  `plans.deposit_plan` rewrite): typed, non-mutating, only API-returned networks, no
  46630 / selector / `0x00000000` / ZkLighter spender; min/decimals/USDC-contract
  reported UNRESOLVED; `executable=false` (real-mainnet-USDC blocked).
- **Custody status** now reads the live signer readiness (fail-closed); signer readiness
  gained sanitized `key_fingerprints`. **Privy server-wallet config** (`PRIVY_*`) +
  values-free `privy-diagnostic`. **Registration preview** enriched.
- Fixed a latent empty `PURP_SIGNER_BASE_URL` on the API (the signer URL lived under
  `PURP_SIGNER_URL`); set it so `status()` reads durable custody live.
- Verified: backend 2977 passed; both PG16 matrices green; readiness
  `build_provenance verified across api/worker/signer`, NOT-READY.

## Increment C — operator-only Privy owner-wallet creation (`1a3d963`)

- Discovered the repo Privy client already implements `create_wallet(chain_type="ethereum")`
  (POST `/v1/wallets` with the authorization signature) but had **no gated operator seam**.
  Added the smallest typed operator-only implementation: `owner-wallet-plan` (read-only)
  + `create-owner-wallet` (staging + operator token + `CONFIRM-TESTNET-STAGING` +
  `--approve` + idempotency + audit + smoke-lock; **no key export, no generic signing**).
- **Operator-approved single mutation:** created **one** authorization-key-owned Ethereum
  Privy server wallet — ID `vbiny9l26yv62moct73vsxe6`, address
  `0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35`. Set `PRIVY_WALLET_ID` + `PRIVY_WALLET_ADDRESS`
  on the API only (public values); `privy-diagnostic` → all five true. Signer/worker
  remained 0 Privy vars.
- Verified: backend 2987 passed; readiness green (provenance at 1a3d963).

## Increment D — first-class application-controlled ownership + AWAITING_LIGHTER_ACCOUNT (`5e31195` → `ec3efa7`)

Root problem surfaced earlier: the server wallet has **no Privy user** and **no Lighter
account** (`accountsByL1Address` → `21100`), and the demo-only staging users are not a
valid owner identity. Two internal gates (`§2` identity, `§5` account) had correctly
**stopped** the prior linear attempt. This increment added the model + state.

- **Migration `svcprincipalown1`** (SQLite + PG16 batch, verified `alembic check` clean):
  `users` gains `principal_type (HUMAN|SERVICE)` / `is_service_principal` / `service_label`
  / `service_environment` + coherence CHECKs; `agent_privy_wallets` gains `ownership_type
  (USER_CONTROLLED|APPLICATION_CONTROLLED)` + `authorization_key_fingerprint`, makes
  `privy_user_id` + `agent_id` nullable, adds an ownership-coherence CHECK
  (APPLICATION_CONTROLLED ⇒ no privy_user_id) and a per-wallet ACTIVE unique index;
  narrows the per-agent ACTIVE index to `agent_id IS NOT NULL`.
- **Service principal** = a non-human `SERVICE` `User` variant that **cannot log in**
  (auth `verify_signature` refuses `is_service_principal` after `ensure_primary_identity`,
  plus a non-signable synthetic address).
- **`app/onboarding/service_owner.py`**: gated `create_service_owner` + `associate_server_wallet`
  (+ read-only previews), `lighter_account_status` (read-only account discovery →
  `AWAITING_LIGHTER_ACCOUNT` on `21100`), and a fail-closed `AWAITING_LIGHTER_ACCOUNT`
  guard that blocks LiveAgent provisioning, durable key generation, registration
  preparation, and submission for the server wallet.
- **CLI:** `service-owner-plan`, `create-service-owner`, `server-wallet-association-plan`,
  `associate-server-wallet`, `lighter-account-status`. Vendor-support draft
  `docs/live-trading/rh-testnet-account-request.md`.
- 17 ownership/gating tests + CLI tests; full backend 3007 passed.
- **CI catch (`ec3efa7`):** `agent-deployment-mode-pg16-matrix` failed on a **stale
  hardcoded head** (`NEW_REVISION`), not the migration — path_a proved the migration
  upgrades cleanly on real PG16. Mirrored the v1_vault fix (single-head assertion no
  longer requires the fixed revision to BE the head). Both PG16 matrices then green;
  migration verified applied on staging PG (new columns present).

## Increment E — prepared-command-hash binding (`d1e9ff3`)

The two mutating ownership commands lacked the exact-binding gate.

- Read-only plans now emit a canonical `prepared_command_hash` + `expires_at` over ALL
  mutation-affecting fields (no secrets). Both mutations require operator token +
  `--approve` + `CONFIRM-TESTNET-STAGING` + idempotency key + non-expired
  `--prepared-command-hash` + `--expires-at`. Before any write they **rebuild the
  canonical intent from current inputs + DB/config state**, recompute, and
  `hmac.compare_digest` — never trusting a client payload — rejecting mismatch, expiry,
  replay-with-changed-params, and a hash for another action/environment.
- 14 hash-invariant tests + 2 CLI gate tests; full backend 3023 passed.
- **CI catch (`bc527e0`):** `plan6a-verify` guards job failed on a **stale real-repo
  migration-head assertion** in `scripts/tests/test_make_build_attestation.py`
  (`agentdeploylive01` → `svcprincipalown1`). This lives outside the `apps/api` suite,
  so it was missed locally; fixed (guard suites 92 passed), and all three workflows
  then terminal SUCCESS.

## Increment F — the two approved staging mutations (deployed `d1e9ff3a`)

CI confirmed green (`bc527e0`, 0 failed) before mutating; pre-mutation state reconfirmed
(all counts 0, AWAITING, signer private).

- **MUTATION 1 — create service principal.** Fresh `service-owner-plan` (idempotency
  `service-owner-create-final`, hash `661531595748…`) → one approved `create-service-owner`
  → **service-principal ID 5** (`SERVICE`, `can_login=false`, `mutation=true`,
  `deduped=false`); one sanitized audit event.
- **MUTATION 2 — associate server wallet.** Fresh `server-wallet-association-plan` with
  the **real ID 5** (idempotency `server-wallet-associate-final`, hash `31e259ea…`) →
  one approved `associate-server-wallet` → **one ACTIVE `APPLICATION_CONTROLLED` row**:
  `privy_user_id=NULL`, `agent_id=NULL`, `user_id=5` (owner = "Purp Staging Operator",
  not a demo user), `environment=testnet`; one sanitized audit event.
- **Final state:** service-principal 1, owner-association 1, LiveAgent 0, durable-key 0,
  `UNREGISTERED`, submission disabled, 0 UNKNOWN; onboarding state transitioned
  `NO_OWNER_WALLET` → **`AWAITING_LIGHTER_ACCOUNT`** (owner wallet now exists, no account
  index). Readiness `build_provenance: sha d1e9ff3a verified across api/worker/signer`,
  signer private-only (0 domains / 0 TCP proxies), **NOT-READY**. Secret scan clean.

## Increment G — account monitor (read-only)

`accountsByL1Address` for `0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35` at
`2026-08-06T08:47:27Z` → `HTTP 400 {"code":21100,"message":"account not found"}` →
**`AWAITING_LIGHTER_ACCOUNT`**.

---

## Cross-cutting lessons (this session)

- **Wait for CI on the deploy-critical gate.** Both PG16 matrices confirm a migration
  on real PostgreSQL 16 before it runs on staging at API startup; two separate failures
  were **stale test constants** (a hardcoded migration head), not app defects — but they
  turned `plan6a-verify` red and were only caught because the pipeline was checked.
- **`scripts/tests` is not in the `apps/api` suite.** Guard-suite regressions (build
  attestation / migration-head parsing) must be run separately (`pytest scripts/tests`).
- **Delegated worktrees are stale + edit-isolated.** Integrate deltas by hand; several
  workers could not execute and their design was re-implemented directly by the
  orchestrator (schema/migration/auth kept under orchestrator control per policy).
- **`railway up` uploads the linked directory** — use one isolated, individually-linked
  export per service (repo-root config selects `Dockerfile.api`, wrong for the signer);
  and a subdir `railway up` without linking resolves to the wrong/oversized root.
- **`railway <resource>` without a subcommand can MUTATE** (a bare `railway domain`
  created a public domain) — always use `list`.
- **Prepared-command hashes must be rebuilt from current inputs + DB state**, never
  trusted from the client; bind the expiry into the hash and compare timing-safe.
- **Honor the internal STOP gates** (owner identity, Lighter account) rather than invent
  IDs or fabricate an index — the correct output was an evidence-backed model + state,
  then explicit operator approval.

## Remaining blockers / next operator gate

1. **External (hard):** a **valueless Lighter rh-testnet account** for
   `0xD32b2AEF…` — the only funding path is CCTP from **real mainnet USDC**, forbidden by
   policy. Request drafted in `docs/live-trading/rh-testnet-account-request.md` (create /
   prefund / sandbox-USDC / explain assignment without mainnet USDC).
2. Once an account index exists, `AWAITING_LIGHTER_ACCOUNT` lifts and, each behind
   explicit approval: generate the durable Lighter key (signer custody), provision a
   minimal LiveAgent, prepare ChangePubKey registration (Privy external signing, submit
   disabled), then — separately armed — one known-answer order, then flat + disarm.

**Fail-closed held end-to-end:** no Lighter key, no LiveAgent, no registration, no
funding/deposit/bridge, submission disabled, signer private-only, no mainnet, no
real-money, no order, no key material exposed.
