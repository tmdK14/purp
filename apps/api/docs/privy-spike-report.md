# Privy Verification-Key Spike — Report (Task 0, redacted)

**Result: GO.** A real non-production Privy access token and identity token were verified
locally, offline, against the actual dashboard-exported verification key, accepting only
`alg = ES256`. This document contains **only** redacted findings — no token values, claim
values, DID/`sub`, wallet address, or key contents. All scratch scripts, token files, and
key material used for the run were deleted after capture (see "Cleanup").

## Library
- **PyJWT 2.13.0** (verification), with **cryptography 49.0.0** (ES256/P-256 backend).
- Installed only into the isolated backend venv; `requirements.txt` was **not** modified
  (that pin belongs to Task 1).

## Verification key
- **Container:** PEM `SubjectPublicKeyInfo` (`-----BEGIN PUBLIC KEY-----`).
- **Type:** EC public key, curve **`secp256r1` (NIST P-256)** → consistent with **ES256**.
- **Resolves the design's open item:** the Privy verification key is **P-256 / ES256**, not
  Ed25519. The design deliberately left this unlabeled pending this spike.
- Imported successfully; a signature tampering test (below) confirms it actually verifies.

## Claims validated (both tokens)
- Signature verified with `algorithms=["ES256"]` only.
- Required claims present & validated: `iss` (== `privy.io`), `aud` (== app id), `exp`, `iat`
  (with skew leeway), `sub`.
- **`sub` present and identical** across the access and identity tokens (DID match). ✅

## Access-token — claim NAMES (names only)
`['aud', 'exp', 'iat', 'iss', 'sid', 'sub']`
- **`sid` present: yes.**
- `linked_accounts` present: **no** (correctly absent on the access token).

## Identity-token — claim NAMES (names only)
`['aud', 'cr', 'exp', 'iat', 'iss', 'linked_accounts', 'sub']`
- **`sid` present: no.**
- `linked_accounts` present: **yes** (only here).
- Carries an extra `cr` claim (informational; not required by verification).

## `sid` findings (affects verifier design)
- Access token **has** `sid`; identity token **does not**.
- Therefore an access↔identity `sid` **match** check is **not applicable** (only one token
  carries `sid`). Keep the "require `sid` match **only when present on both**" guard; the
  access-token verifier requiring `sid` is validated by real data.

## `linked_accounts` structural summary
- Value is a **stringified JSON array** (must `json.loads`). ✅
- Entry count: **2**; **all entries are JSON objects**. ✅
- **Ethereum wallet entry present.** ✅
- Ethereum wallet entry key NAMES: `['address', 'chain_type', 'id', 'lv', 'type', 'wallet_client_type']`
  - Uses **snake_case `chain_type`** and `type == "wallet"` — matches the backend
    `ethereum_linked_wallets` implementation (no camelCase discrepancy).
- Account `type` NAMES present: `['email', 'wallet']`.

## Negative tests (all rejected, as required)
| Test | Result |
|------|--------|
| Identity token presented to the **access** verifier (role swap) | ✅ rejected |
| Access token presented to the **identity** verifier (role swap) | ✅ rejected |
| **Tampered signature** (real token, mutated signature) | ✅ rejected |
| **Wrong audience** | ✅ rejected |
| **Non-ES256** (HS256-signed forgery of the same claims) | ✅ rejected |

## Cleanup / secret hygiene
- Deleted: the scratch script (`apps/api/scripts/_privy_spike.py`), the verification key
  file (`privy_verification_key.pem`), and both captured token files.
- No spike environment variables were set (inputs were read from git-ignored files).
- Working tree, `git diff`, and committed objects scanned for secret values — none found.
- No token, claim value, DID, wallet address, app secret, or key material appears in this
  report or in the repository.

## Consequences for the implementation plan (Task 1+, not started here)
- Pin **PyJWT (with cryptography)** — versions above — in `requirements.txt` at Task 1.
- Label the key type as **ES256 / P-256** now that it is proven.
- Verifier `sid` handling confirmed: require on access; absent on identity; cross-token match
  only when both present.
- `linked_accounts` parsing (`chain_type`, `type == "wallet"`, stringified array of objects)
  matches the planned `ethereum_linked_wallets`.
