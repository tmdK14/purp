# Plan 6A.1 — Group 3: Data classification + log-redaction (executed)

Real red-green cycle against the **production** logging path (not a standalone helper).

## Data classification (never-log set)

**Never log (complete values):** venue signing private key (VSK), data-encryption key
(DEK), KMS key-encryption key (KEK) material, session tokens, authorization headers,
signed transaction payloads, signature material, eligibility evidence, sanctions-match
detail, provider webhook secrets, database credentials. **Safe operational fields:**
`request_id`, `principal_type`, `endpoint_group`, `job`, `result`, `error_code`,
`agent_id` (correlation only). Wallet-derived identity (`user_id`, `wallet`, `address`,
`actor_id`) and monetary fields are already stripped unconditionally by `log_event`.

## Production logging paths (all five entry points)

- **Consumer API + API worker** — `apps/api/app/v1/observability/logging.py` (`log_event`
  → `redact_secrets` → `redact_bounded_details` → `_strip_wallets` → JSON to stdout) with
  `apps/api/app/v1/redaction.py`. Entry points: `apps/api/app/main.py` (middleware sets
  `REQUEST_ID`), `apps/api/start_worker.py`. **This is the only structured-logging surface
  that handles secrets.**
- **Signer** (`services/signer/app/*`) and **emergency controller**
  (`services/emergency-controller/app/*`) — no logging calls; the signer never logs key
  material; the controller holds no credential.
- **Emergency gateway** — only `services/emergency-gateway/app/cli.py` prints
  `{"error", "message"}` / `{"ok", "result"}`; it holds no credential and emits no secret.
  (If any service later adopts stdlib logging, it must route through the shared redaction
  filter — recorded as a forward requirement.)

## Red → Green (verified here)

- **Test (drives the real emitter):** `apps/api/app/tests/test_log_redaction_plan6a.py`
  calls `log_event(...)` with the full never-log set and captures the emitted JSON.
- **RED (before fix):** 10 fields leaked their raw values through `log_event` —
  `calldata, data_encryption_key, database_url, dek, eligibility_evidence, kek,
  sanctions_match, signature, signed_tx, tx_info`. (`private_key, session_token,
  authorization, webhook_secret` were already redacted.)
- **Fix (`apps/api/app/v1/redaction.py`):** extended `_SENSITIVE_FIELD` (envelope/custody
  material `dek|kek|data_encryption_key|encryption_key|wrapped_key|wrapping_key`; signature/
  signed payloads `signature|signed_tx|signed_payload|tx_info|calldata`; screening
  `eligibility_evidence|screening_evidence|sanctions|screening_match|match_detail`;
  DB connection `database_url|dsn|connection_string`) and added a URI-credential value
  pattern that strips `user:pass@` from any `scheme://user:pass@host` string (defense in
  depth for DSNs embedded in messages).
- **GREEN:** `2 passed`; full regression `-k "redact or logging or observability"` →
  **71 passed** (no regression).

## Commands

```
apps/api $ .venv/Scripts/python.exe -m pytest app/tests/test_log_redaction_plan6a.py -q
apps/api $ .venv/Scripts/python.exe -m pytest -q -k "redact or logging or observability"
```

## Security review (Group 3 boundary)

Redaction runs before serialization; `log_event` never raises into the caller; field-name
redaction over-redacts on purpose (fail-safe). Follow-up: a CI secret-scan over IaC/CI
files (Group 21) and a periodic re-run of this test guard against regressions.
