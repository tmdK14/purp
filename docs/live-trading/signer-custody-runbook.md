# Signer Custody Runbook (purp-lighter-signer)

Durable, signer-only, envelope-encrypted custody for the Lighter API key.
**Testnet-only. Fail-closed.** No secrets or real KEK values appear in this doc.

## What this is

When `PURP_SIGNER_DURABLE_CUSTODY=true`, the `/v1/generate-api-key` endpoint on
`purp-lighter-signer` persists the freshly generated Lighter API private key to a
signer-only volume, encrypted with envelope encryption. A restart / redeploy that
re-mounts the **same volume** with the **same KEK** recovers the exact same key,
so the operator never has to regenerate. When the flag is unset/false the legacy
per-process in-memory behavior is used (a restart discards the unused key).

The plaintext private key is **never** written to disk, returned from any
endpoint, logged, or placed in an exception message. There is deliberately **no**
HTTP path that exports the private key.

## Key-store format

- **Format version:** `1`
- **Storage backend label:** `railway-volume-aesgcm-envelope/v1`
- **Record kind:** `lighter-api-key`
- **On-disk layout:** one JSON file per slot on the volume, named
  `apikey-testnet-acct<A>-key<K>.v1.json`.
- **Record fields (all non-secret except the ciphertext):** `format_version`,
  `kind`, `storage_backend`, `environment` (`testnet`), `account_index`,
  `api_key_index`, `public_key` (clear), `fingerprint` (`sha256(public)[:16]`),
  `created_at_utc`, `kek_id` (non-secret 12-hex KEK fingerprint), `rotation`
  metadata, `wrapped_dek` (DEK wrapped by KEK), and `secret` (private key
  ciphertext). The private key exists **only** inside `secret.ciphertext`.

## Envelope design (DEK wrapped by KEK)

1. A fresh 32-byte **DEK** (data-encryption key) is generated per record.
2. The private key is encrypted with **AES-256-GCM** under the DEK.
3. The DEK is then **wrapped** (encrypted) with the master **KEK**, also
   AES-256-GCM.
4. Both operations bind the slot coordinates (`environment|account|api_key|format
   version`) as GCM **AAD**, so a blob cannot be transplanted to a different
   environment / account / api-key slot or a different format version without
   failing authentication.

This two-layer shape is deliberately KMS-ready: a later, explicitly-authorized
increment can replace the software KEK wrap/unwrap with a KMS call **without**
changing the on-disk record shape or any API/worker-facing contract.

## Rotation metadata

Each record carries a `rotation` object: `generation` (starts at `1`),
`rotated_at_utc` (null until rotated), and `previous_fingerprint` (null on the
first generation). The `kek_id` field records which KEK sealed the record so a KEK
change is detected on read (a record sealed under a different KEK fails closed with
"sealed under a different KEK" rather than silently succeeding). Creation is
**exclusive**: a second `create` for an already-provisioned slot is refused (no
overwrite, no second key) — rotation is a future, explicitly-authorized flow, not
an implicit overwrite.

## Required environment (signer service ONLY)

| Variable | Meaning |
| --- | --- |
| `PURP_SIGNER_DURABLE_CUSTODY` | `"true"` to arm durable custody; anything else = legacy in-memory. |
| `PURP_SIGNER_CUSTODY_DIR` | Absolute path of the mounted signer-only volume (recommend `/data/custody`, **outside** `/app`). |
| `PURP_SIGNER_MASTER_KEK` | 32-byte master KEK as 64-char hex **or** base64 that decodes to 32 bytes. |

These MUST live only in `purp-lighter-signer`'s own Railway variables — never in
`purp-api`, `purp-worker`, or any frontend. The volume must be a single-service
mount that no other service can read.

## Volume backup & recovery

The custody records are just files on the mounted volume. Because the private key
is only ever present as ciphertext, a volume backup is safe to store at rest **as
long as the KEK is kept separately** (the KEK is a Railway secret, not on the
volume).

**Backup:**
1. From an operator session with volume access, copy the `apikey-*.v1.json`
   files off the volume to secure storage. They contain ciphertext only.
2. Record the current `kek_id` (visible via `/readiness` -> `custody.kek_id`) so a
   restore can be matched to the correct KEK.

**Recovery / redeploy:**
1. Re-attach the same persistent volume at the same `PURP_SIGNER_CUSTODY_DIR`.
2. Ensure `PURP_SIGNER_MASTER_KEK` is the SAME KEK that sealed the records (match
   `kek_id`).
3. Start the service. The next `/v1/generate-api-key` for a provisioned slot
   replays `created=false` from the durable record; `/readiness` reports
   `custody.encrypted_key_present=true`.

**Losing the KEK is unrecoverable by design** — without the exact KEK the DEK
cannot be unwrapped and the private key cannot be decrypted. Losing the volume
means the key must be regenerated (testnet only).

## Fail-closed matrix

Every failure raises a sanitized error; the endpoint maps it to a `503` and never
falls back to plaintext or a weaker path.

| Condition | Behavior |
| --- | --- |
| Durable enabled but volume dir missing/unconfigured | `build_key_store` fails -> `503 "durable custody unavailable"`. |
| Master KEK missing / short / not 32 bytes | `build_key_store` fails -> `503 "durable custody unavailable"`. |
| Existing record unreadable / corrupted header | `load_public` fails -> `503 "custody unreadable"`. |
| Wrong KEK (record sealed under a different KEK) | Read fails closed ("sealed under a different KEK" / cannot unwrap DEK); `load_secret` raises. |
| Corrupted / truncated ciphertext | GCM auth fails -> `CustodyError` ("cannot decrypt custody secret"). |
| Slot already provisioned (duplicate create) | Exclusive create refuses -> `503 "custody write refused"`; original record untouched. |
| Readiness probe | `custody_status()` never raises; reports sanitized booleans + `kek_id` only. |

## Readiness surface

`GET /readiness` includes a sanitized `custody` object:
`storage_backend`, `format_version`, `volume_present`, `kek_present`, `kek_id`
(non-secret 12-hex fingerprint), `encrypted_key_present`, `durable_enabled`. It
never exposes the KEK, ciphertext, or any key material. The probe is
unauthenticated, so nothing secret may ever appear there.
