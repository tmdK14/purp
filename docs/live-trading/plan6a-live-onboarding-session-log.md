# Plan 6A — live-testnet onboarding agent session log

Branch: `live-trading/plan-6a` · Repo: `github.com/tmdK14/purp` · Dates: 2026-08-05

A record of one multi-increment orchestrated agent session continuing from the
executed fail-closed staging deployment. Global constraints held throughout:
**no mainnet / no real-money activity · no paper/simulation substituted · no
frontend deploy (Codex owns `ui/frontend-polish`) · no secret ever printed ·
every irreversible/operator action gated · fail-closed by default.**

Orchestration model (CLAUDE.md): planner–worker. The orchestrator owned planning,
central contracts/integration, all Railway operations, and verification;
researchers did read-only mapping; workers did bounded implementation in isolated
worktrees (integrated by the orchestrator, diffing against stale bases).

---

## SHA / deployment timeline

| SHA | What | Deploy (signer / api / worker) |
|---|---|---|
| `0331efe` | verified application-code baseline (prior session) | — |
| `a675ded` | Increment 1 — internal private-network verification (docs only) | — |
| `00e6784` → `75c0955` → `a495856` | Increment 2 — authoritative 28-check readiness gate | `42454927` / `58d6a5ea` / `21465c9d` |
| `305fb33` | Increment 4 — onboarding control plane | `91300ec9`* / `39b0d90a`* / `21465c9d` → then `ab6b57fb`-restore + `3131f18c`/`b6f2ef0f`/`611dd359` |
| `f2ac693` → `7057d78` | Increment 5 — mutation-safety hardening + tx-path HALT | `49c62cba` / `c392ac67` / `5a6b1b57` |
| `fd8d1f4` | Increment 6 — authoritative facts + custody design (research, no deploy) | — |

\* `91300ec9`/`39b0d90a` were the operator's signer-token-rotation redeploys.

---

## Increment 1 — Verify deployed staging from inside Railway private networking

Read-only verification via `railway ssh` (temporary command attached to the
existing service — no redeploy, no var change, no mutation).

- **Provenance proven by content-hashing the running containers**, not labels.
  The deployed `app/` tree (481 `.py`) is byte-identical (LF-normalized) to
  `0331efe` on API + worker (`a9ecea0b…`); the signer `main.py` matches
  `services/purp-lighter-signer` at `0331efe` (`01d6c80e…`). `git archive` on
  Windows (`autocrlf=true`) re-encoded to CRLF — container files hash to
  CRLF(`0331efe`); after CR-strip they equal `0331efe`.
- **`PURP_BUILD_COMMIT=441fbaa3` is a STALE service variable, not the deployed
  SHA** (it is an ancestor of `0331efe`). Did not treat it as authoritative.
- Ran the repo's 25-check readiness inside the API container (private URLs
  wired) → `RESULT: NOT-READY`. Found a **probe-contract gap**: the deployed
  signer `/readiness` omitted `native_signer_*`/`api_key_present`/`unknown_count`
  fields → 5 checks resolved UNKNOWN. Resolved each engineering fact by direct
  evidence: native signer binary `e18ff6ba…` == pinned; SDK 1.1.2 (signer); DB
  counts (0 active paper, 0 UNKNOWN); `railway domain/tcp-proxy list` empty.
- DB (read-only): active paper vaults 0, paper/shadow deployments 0, archived
  legacy 3+3, UNKNOWN exec 0, pending/unreconciled 0, halts 0, api-key bindings 0.
- Venue activity: `NOT-READY: account credentials unavailable` (no account
  index / registered key). Logs secret-clean. Commit `a675ded`.

## Increment 2 — Make the deployed readiness gate authoritative (25 → 28 checks)

Fixed the probe-contract gap for real. Parallel workers (signer / worker+health /
readiness), orchestrator-owned integration seam + attestation.

- **Signer `/readiness` v2**: sdk distribution/version, native-signer presence +
  sha256, endpoint profile + signing domain, fence-configured booleans, build
  provenance passthrough + artifact self-verification (`build_tree_match`).
  Black-box denial suite + new CI job (the deployed signer had run in **no** CI).
- **Real worker health**: Redis heartbeat (`purp-worker-heartbeat/v1`) each
  cycle; `GET /health/worker` fails closed on missing/invalid/stale. Plus
  `/health/execution` (safety counts) and `/health/build` (attestation + runtime
  tree-hash self-verify).
- **Readiness command** relocated into the API image (`apps/api/scripts/…`;
  repo-root shim), 28 fail-closed checks consuming the canonical contracts;
  no-paper via **build attestation** against the deployed artifact; cross-service
  `build_provenance`.
- **`purp-build-info/v1` attestation** generated into each deploy archive by
  `scripts/make_build_attestation.py`; committed placeholders fail closed;
  Dockerfiles COPY `build_info.json`. Deleted the stale `PURP_BUILD_COMMIT`.
- Fixed a PEP-526 alembic-revision regex bug (head resolved to the wrong
  ancestor) with a real-repo regression test.
- **Deploy incident + lesson:** `railway up` uploads the **linked directory**,
  not the shell cwd. One export linked once produced three signer deployments
  built from the repo root (`Dockerfile.api` → the API image on the signer
  service; fail-closed, private-only, own sqlite — no staging data touched).
  Recovery: faithfully rebuilt the known-good `0331efe` signer context
  (hash-verified) then deployed the corrected v2 signer from an **isolated
  signer-only export**. Rule of record: **one isolated, individually-linked
  export directory per service**.
- Result: deployed 28-check readiness `NOT-READY` with **17 engineering PASS / 0
  UNKNOWN**; only operator-credential checks FAIL. Backend 2873 passed. Deploys
  `42454927` / `58d6a5ea` / `21465c9d`.

## Increment 4 — Operator-authorized onboarding control plane

All required tables already existed → **no migration**. Private, staging-gated
CLI (not a public route).

- **Signer `POST /v1/generate-api-key`** (auth + fence, idempotent per slot) via
  `lighter.signer_client.create_api_key`; returns PUBLIC material only; private
  key in an opaque per-process store, never returned/logged.
- **`apps/api/scripts/onboarding_ctl.py`** (ships in the API image): gates —
  staging-only (exit 3), operator-token `hmac.compare_digest` (exit 4, never
  echoed), private-key-input refusal (exit 5), `--confirm`/`--approve` (exit 6).
  Commands: `status`, `associate-owner-wallet`, `provision-live-agent`,
  `prepare/submit/reconcile-registration`. Provisions the smallest complete live-
  order authz chain (LiveAgent + ownership/subaccount bindings + immutable capped
  `RiskMandateVersion` + ACTIVE `EffectiveRiskAuthorization`), kept
  NON-executable. Registration wired to `LighterRegistrationService`; staging
  owner signer fail-closed → `OWNER_SIGNING_UNAVAILABLE` (nothing transmitted).
- **Disclosed incident (self-corrected):** while live-testing gates I ran
  `associate-owner-wallet --confirm` with a placeholder value (not a real
  mnemonic, so the guard didn't flag it) → created ONE garbage
  `agent_privy_wallets` row. Surgically deleted (matched exact garbage signature;
  1 removed, 0 remaining); audit trail retained. Lesson: live verification must
  exercise ONLY rejection paths.
- Result: deployed `status` honest NOT-READY; backend 2873 passed. Commit
  `305fb33`; deploys after token rotation `3131f18c`/`b6f2ef0f`/`611dd359`.

## Increment 5 — Signer-token rotation (§0) + mutation-safety hardening + tx-path HALT

**§0 rotation gate:** operator rotated `PURP_SIGNER_INTERNAL_TOKEN`; verified
without printing the value (one-way fingerprints + live auth): fingerprint
`69c84fff…` → `50529e657360`; signer==API (503 fail-closed); old fragment + wrong
token → 401; worker (non-consumer) stale token removed; 0 domains/proxies;
submission disabled; logs 0 fragments.

**HALTED (this increment's own stop-clauses, evidence-based — no invention, no
override of a documented deferral):**
- **Durable custody** — deferred to Plan 6B; the deployed signer has no crypto
  dep / no volume / no master key; the envelope block is GCP-bound elsewhere.
- **Real Privy L1 signing / submit / approve / deposit** — live-verified on chain
  46630: **USDG + ZkLighter deposit contracts both have empty bytecode**; deposit
  selector unknown; no eth-L1 tx assembler exists. Registration submit stays
  DISABLED (fail-closed).

**DELIVERED (safe, unblocked):** mutation-safety hardening (confirmation phrase
`CONFIRM-TESTNET-STAGING`; reject placeholder/dummy addresses + placeholder Privy
ids + seed/key-shaped input in every field before any DB write — regression:
placeholder data creates **0 rows**), registration **prepared-command-hash** gate,
CLI dry-run default + `PURP_ONBOARDING_SMOKE` mutation-lock (exit 7), honest
`faucet-status`/`approval-plan`/`deposit-plan` (executable:false + blocked_reason)
and expanded `status`.

**PG fix:** first deploy (`f2ac693`) crashed `status` on PostgreSQL — compared
VARCHAR `audit_events.resource_id` to an int (SQLite tolerated it). Fixed with a
`str()` cast; redeployed `7057d78`. Backend 2918 passed. Deploys
`49c62cba`/`c392ac67`/`5a6b1b57`, all engineering readiness PASS.

## Increment 6 — Authoritative funding topology + custody design (research, no deploy)

Primary sources only (official Lighter API, deployed SDK 1.1.2, RH RPC),
non-mutating.

- **Topology corrected:** signing domain `300` (SDK, verified), Lighter API
  `api.rh-testnet.lighter.xyz` (verified); Robinhood L1 `46630` (verified live).
  But the official `layer1BasicInfo` reports the **L1 settlement provider as
  chainId `123456`** (block 0, **no RPC exposed**), and on chain 46630 the
  collateral/deposit/faucet contracts all have **ABSENT bytecode** → deposit
  topology **unverifiable from primary sources** (rejected per the "no bytecode"
  rule). Token `0x581f62…`: L1 name `USDCContract`, L2 symbol `USDG` (repo label
  matches L2). Deposit selector **unknown** (only `0x00000000` placeholder).
- **Registration verified:** Lighter-native `ChangePubKey`, owner **EIP-191
  personal_sign** of the native `messageToSign`, L2 `send_tx`, no gas/collateral,
  readback `/apikeys`. Privy custody is **feasible-but-unimplemented** (message-
  extract → Privy sign → `L1Sig` reinsert seam; SDK feasibility unproven).
- **Custody memo:** recommend **Option A — Railway volume + software-KEK
  AES-256-GCM envelope (testnet-only)**, swappable to KMS later without changing
  API/worker contracts. Requires operator 6B sign-off + a signer volume + a
  signer-only `PURP_SIGNER_MASTER_KEK` + `cryptography` dep. Not implemented.
- Artifacts: `docs/live-trading/lighter-testnet-authoritative-facts.md`,
  `config/lighter-testnet-facts.json` (verified facts + sources; unresolved never
  marked verified), `scripts/validate_lighter_testnet_facts.py` (stdlib-only
  offline validator, pure-Python keccak, 10 checks, 16 tests). No runtime code
  trusts the artifact yet. **Funding cannot begin.** Commit `fd8d1f4`.

---

## Cross-cutting lessons (this session)

- **Content-hash the artifact, don't trust labels** — `PURP_BUILD_COMMIT` was
  stale; CRLF from Windows `git archive` is a red herring neutralized by
  CR-stripping. Build-derived attestation (`build_info.json`) replaced manual
  provenance.
- **`railway up` uploads the linked directory** — always use one isolated,
  individually-linked export per service; the repo-root config selects
  `Dockerfile.api`, which is wrong for the signer.
- **SQLite ≠ PostgreSQL** (again) — a VARCHAR/int comparison passed local tests,
  crashed on staging PG; caught only by post-deploy verification.
- **Delegated worktrees start on stale/old bases** — integrate by diffing against
  the worker's base, verify in the real tree, never blind-copy.
- **Live verification must exercise rejection paths only** — a `--confirm` test
  created a real (garbage) staging row; hardening now enforces confirmation
  phrases, placeholder rejection, dry-run defaults, and a smoke-mode mutation lock.
- **Honor stop-clauses; don't invent** — durable custody is deferred to Plan 6B;
  the deposit chain/selector/contracts are unverified on-chain (empty bytecode on
  46630, L1 123456 has no exposed RPC). The correct output is an evidence-backed
  HALT + authorization request, not fabricated facts or an autonomous override.
- **Fail-closed held end-to-end** — submission disabled, signer private-only,
  registration/approve/deposit backends disabled, readiness NOT-READY throughout;
  no mainnet, no real-money, no order, no key material exposed.

## Remaining operator prerequisites / authorizations (next increment, not begun)

1. Resolve external facts with Robinhood/Lighter: RPC for chain 123456; on-chain
   contract existence there; deposit function/selector/ABI + min-deposit +
   allowance/spender; faucet procedure; whether 123456 is operational; whether the
   SDK exposes `messageToSign` for external (Privy) signing.
2. Operator **Plan 6B custody sign-off** + provision a signer volume + a
   signer-only master KEK.
3. Then: Privy owner wallet + `associate-owner-wallet`, faucet, `provision-live-
   agent`, `generate-signer-key`, registration, approve+deposit, venue facts,
   submission, one known-answer order.

Next increment (named, not begun): **Implement approved signer custody and
verified testnet transaction adapters.**
