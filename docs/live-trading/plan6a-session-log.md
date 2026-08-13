# Plan 6A — live-testnet cutover & paper-removal session log

Working branch: `live-trading/plan-6a` · Repo: `github.com/tmdK14/purp`
Constraints held throughout: **no mainnet / no real-money activity · no
paper/simulation substituted · PRs #11/#12/#13 left as untouched drafts · no
force-push · no unprompted deploy.**

This log summarizes the multi-session effort captured in this chat.

---

## 1. Direction changes (chronological)

1. **(Superseded)** Stack-2 canonical Privy auth runtime cutover (stacked draft
   PRs on `main`). Abandoned on user instruction; PRs #11–#13 remain drafts.
2. **Pivot →** 24-hour deliverable: **real live execution on Lighter testnet**
   (actual Privy wallet, API-key registration, collateral deposit, signed order,
   venue ack, reconciliation, cancel, close, emergency halt). Mainnet excluded.
3. **Refinement →** exhaust official public evidence before declaring vendor
   blockers; remove paper from the *running product*; finish live-testnet wiring
   so only operator credentials remain.
4. **Sequenced paper removal** — one bounded increment per turn (marketplace →
   V1 investor → agent paper-vault → V1 vault-mode contract → …).

---

## 2. Verified facts (official sources)

### Robinhood Chain testnet (Phase 2)
- `eth_chainId` on `https://rpc.testnet.chain.robinhood.com` → `0xb626` =
  **46630** (verified live).
- Explorer: `https://explorer.testnet.chain.robinhood.com`.

### Lighter SDK / signing domain (Phases 2–3)
- **`lighter-sdk==1.1.2`** locked (1.1.1 lacks endpoint profiles + mis-derives
  chain id). Wheel sha256 `3e24211acd06081001e39dece2fa1f10e69405908272a51ce5d70f284175b5a0`;
  sdist `74a1bb77…`; native linux-amd64 signer
  `e18ff6bad3b49c4fc17c2a9bbf0fba8430f6be84bcc4abbe35a2e2f4641963f9`;
  win-amd64 dll `6e5ede71…`.
- Official `ROBINHOOD_TESTNET` endpoint profile (verbatim from
  `lighter/endpoint_profiles.py`): `name=robinhood_testnet`,
  `api_url=https://api.rh-testnet.lighter.xyz`, `ws=wss://…/stream`,
  **`chain_id=300`**. (`ROBINHOOD` mainnet = `466324`.)
- Installed 1.1.2 from a hash-verified wheel; the SDK-profile equality test no
  longer skips; native signer loads; **deterministic known-answer signing test**
  passes (canonical order payload byte-identical across signs; only the
  randomized `Sig` + time-based `ExpiredAt` vary).

### Lighter testnet REST facts (Phase 3 — verified live)
- Base `https://api.rh-testnet.lighter.xyz/api/v1`.
- Markets: **ETH `market_id=0`** (size_decimals 4, price_decimals 2, min_base
  0.0050, min_quote 10), **SOL `market_id=2`**.
- Endpoints: `orderBookDetails`, `systemConfig`, `assetDetails`,
  `layer1BasicInfo`, `nextNonce?account_index=&api_key_index=`,
  `account?by=index&value=`, `accountsByL1Address?l1_address=`,
  `apikeys?account_index=&api_key_index=` (`code:21109` = not registered),
  `orderBookOrders`.
- **Collateral = USDG** (`asset_id=3`, decimals 6) address
  `0x581f62c0901d4dce2553cb6140dBb4CeE533d834`; **ZkLighter deposit contract**
  `0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8`; **faucet**
  `0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0`; gas = native ETH.
- **No vendor-only facts remain** — all protocol facts obtained from official
  SDK source + official public endpoints.

Recorded in `docs/live-trading/plan6a-phase3-verified-facts.md` +
`plan6a-live-order-blockers.md`.

---

## 3. Live-testnet implementation delivered (all green + pushed)

| Area | What shipped |
|---|---|
| SDK lock + profile | `app/venues/lighter/endpoint_profile.py` (chain_id 300) + tests; requirements pinned `1.1.2` (api, signer, emergency-controller, purp-lighter-signer) |
| Execution route (§4) | `POST /v1/live/execution/orders` → auth/ownership → risk/preparation gate → durable `OrderIntent`/`VenueOrder` → `SignerDispatchClient` → private signer `/v1/order` → typed result → real state machine → reconciliation. Duplicate idempotency returns existing; no synthetic venue id/fill |
| API→signer dispatch (§7) | `signer_dispatch.py` — typed ACK/UNAVAILABLE/BLOCKED/DISABLED/DENIED/REPLAY/UNKNOWN; testnet-only; allowlist; fail-closed; SecretStr token never logged |
| Signer→official SDK (§5) | `purp-lighter-signer` `/v1/order` invokes `lighter-sdk` `SignerClient(chain_id=300)` `sign_create_order`/`sign_cancel_order` behind fail-closed gates (op allowlist, testnet-only, expiry, fencing, replay, armed flags, key present). Private key confined to the signer env |
| Execution-state matrix (§6) | ack/reject/unavailable/timeout-before/after→UNKNOWN/replay/dup-idempotency/malformed/missing-id/reconcile-from-UNKNOWN/partial/full/cancel/reduce-only |
| Registration adapters (§8) | `lighter_registration.py` + `lighter_registration_adapters.py`: discovery, keygen-in-signer (public only), owner-signing guarded to chain 46630 / mainnet-reject / arbitrary-tx-reject, `apikeys` verify, rotation/revocation, withdrawal denied |
| Collateral read (§6/§9) | `collateral_read.py`: ETH gas, USDG balance/allowance(spender=ZkLighter), Lighter collateral, latest deposit, apikey slots + masked deposit-intent preview |
| Readiness command (§9) | `scripts/check_live_testnet_readiness.py` — sanitized checks; exits nonzero on any missing prerequisite |
| Guard tests (§11) | Phase-11 guards: paper cannot be selected, no simulation fallback, signer-unavailable=503, venue-unavailable=UNKNOWN, withdrawal denied, mainnet denied |

---

## 4. Paper-removal increments (each: full backend suite green, committed, pushed)

| # | Increment | Commit | Result |
|---|---|---|---|
| 1 | Verified facts + Phase-11 guards | `328874f` | — |
| 2 | Lock `lighter-sdk==1.1.2` + `ROBINHOOD_TESTNET` profile | `5d5e1b1` | — |
| 3 | SDK known-answer test (fixed flaky `ExpiredAt`) | `653f5e1`/`a4087af` | 4 KAT green |
| 4 | API→signer dispatch (§7) | `9a34925` | 30 tests |
| 5 | Registration + collateral adapters (§5/§6) | `e899f71` | 71 tests |
| 6 | Active execution route (§4) | `271d2b3` | 9 tests |
| 7 | Reject paper/simulation **config** | `f65c406` | — |
| 8 | Signer→official-SDK wiring + exec-state matrix | `64433b8` | 27 signer + 56 API |
| 9 | **Remove simulated marketplace runtime** | `06fd01f`/`ffafd65` | 2824 passed / 0 failed |
| 10 | **Remove V1 paper-balance investor runtime** | `ce02035f` | 2824 passed / 0 failed |
| 11 | **Remove agent paper-vault runtime** | `0205940` | 2835 passed / 0 failed |
| 12 | **Remove V1 vault `mode=paper` contract** (+ migration `v1vaultlive01`) | `fbc8843d` | **2840 passed / 3 skipped / 0 failed** (confirmed in main checkout, 24m34s) |

### Increment 12 highlights (latest)
- Canonical live vault mode = **`restricted_live`** (real live mode; public
  "live"; NOT paper/shadow). `paper`/`shadow` rejected (422 + DB CHECK).
- Additive migration **`v1vaultlive01`** (down_revision `live14privyauth01`,
  single head): replaces paper/shadow CHECKs, sanitized pre-counts only,
  archives/disables legacy paper/shadow rows (never auto-activates), aborts on
  unknown mode. `alembic check` clean.
- Removed V1 paper-vault routes → 404; delabeled lifecycle/risk/telemetry/
  credentials/readiness; `PAPER_USDC`→`USDC`.
- `scan_active_no_paper.py` widened to `apps/api/app/v1/**` → **active
  violations: 0** (historical 16425, rejection/migration-test 3690).
- PG16 A–E matrix script `scripts/v1_vault_mode_pg_matrix.py` (`--pg-dsn`-gated;
  runs in CI — no local PG server here).
- Remaining `paper`/`shadow` in OpenAPI belong only to the **out-of-scope**
  Launchpad registration + agent-lifecycle schemas (next increment).

---

## 5. Staging / Railway (not deployed)

- Railway CLI **is authenticated** to project `purp-staging`
  (`88480e72-7a1a-408f-af82-fc652fe14691`), env `staging`
  (`e7450437-…`); service `purp-lighter-signer` Online.
- **Not deployed** — deploy is gated on the paper removal completing + operator
  authorization. Fail-closed operator deploy script recorded in
  `plan6a-live-order-blockers.md` (submission disabled, signer readiness false,
  mainnet/withdrawals/transfers disabled, signer must have no public domain).

---

## 6. Remaining items

### Engineering (sequenced increments, each green-verifiable)
- **Next:** Remove the Launchpad agent paper/shadow deployment contract
  (`agent_deployments.mode` CHECK, `DeploymentCreateRequest.mode`,
  `AgentStatus.PAPER/SHADOW`, `agent_runtime.py` paper branch, `{"paper":True}`
  fee metadata) + widen scan to the launchpad/agent-runtime surface.
- Readiness-command expansion (SDK/native-signer/no-paper lines); frontend
  live-testnet views; full CI matrix (PG16, frontend build, Playwright,
  container scan); fail-closed staging deploy.

### Operator actions (cannot be done autonomously)
- RH testnet faucet claim (ETH + USDG via faucet `0xE831a22E…`).
- Authorize + run API-key registration; deposit USDG; provision signer secrets;
  flip `PURP_LIGHTER_VENUE_FACTS_VERIFIED` / `PURP_LIGHTER_SUBMISSION_ENABLED`;
  run the staging deploy; authorize the known-answer order.

### Secret credentials (never in chat)
- Privy owner-wallet private key (held by Privy).
- Lighter API private key (provisioned only into the private signer service).

### Vendor-only facts
- **None remaining.**

---

## 7. Integration mechanics used

- Long/large increments delegated to isolated-worktree workers (`git reset --hard
  origin/live-trading/plan-6a` as step 0), then integrated by committing on the
  worker branch and `git cherry-pick` into `live-trading/plan-6a` (shared base),
  re-verifying import + single alembic head + `alembic check` + targeted tests +
  scan + OpenAPI drift, then the **complete backend suite** before push.
- Every increment kept the full backend suite green (0 failed), secret-scan
  clean, tree clean, no force-push.

_Head at time of writing: `fbc8843d4b74` (pushed). Increment-12 complete-suite
confirmed green in the main checkout: **2840 passed, 3 skipped, 0 failed**
(24m34s, exit 0)._
