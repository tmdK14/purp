# Lighter Robinhood-testnet — authoritative protocol facts (research artifact)

Retrieval date: **2026-08-05**. Sources are primary only: the official Lighter
testnet API (`api.rh-testnet.lighter.xyz`), the official released SDK
(`lighter-sdk 1.1.2`, as installed in the deployed `purp-lighter-signer`
container), and the Robinhood-chain RPC (`rpc.testnet.chain.robinhood.com`).
No blogs, tutorials, cached lists, guessed selectors, or inferred mainnet
addresses were used. Machine-readable companion: [`config/lighter-testnet-facts.json`](../../config/lighter-testnet-facts.json).

A fact is **VERIFIED** only when independently confirmed here. Every contract
address is checked with `eth_getCode`; **a contract claim without non-empty
bytecode is rejected** (marked NOT verified). This document does not change any
runtime code and is not yet wired into readiness.

---

## 1. Fact table (source · date · network · chain · address/endpoint · bytecode · ABI provenance · confidence · independently verified)

| Fact | Value | Source | Network / chain | Bytecode | ABI provenance | Confidence | Verified |
|---|---|---|---|---|---|---|---|
| Lighter testnet API base | `https://api.rh-testnet.lighter.xyz` | SDK `ROBINHOOD_TESTNET` + live 200 | Lighter L2 | n/a | n/a | High | ✅ |
| Lighter testnet WS | `wss://api.rh-testnet.lighter.xyz/stream` | SDK profile | Lighter L2 | n/a | n/a | High | ✅ |
| Signing-domain chain id | `300` | SDK `ROBINHOOD_TESTNET.chain_id` | Lighter L2 | n/a | n/a | High | ✅ |
| Robinhood L1 chain id | `46630` | `eth_chainId` @ RH RPC (block 97,334,395) | RH L1 | n/a | n/a | High | ✅ |
| Lighter L1 settlement chain id | `123456` | live `/layer1BasicInfo.l1_providers` | Lighter L1 | — | — | Med | ❌ (block 0, no RPC) |
| SDK distribution | `lighter-sdk 1.1.2` (signer) / `1.1.1` (local) | pip metadata in signer container | — | n/a | n/a | High | ✅ |
| Native signer sha256 (linux-amd64) | `e18ff6ba…41963f9` | signer `.so` hash | — | n/a | n/a | High | ✅ |
| Collateral token | `0x581f62c0901d4dce2553cb6140dBb4CeE533d834` | L1 name **USDCContract** (`/layer1BasicInfo`); L2 symbol **USDG** (`/assetDetails`,`/orderBookDetails`) | 46630 / 123456 | **ABSENT on 46630**; unverifiable on 123456 | none | Med | ❌ |
| Deposit contract | `0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8` | `/layer1BasicInfo` = ZkLighterContract | 46630 / 123456 | **ABSENT on 46630**; unverifiable on 123456 | none | Med | ❌ |
| Faucet contract | `0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0` | `/layer1BasicInfo` = FaucetContract | 46630 / 123456 | **ABSENT on 46630**; unverifiable on 123456 | Low | Low | ❌ |
| ERC-20 approve selector | `0x095ea7b3` = `approve(address,uint256)` | keccak256 | EVM | n/a | keccak-derived | High | ✅ |
| ERC-20 balanceOf / allowance | `0x70a08231` / `0xdd62ed3e` | keccak256 | EVM | n/a | keccak-derived | High | ✅ |
| Deposit selector | **UNKNOWN** (only `0x00000000` placeholder in repo) | — | — | — | none | — | ❌ |
| API-key registration | Lighter-native `ChangePubKey`, owner EIP-191 sign, L2 `send_tx` | SDK `sign_change_api_key` + live `/apikeys` | Lighter L2 | n/a | SDK | High | ✅ |

`eth_getCode` verbatim (retrieval 2026-08-05, chain 46630, block 97,334,395):
`USDCContract → 0x`, `ZkLighterContract → 0x`, `FaucetContract → 0x` (all **absent**).

---

## 2. §3 — Network / collateral model (precise answers)

1. **Is 46630 the correct L1/L2 settlement chain?** No — 46630 is the Robinhood-chain L1 (verified live), but the official Lighter API reports the **L1 settlement provider as chainId `123456`**, and the L2 **signing domain is `300`**. Three distinct chains. The repo's use of 46630 as the collateral/deposit L1 is **incorrect**.
2. **Collateral via an EVM contract?** Yes — the official API lists an EVM `ZkLighterContract` (rollup) as the deposit target; the SDK provides only *read* helpers (`bridge_api`), so the deposit itself is an L1 EVM action, not an SDK/L2 primitive.
3. **Native-API/bridge deposit instead?** The deposit is an L1→L2 rollup deposit (bridge-like) executed on the L1 EVM contract; not a Lighter-native L2 signed request.
4. **USDG ERC-20 compatible?** **Unverified** — no reachable bytecode. Naming: the same token is the **L1 `USDCContract`** (`layer1BasicInfo`) but the **L2 asset symbol `USDG`** (`assetDetails`/`orderBookDetails`, live 2026-08-05); the repo's `USDG` label matches the L2 symbol and is not wrong.
5. **Current collateral token address:** `0x581f62c0901d4dce2553cb6140dBb4CeE533d834` (official API), **but absent on 46630 and unverifiable on 123456**.
6. **Deposit contract:** `0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8` (official API), same bytecode caveat.
7. **Exact deposit function/selector:** **UNRESOLVED.** Not in the SDK or repo; only a `0x00000000` placeholder exists.
8. **Account parameter:** the Lighter account is discovered from the owner L1 address via `/accountsByL1Address`; deposits credit that account.
9. **Allowance required?** Likely an ERC-20 `approve` to the rollup (standard), but **unverified** against the actual ABI.
10. **Minimum deposit:** **UNRESOLVED.**
11. **Confirmation source:** L2 readback (`/account`, `/apikeys`, `DepositHistory` via `bridge_api`) once credited — flow **unverified**.
12. **Gas faucet:** `FaucetContract 0xE831a2…` per API, but **absent on 46630 / unverifiable on 123456** → **UNRESOLVED**.
13. **Collateral faucet:** same contract/uncertainty → **UNRESOLVED**.
14. **Direct vs bridge:** L1→L2 rollup deposit (bridge-like); specifics **unverified**.
15. **Obsolete constants?** Yes — see §5.

**Conclusion:** the collateral/deposit/faucet topology is **NOT verifiable** from available primary sources. The official API points at an L1 (123456) whose RPC is not exposed and whose block height is 0; on the only reachable chain (46630) the contracts do not exist. Per §3's rule, these contract claims are **rejected as unverified**.

---

## 3. §4 — API-key registration topology (verified) + mismatch list

Verified from the deployed SDK 1.1.2 (`sign_change_api_key`) and live `/apikeys`:
- Registration is a **Lighter-native signed request** (`ChangePubKey`), **not an EVM transaction**.
- The **owner L1 wallet is required**: the native signer produces a `messageToSign`; the SDK signs it **EIP-191 (`personal_sign`)** with the owner eth key and injects `tx_info['L1Sig']`, then submits via L2 `send_tx` (TransactionApi).
- **No L1 gas, no collateral** for registration.
- `create_api_key()` generates the keypair (public = 40 bytes / 80 hex). `account_index` from `/accountsByL1Address`; `api_key_index` a slot (0–255, 0–3 reserved). Confirmation via `/apikeys` readback (code `21109` = not-yet-registered).

**Mismatches vs `LighterRegistrationService`:**

| Aspect | Service assumption | SDK/venue reality | Mismatch |
|---|---|---|---|
| Mechanism (native, not EVM) | ✅ submit port, no RPC | ✅ `send_tx` | none |
| Owner wallet involved | ✅ `OwnerSigningPort` | ✅ EIP-191 owner sign | none |
| Owner signing via **Privy** | `PrivyOwnerSigningAdapter` returns a **descriptive dict**, not a native `SignChangePubKey` tx | SDK needs the raw eth key OR an externally-produced `L1Sig` reinserted into the native `messageToSign` | **Real** — the message-extract → Privy `personal_sign` → `L1Sig` reinsert → `send_tx` seam is **unimplemented**; feasibility depends on the 1.1.2 SDK exposing `messageToSign` for external signing |
| chain_id pinning | 300 | 1.1.2 correct; **1.1.1 mis-derives 304** | version-gated |
| Nonce | `ChangePubKeyRequest.nonce=0` default | SDK uses `nextNonce`/NonceManager | real submission must source a proper nonce |
| Readback / account discovery | `/apikeys`, `/accountsByL1Address` | ✅ | none |

So the registration **mechanism** is correctly modeled, but the **split-custody owner-signing is not yet SDK-faithful** and its feasibility with a no-export Privy wallet is an open question.

---

## 4. §5 — Artifacts produced

- This document (human-readable).
- [`config/lighter-testnet-facts.json`](../../config/lighter-testnet-facts.json) (machine-readable; verified public facts + sources; unresolved facts kept separate and never marked verified).
- [`scripts/validate_lighter_testnet_facts.py`](../../scripts/validate_lighter_testnet_facts.py) + its test (§9): schema + selector-reproduction + no-placeholder + bytecode-evidence + official-source + no-verified-unresolved checks. **Not wired into production readiness.**

---

## 5. Deprecated / incorrect repository constants

1. **`RH_TESTNET_L1_CHAIN_ID = 46630` as the collateral/deposit L1** (`collateral_read.py:39`, `onboarding/service.py:78`, `lighter_registration_adapters.py:41`) — official L1 is **123456**; contracts absent on 46630. The readiness USDG balance/allowance `eth_call`s on 46630 target the wrong chain.
2. **Stale addresses** `0x94bAB96…AFfF9d` (deposit) + `0x5fc5360d…` (token) in `test_funding_service.py:28-29` and `lighter-robinhood-verification.md:105` — contradict the current API values; retire.
3. **Deposit selector `0x00000000`** placeholder (`routes_commands.py:123`) — no verified selector exists.

(Note: the `USDG` collateral label in code is **not** obsolete — it is the L2 asset
symbol per live `assetDetails`/`orderBookDetails`; the L1 contract is named
`USDCContract` at the same address.)

---

## 6. §6 — Custody design memo (options)

Building blocks that already exist (in `services/signer`, GCP-oriented, **not**
wired to `purp-lighter-signer`): `envelope.py` (AES-256-GCM; fresh 32-byte DEK
per credential, 12-byte nonce, KMS-wrapped DEK, **AAD = EncryptionContext**
{environment, agent_id, subaccount_index, credential_version,
signer_policy_version}) and `kms.py` (`KmsPort`; `UnavailableKmsPort` = prod
default fail-closed; `LocalTestKmsPort` = tests only; `GcpKmsPort` = prod). The
deployed signer has **no `cryptography` dep, no volume, no master key**; its
generated keys live in an **in-process opaque dict** (lost on restart). The repo
has **no Railway-volume declaration convention** (Postgres/Redis volumes are
platform-managed, not in committed config).

### Option A — Railway volume + envelope encryption (software KEK)
- Encrypted private-key blob (reuse `envelope.py` AES-256-GCM; AAD =
  {environment, account_index, api_key_index, key_version}) on a **signer-only
  Railway volume**; the KEK is a **signer-only Railway secret**
  (`PURP_SIGNER_MASTER_KEK`, 32 bytes). `KmsPort` = a new software-KEK adapter
  (like `LocalTestKmsPort`, but production-permitted **for testnet only**).
- Rotation: write a new key_version blob, keep old for unwrap during rotate,
  delete after venue confirms the new pubkey. Recovery: re-generate + re-register
  (testnet keys are cheap); the KEK secret is the single recovery dependency.
- Restart/redeploy persistence: volume survives both; KEK survives as a Railway
  variable. Backup: the volume + the KEK secret (stored only in Railway).
- Compromise model: an attacker needs BOTH the volume contents AND the KEK
  secret (both signer-only). No plaintext at rest; no HTTP export path.

### Option B — External KMS / HSM
- Provider: GCP Cloud KMS (existing `GcpKmsPort`) or an HSM-backed KEK.
- Integration: KMS wraps the DEK only — **KMS cannot produce a Lighter
  signature** (the native signer needs the raw key material at sign time), so
  KMS is an at-rest KEK, not a signer. Export restricted by IAM. Latency: a KMS
  decrypt per cold sign. Cost: low at testnet volume. Recovery: KMS key
  survivability + IAM. Complexity: GCP project/IAM/network from Railway.

### Option C — Deterministic derivation
- Only if the Lighter SDK officially supports deriving the API keypair from a
  root secret + path. **It does not** — `create_api_key()` calls the native
  `GenerateAPIKey()` (random 40-byte keypair); there is no documented derivation
  path or index-based derivation. **Rejected** as unsupported/unsafe to invent.

**Never** store the private key in PostgreSQL, Redis, the API/worker/frontend,
Git, logs, or documentation. (Not considered.)

## 7. §7 — Testnet-appropriate recommendation

**Recommend Option A (Railway volume + software-KEK AES-256-GCM envelope),
testnet-only**, because it is the minimum architecture that satisfies every
requirement — survives signer restart + redeploy, keeps keys signer-only,
encrypts at rest, has an explicit KEK-based backup/recovery, prevents HTTP
export (no read endpoint; response hygiene scan), fails closed when the volume
or KEK is unavailable, and — because it presents a `KmsPort`/key-store interface
identical in shape to `GcpKmsPort` — **can later be swapped to KMS/HSM without
changing the API/worker contracts** (the readiness/keygen surfaces stay the
same). This is exactly the posture the existing threat model permits for testnet
("testnet KEK may be software-protected"); mainnet must move to HSM-backed KEK +
Confidential VM (explicitly out of scope).

**Do not implement it in this increment.** Required operator authorization +
Railway resources:
- Operator sign-off on the **Plan 6B custody decision** (this memo supersedes the
  custody portion of `plan6-signer-custody-threat-model.md`; it preserves
  KEK≠signer, KMS-cannot-sign, testnet-software-KEK-allowed, mainnet-HSM).
- A **Railway persistent volume** attached to `purp-lighter-signer` (e.g. mount
  `/var/lib/purp-signer`), provisioned via the Railway dashboard/API.
- A **signer-only secret** `PURP_SIGNER_MASTER_KEK` (32 random bytes), set only
  on the signer service (never on API/worker), plus adding `cryptography` to the
  signer image.

## 8. §8 — Repository impact map (for Option A, design only — no files changed yet)

| Area | Expected change |
|---|---|
| Signer dependencies | add `cryptography>=43` to `services/purp-lighter-signer/requirements.txt` |
| Signer Dockerfile | no structural change (dep via requirements); ensure the volume mount path exists |
| Railway volume mount | new persistent volume on `purp-lighter-signer` (platform-provisioned; document the mount path); establish the first in-repo volume convention |
| Railway variables | new signer-only `PURP_SIGNER_MASTER_KEK`; document in the runbook (never printed) |
| Key-store interface | new `KeyStorePort` in the signer (put/get/rotate by (environment, account_index, api_key_index)); software-KEK `KmsPort` adapter reusing the `envelope.py` pattern (ported into the signer, which today lacks it) |
| Key-generation endpoint | `POST /v1/generate-api-key` writes the encrypted blob to the volume instead of the in-process dict; idempotent read-back of the same public key after restart; conflicting-key = fail closed |
| Startup / readiness | on boot, verify the volume is mounted + the KEK decrypts a canary; `/readiness` gains `key_store_durable: true/false` (fail closed when unavailable) |
| Build attestation | none required (custody is runtime state, not source); optionally record the key-store schema version |
| Backup procedure | document volume snapshot + KEK escrow in the deploy runbook |
| Rotation command | operator CLI `rotate-signer-key` (separate explicit op; never auto) |
| Tests | key survives restart (reopen store), encrypted-at-rest, no HTTP export, API/worker cannot decrypt, conflicting-key fails, KEK-missing fails closed |
| Deployment runbook | `plan6a-staging-deployment.md` gains a volume+KEK provisioning section |
| Docs to supersede/update | custody portion of `plan6-signer-custody-threat-model.md`; note in `plan6a1-review-package.md`; resolve the SDK-version decision in `plan6-lighter-sdk-1.1.1-vs-1.1.2.md` (deployed signer is 1.1.2) |

---

## 9. Can funding begin?

**No.** Funding must not begin because: collateral topology is **not verified**
(deposit/USDC/faucet contracts have no reachable bytecode; the L1 chain 123456
has no exposed RPC); the deposit **selector/ABI is unknown**; the **faucet
procedure is unresolved**; and the **custody architecture is not operator-
approved**. Registration mechanism is verified, but its Privy-custodied signing
seam is unimplemented and of unproven feasibility.

## 10. Unresolved external facts (require Robinhood/Lighter or operator)
See `config/lighter-testnet-facts.json → unresolved_external_facts`: the RPC for
chain 123456; on-chain existence of the three contracts on their real chain; the
deposit function/selector/ABI + min-deposit + allowance/spender; the faucet
procedure and delivery path; whether 123456 is operational; and whether the
1.1.2 SDK exposes `messageToSign` for external (Privy) signing.

Next increment (named, not begun): **Implement approved signer custody and
verified testnet transaction adapters.**
