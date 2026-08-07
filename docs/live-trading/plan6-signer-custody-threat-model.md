# Plan 6A.1 — Signer-Custody Threat Model (VSK / DEK / KEK)

> **SUPERSEDED for custody/signing by Privy** (see `plan6-privy-architecture.md`). GCP KMS/envelope/Confidential-VM/isolated-signer are no longer used for venue-key custody or signing; this document is retained only for historical context of the emergency controller/gateway (which remain).


**Status:** design threat model + candidate comparison only. **No signing-key architecture is
provisioned here.** Per charter §11 and Risk §22.1, the final signing-key architecture is
provisioned **only after** the SDK compatibility proof — a **Plan 6B** task. This document
does not approve any option. No cloud call is made; no key material exists anywhere in this
work.

## 0. Strict three-key terminology (do not conflate)

Used consistently below and in `plan6a1-log-redaction.md`:

- **VSK — Venue Signing Key.** The raw private key the Lighter SDK uses to produce a venue
  order signature. Constructed into `SignerClient(url, account_index, api_private_keys={idx:
  key})` (`lighter-api-contract.md` §5; `plan3-signer-kms-report.md` §1). This is the key
  whose runtime exposure the threat model is about.
- **DEK — Data-Encryption Key.** A fresh per-credential AES-256 key that AES-GCM-encrypts the
  VSK at rest (`services/signer/app/envelope.py`, `wrap_credential`).
- **KEK — Key-Encryption Key.** The Cloud KMS symmetric key that wraps/unwraps the DEK. The
  KEK **never leaves KMS** (`services/signer/app/kms.py` `GcpKmsPort`;
  `plan3-gcp-deployment.md` §2).

Envelope hierarchy: **KEK wraps DEK; DEK wraps VSK.**

## 1. Current architecture (as reported) — stated plainly

From `services/signer/app/{kms,envelope,child,venue_signer,main}.py`,
`plan3-signer-kms-report.md`, and `lighter-api-contract.md` §5:

1. At rest: VSK is AES-GCM-encrypted under a per-credential DEK; the DEK is KMS-wrapped under
   the KEK with an authenticated **encryption context** (environment, agent id, subaccount
   index, credential version, signer-policy version) bound as `additional_authenticated_data`,
   so a wrapped credential cannot be decrypted under any other binding (`envelope.py`,
   `kms.py`). No plaintext DEK or VSK is persisted (`WrappedCredential` holds none).
2. At sign time: a **short-lived child** (`child.py` `short_lived_signing_scope`) unwraps the
   DEK via KMS, AES-GCM-decrypts the VSK, constructs `SignerClient`, **signs AND submits
   inside the boundary**, returns only a sanitized `SignerDecision` (`main.py`
   `_sign_in_child`), and the process exits.
3. **The raw VSK therefore exists in the child process's memory** for the sign+submit window,
   **because the SDK requires it** (`lighter-api-contract.md` §5;
   `plan3-signer-kms-report.md` §1: the key hex is held in `self.api_key_dict`; signing is a
   Go-compiled C binary via `ctypes`).
4. **KMS does NOT perform the venue signature.** KMS only encrypts/decrypts the DEK envelope.
   The Lighter signature scheme is not a KMS-supported primitive
   (`plan3-signer-kms-report.md` §1: "KMS cannot produce a Lighter signature").

**Three consequences, stated for the record (charter §11):**

- The current VSK is **NOT KMS-native and NOT non-exportable** — it is raw in child memory
  during signing.
- An **HSM-backed KEK alone does not solve VSK custody.** Protecting the envelope KEK is a
  *distinct* problem from protecting the VSK's runtime memory exposure.
- Because `SignerClient` needs the raw key and Python `str` is immutable, **reliable
  zeroization is impossible**; **process teardown is the real memory boundary**
  (`child.py`; `plan3-signer-kms-report.md` §6).

## 2. Compatibility gate (governs which options are even eligible)

**Recorded finding from `plan3-signer-kms-report.md` §1 and `lighter-api-contract.md` §5:** the
pinned `lighter-sdk==1.1.1` performs signing with an in-process Go/`ctypes` binary that
requires the raw VSK; there is **no documented hook for an external signing provider, KMS
callback, or externally-produced signature**. On that evidence, **KMS-native signing (option
a) is INCOMPATIBLE with the current SDK.**

> **Do NOT distort the envelope KEK into a "signing key."** The KEK wraps the DEK; it does not
> and cannot produce a Lighter order signature. Describing the KEK as the signer would be
> false.

This finding is **provisional pending the Plan 6B compatibility proof** (a controlled test of
whether any SDK version / venue path accepts an external signature or callback). Until that
proof exists, options are constrained to envelope-in-isolated-execution variants (b/c/d).
The final architecture is provisioned **only after** the compatibility proof.

## 3. Candidate custody options

| ID | Option | Eligible under §2? |
|---|---|---|
| (a) | **KMS-native signing** — KMS/HSM produces the venue signature; raw VSK never in app memory. | **INCOMPATIBLE** with `lighter-sdk==1.1.1` (no external-signature hook). Re-evaluate only if the Plan 6B compatibility proof shows a venue/SDK callback path. |
| (b) | **Envelope in the present isolated short-lived child** (current design, `services/signer`). | Eligible. |
| (c) | **Envelope in a hardened VM** (single-tenant VM, no operator shell in normal path, hardened OS). | Eligible. |
| (d) | **Envelope in a Confidential VM** (b/c + memory encryption, AMD SEV / Intel TDX). | Eligible; strongest of the eligible set. |
| (e) | **Other externally-reviewed SDK-compatible mechanism** (e.g. a dedicated HSM-hosted enclave that runs the Lighter signer binary, or a future venue-supported remote-signer). | Eligible **only** if externally reviewed AND proven SDK-compatible in Plan 6B. Speculative today. |

## 4. Threat-model matrix

Threat model assumes: (T1) a malicious/compromised host operator, (T2) a crash producing a
dump, (T3) a live debugger/ptrace against the signer process, (T4) disk/memory snapshot,
(T5) hypervisor/host-memory introspection, (T6) key exfiltration for later reuse. Legend as in
the compute doc; **TBV** = to be verified in the deployed boundary (blocked here — no cloud).

| Criterion | (a) KMS-native | (b) Isolated child (current) | (c) Hardened VM | (d) Confidential VM | (e) Reviewed enclave/remote |
|---|---|---|---|---|---|
| **Raw VSK material exists?** | **No** (never in app memory) | **Yes** | **Yes** | **Yes** | Depends — ideally never leaves enclave; **TBV** |
| **Where the raw VSK lives** | Inside KMS/HSM only | Child process heap (Python `str` + Go binary) | VM process memory | Confidential-VM (encrypted) memory | Enclave/HSM memory |
| **Memory lifetime** | n/a (no app copy) | Sign+submit window; child then exits (`child.py`, ≤10s ceiling `ChildLimits`) | Process lifetime unless child-per-request applied | Same as (b)/(c) inside the CVM | Enclave-scoped |
| **Zeroization** | n/a | Best-effort only; `str` immutable → **teardown is the boundary** (`child.py`) | Same limitation | Same limitation, but host cannot read memory | Enclave-managed (often better) |
| **Crash-dump exposure (T2)** | None | Mitigated: `RLIMIT_CORE=0`, `faulthandler.disable()`, `settrace(None)` (`child.py`) — POSIX-only, best-effort | Same app mitigations; VM core config must also be disabled | Same, plus dump memory is encrypted | Enclave typically excludes dumps |
| **Debugger / ptrace (T3)** | No app secret to read | Possible if an attacker has host code-exec; child is short-lived | Possible for VM admin | **Guest memory encrypted vs host**; strongest defence | Enclave attestation blocks external debug |
| **Container/VM admin access to key** | None (no app copy) | Depends on platform — see `plan6-compute-comparison.md` (managed hosts expose none; VM admins do) | VM admin can read memory | VM admin blocked by memory encryption | Operator cannot extract |
| **Snapshot exposure (T4)** | None | VSK not at rest → disk snapshot yields ciphertext only; **memory** snapshot is the risk | Disk = ciphertext; memory snapshot a risk | Disk = ciphertext; **memory snapshot unreadable** (encrypted) | None (enclave) |
| **Host-memory introspection (T5)** | N/A | Exposed on non-Confidential hosts | Exposed | **Defended** (memory encryption) | Defended |
| **Rotation** | KMS key-version rotation; VSK re-registration via user L1 signature (`plan3-signer-kms-report.md` §4) | Re-wrap under new DEK/credential version; `credential_version` in context | Same | Same | Same + enclave re-attest |
| **Revocation** | Disable KEK / signer policy (`db_roles.sql` allows `live_signer_policies` status update) | Signer policy disable + fencing (`main.py` gates) | Same | Same | Same |
| **Backup / DR** | KMS key backup per KMS DR docs; VSK re-derivable only via re-registration | Wrapped credential + KMS key; re-unwrap on restart (no key at rest) | Same | Same | Enclave re-provision + re-attest |
| **Auditability** | KMS audit logs of every decrypt/sign | KMS decrypt logs + `live_signer_decisions` / `live_credential_lifecycle_events` (append-only, `db_roles.sql`) | Same | Same + Confidential attestation evidence | Enclave attestation + KMS logs |
| **Cost / ops burden** | Lowest runtime exposure but **not available** (incompatible) | Lowest infra cost of eligible set | Medium (VM ops) | Higher (Confidential premium, region-limited — `plan6-compute-comparison.md` §2) | Highest (enclave/HSM integration + external review) |

## 5. Reading of the eligible set

- **(a) is INCOMPATIBLE today** — recorded per charter §11. Not selectable unless Plan 6B
  proves an external-signature path. The KEK is **not** re-labelled as the signer.
- Among eligible options, **(d) Confidential VM** gives the strongest defence against the
  operator/snapshot/host-introspection threats (T1, T4, T5) while keeping the *same* envelope
  code (`kms.py`/`envelope.py`) and the *same* short-lived-child memory boundary (`child.py`).
  This matches the existing prose in `plan3-gcp-deployment.md` §1.
- **(b)** on a fully-managed host (e.g. no operator shell) already removes operator memory
  access but **not** host-introspection; **(c)** adds VM control but re-introduces admin/ptrace
  exposure unless paired with Confidential memory (→ (d)).
- **(e)** is the only path that could remove raw-VSK-in-app-memory *without* KMS-native
  signing, but it is speculative and **requires external review + a Plan 6B compatibility
  proof** before it is credible.

## 6. Recommendation for approval (NOT a selection)

1. **Testnet key:** envelope-in-Confidential-VM **(d)** using the current
   `kms.py`/`envelope.py`/`child.py` design; testnet KEK may be software-protected or
   HSM-backed per cost. Separate testnet key ring (`plan3-gcp-deployment.md` §2).
2. **Future-mainnet key:** **HSM-backed KEK + (d) Confidential VM**, and the mainnet VSK
   **HSM-backed unless the Plan 6B compatibility report proves a KMS-native / external-signer
   path is available** (charter §11). Separate mainnet key ring; testnet evidence never
   authorizes mainnet.
3. **Do not provision** the final signing-key architecture before the Plan 6B compatibility +
   threat-model review. This document is input to that review, not its conclusion.

## 7. Open decisions requiring human approval (`BLOCKED_REQUIRED`)

- **Final custody option** (b/c/d/e) per environment — Owner: **Security owner**
  (`BLOCKED_REQUIRED`).
- **KEK protection level** (software vs HSM) per environment — Owner: **Security owner +
  Ops owner**.
- **Whether to fund a Plan 6B compatibility test** of an external-signer/callback path before
  committing mainnet to HSM-backed VSK — Owner: **Security owner + Product owner**.

**Citations to verify in review:** "Cloud KMS documentation" (*Envelope encryption*,
*Additional authenticated data*, *Key rotation*, *Cloud HSM*), "Confidential Computing
documentation" (*Confidential VM overview*, *Attestation*), `elliottech/lighter-python` at tag
`v1.1.1` (`SignerClient`, `get_signer` ctypes binary — the external-signature-absence
evidence), and the in-repo files named above. No external doc was fetched in this
credential-less environment; every runtime claim about the deployed boundary is **TBV** in the
Plan 6B deployed environment.
