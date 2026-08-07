# Plan 3 — Google Cloud Deployment, Security & External Verification

**Status:** deployment configuration complete; **not executed from this
environment** (no GCP access, no Confidential VM, no Cloud KMS, and the Lighter
signing SDK is not installable here). This document is the deployable
configuration + exact procedure + external verification checklist. Nothing here
claims that the services were deployed or that live testnet signing passed.

## 1. Deployable topology (all NEW, separate from the public API)

| Deployable | Host | Ingress | Egress | Holds key? | Signs? |
|---|---|---|---|---|---|
| `services/signer` | GCP **Confidential VM**, private VPC, **no external IP** | internal LB (mTLS) from emergency-controller + API-signer-client only | Cloud KMS (Private Google Access) + Lighter API | unwraps in a short-lived child only | yes, inside the child |
| `services/emergency-controller` | GCP Confidential VM, private VPC, no external IP | internal LB (mTLS) from emergency-gateway only | signer (mTLS) + Lighter reads + DB | no | no |
| `services/emergency-gateway` | minimal, private-by-default; the only externally-reachable emergency surface, behind IAP/authenticated LB | authenticated halt/revoke/status only | emergency-controller (mTLS) | no | no |
| existing `purp-api` / `purp-worker` | unchanged (Railway) | — | — | **no venue key ever** | no |

The public API and ordinary workers **never** unwrap a credential or sign.

## 2. Google Cloud KMS

- One **symmetric Cloud KMS key per environment**, in **separate key rings**:
  `projects/PROJECT/locations/LOC/keyRings/purp-signer-testnet/cryptoKeys/kek`
  and `.../purp-signer-mainnet/cryptoKeys/kek`. The KEK **never leaves KMS**.
- Use **Cloud HSM-backed** keys (`protectionLevel: HSM`) where economically
  appropriate.
- Envelope: per-agent DEK (AES-256) → AES-GCM encrypts the Lighter private key;
  the DEK is KMS-wrapped with an **encryption context** (env, agent, subaccount,
  credential version, policy version) passed as `additional_authenticated_data`
  (`services/signer/app/kms.py` `GcpKmsPort`, `envelope.py`). A wrapped
  credential cannot be decrypted under any other binding.
- The signer's service account gets **only** `cloudkms.cryptoKeyVersions.useTo
  Encrypt`/`Decrypt` on its environment's key, via an IAM condition binding the
  operation to the signer service identity. No human role has decrypt.

## 3. Networking & isolation

- **Private VPC**; signer + emergency-controller have **no external IP**.
- **Private Google Access** so the signer reaches Cloud KMS without egress to
  the public internet.
- **VPC Service Controls** perimeter around Cloud KMS + the signer project where
  practical.
- **Internal load balancing + mTLS** between services; each service has its own
  **least-privilege service account** and mTLS identity; **certificate rotation**
  via the managed CA / cert-manager.
- **Strict egress allowlists**: signer → {Cloud KMS, `api.rh.lighter.xyz` /
  `api.rh-testnet.lighter.xyz`} only; emergency-controller → {signer, Lighter
  reads, DB} only; emergency-gateway → {emergency-controller} only.
- **IAP** (or an equivalent audited private admin path) for administrative
  access; **no production shell** to the signer VM in the normal path.

## 4. Databases & least-privilege roles

- **Separate testnet and mainnet databases** (or at minimum separate schemas +
  roles + KMS keys + queues). No production credential in testnet.
- Signer role (`purp_signer_ro_rw`) and emergency-controller role
  (`purp_emergency_ro_rw`) are defined in `services/signer/db_roles.sql`:
  read-only on the verification inputs, append-only on their own tables, and
  **no access at all** to user/strategy/mandate/balance/order/fill/fee tables.

## 5. Exact deployment procedure

1. Create the project(s), VPC, subnets (no external IP), Private Google Access,
   VPC-SC perimeter.
2. Create the testnet key ring + KEK (HSM protection level).
3. Create the signer / emergency-controller / emergency-gateway service accounts
   with the minimal IAM above.
4. Provision separate testnet DB + apply migrations up to `live04sigemg01` +
   apply `services/signer/db_roles.sql`.
5. Build + push the three images (`services/*/Dockerfile`); sign the build
   artifacts (Binary Authorization) and run SBOM + container scans.
6. Deploy the signer + emergency-controller to Confidential VMs (no external IP)
   and the emergency-gateway behind IAP.
7. Configure mTLS identities + cert rotation + internal LBs + egress allowlists.
8. **Do NOT provision a production key.** Provision a dedicated **testnet-only**
   credential via the signer's provisioning path (user L1 signature performs the
   ChangePubKey registration — Purp never receives the L1 key).
9. Run `scripts/verify_signing_domain.py` inside the deployed testnet boundary to
   record the `SigningDomainVerification` evidence (§6). Only then does the
   signer permit signing.
10. Run the testnet verification checklist (§7).

## 6. Signing-domain verification (Decision D)

Real signing stays disabled until a verified `SigningDomainVerification` row
exists for the environment + SDK version + config version. The SDK URL heuristic
is never authoritative. `scripts/verify_signing_domain.py` records:
environment, SDK version, configured signing domain, configured chain id, config
version, timestamp, sanitized venue result, evidence hash, verifier identity.
The signer refuses every request with `SIGNING_DOMAIN_UNVERIFIED` until the row
exists (release gate: `services/signer/tests/test_signing_domain_gate.py`).
**Mainnet requires its own independently-approved evidence** — a testnet-verified
value never authorizes mainnet.

## 7. External verification checklist (must be executed IN the deployed env)

These steps CANNOT run in the build/CI sandbox; run them in the GCP testnet
boundary with the dedicated testnet credential and minimal exposure:

- [ ] Confidential VM + private VPC + no external IP confirmed for signer + EC.
- [ ] Cloud KMS key rings (testnet/mainnet) exist; signer SA has decrypt only.
- [ ] DB roles applied; signer/EC roles cannot read user/order/fee tables.
- [ ] mTLS between API-signer-client → signer, EC → signer, gateway → EC.
- [ ] Testnet API-key registration (user L1 signature; Purp holds no L1 key).
- [ ] `verify_signing_domain.py` records testnet evidence; signer now permits it.
- [ ] Protected LIMIT+IOC entry signs+submits inside the signer; sanitized
      decision returned; no signed tx leaves.
- [ ] Reduce-only exit; cancel; cancel-all.
- [ ] Nonce handling; signer restart (no key at rest; re-unwrap from KMS).
- [ ] Revocation/replacement (policy disabled first; venue-confirmed).
- [ ] Emergency reduce-only exit with bounded widening; EMERGENCY_EXIT_INCOMPLETE
      persists and retries within the ceiling.
- [ ] 45s fail-closed under sustained multi-path failure; critical bypass; brief
      outage does NOT flatten.
- [ ] Save sanitized evidence for each.

## 8. Completion-status taxonomy (per the directive)

1. **Code-complete and locally verified:** all shared-core, signer, emergency-
   controller, emergency-gateway, risk, halt, recovery, and persistence logic +
   the release gates (below). ✅
2. **Deployment configuration complete:** Dockerfiles, DB roles, this GCP
   config + procedure, the signing-domain harness + gate. ✅
3. **Blocked external verification:** GCP deploy + live testnet signing (§7)
   cannot run in this sandbox; documented, gated closed. ⛔ (external)
4. **Successfully executed external verification:** — none yet (requires §7 in
   the deployed environment). ⛔

## 9. Runbooks

See `docs/runbooks/`: signer-outage, credential-compromise,
emergency-exit-incomplete, signing-domain-verification, platform-wide-halt.
